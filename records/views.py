import hmac
import io
from datetime import date, datetime, timedelta
from pathlib import Path

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.management import call_command
from django.core.management.base import CommandError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import F, FloatField, Func, Window
from django.db.models.functions import Lag
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.text import format_lazy
from django.utils.translation import gettext, gettext_lazy, ngettext
from django.views.decorators.http import require_POST

from parsing.report import UnknownReportError, parse_text

from . import pending
from .importer import (
    CONFLICT,
    COUNTS,
    INVALID,
    MISMATCH,
    REPORTED,
    UNSTORABLE,
    import_report,
    value_text,
)
from .limits import MAX_REQUEST_BODY_BYTES, MAX_UPLOAD_BYTES, MAX_UPLOAD_MEGABYTES
from .management.commands.coverage import GAP
from .models import COMPONENTS, METRICS, PANEL, Measurement
from .queries import (
    component_prefetch,
    event_count,
    event_times,
    import_runs,
    metric_bounds,
    owner_measurements,
    owner_runs,
    owner_tokens,
    panel_rows,
)
from .reports import (
    COMPOSITION_METRICS,
    METRIC_LABELS,
    _day_start,
    build_metric_report,
    build_report_composition,
    build_report_consistency,
    build_report_weight,
    build_reports,
    filtered_url,
)
from .templatetags.formatting import num
from .tokens import issue

PAGE_SIZE = 25
IMPORTS_PAGE_SIZE = 25
COMPOSITION_METRIC_COOKIE = "omron_composition_metric"
YEAR_IN_SECONDS = 365 * 24 * 60 * 60
WARNING_ROW_LIMIT = 10
PREVIEW_READING_LIMIT = 500
PENDING_IMPORT_KEY = "pending_import"
TOO_LARGE_MESSAGE = format_lazy(
    gettext_lazy("CSV export must be {size} MB or smaller. Choose a smaller file."),
    size=MAX_UPLOAD_MEGABYTES,
)
NOT_UTF8_MESSAGE = gettext_lazy("The file is not UTF-8 text.")
NO_ROWS_MESSAGE = gettext_lazy("CSV export contains no importable rows")
STORE_FAILED_MESSAGE = gettext_lazy("The upload could not be stored. Try again.")
PREVIEW_MISSING_MESSAGE = gettext_lazy(
    "Your preview expired or was not found. Upload the CSV again."
)
PREVIEW_STALE_MESSAGE = gettext_lazy("This preview is stale. Upload the CSV again.")
PREVIEW_EXPIRED_MESSAGE = gettext_lazy("This preview expired. Upload the CSV again.")
PREVIEW_CANCELLED_MESSAGE = gettext_lazy("Preview discarded. Nothing was imported.")
RUN_NOT_FOUND_MESSAGE = gettext_lazy("That import run was not found.")
PURGE_UNCONFIRMED_MESSAGE = gettext_lazy("Tick the confirmation box to purge an import run.")
UNKNOWN_METRIC_MESSAGE = gettext_lazy("That metric is not available.")
UNREADABLE_REPORT_MESSAGE = gettext_lazy(
    "That file does not look like an OMRON connect CSV export."
)
TOKEN_NAME_TAKEN_MESSAGE = gettext_lazy("A token with this name already exists.")
TOKEN_MISSING_MESSAGE = gettext_lazy("That token was not found.")
COUNT_LABELS = {
    "created": gettext_lazy("created"),
    "skipped": gettext_lazy("skipped"),
    "conflicts": gettext_lazy("conflicts"),
    "overwritten": gettext_lazy("overwritten"),
    "panels": gettext_lazy("new panels"),
}

COMPONENT_ORDER = {code: index for index, code in enumerate(COMPONENTS)}
GAP_DAYS = GAP.total_seconds() / 86400
GAP_SLACK = 0.000001


def _date_filter(value):
    if not value:
        return None, "", None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        ignored = gettext("%(value)s is not a date, so the filter was ignored.") % {"value": value}
        return None, "", ignored
    return parsed, parsed.isoformat(), None


def _label(metric: str) -> str:
    return str(METRIC_LABELS.get(metric, metric))


def _unit(metric: str) -> str:
    registered = METRICS.get(metric)
    return registered.unit if registered else ""


def _sorted_components(row) -> list[Measurement]:
    return sorted(
        row.sorted_components,
        key=lambda component: COMPONENT_ORDER.get(component.metric, len(COMPONENT_ORDER)),
    )


def _table_rows(rows, event_note: str) -> list[dict]:
    return [
        {
            "label": _label(row.metric),
            "value": row.value,
            "unit": _unit(row.metric),
            "note": "" if row.note == event_note else row.note,
        }
        for row in rows
    ]


def _badge(value, unit: str) -> str:
    return f"{num(value)} {unit}".strip()


def _panel_badge(components) -> str:
    values = {component.metric: component.value for component in components}
    systolic = num(values.get("systolic_bp"))
    diastolic = num(values.get("diastolic_bp"))
    return f"{systolic}/{diastolic} {_unit(COMPONENTS[0])}".strip()


def _event_title(rows, groups) -> str:
    if any(row.metric == PANEL for row in rows):
        return _label(PANEL)
    if len(groups) == 1:
        return groups[0]["label"]
    return gettext("Weigh-in")


def _event(at: datetime, rows) -> dict:
    rows = sorted(rows, key=lambda row: (row.metric != PANEL, _label(row.metric)))
    note = next((row.note for row in rows if row.note), "")
    groups: list[dict] = []
    badges: list[str] = []
    for row in rows:
        if row.metric == PANEL:
            components = _sorted_components(row)
            badges.append(_panel_badge(components))
            groups.append(
                {
                    "label": _label(PANEL),
                    "count": len(components),
                    "rows": _table_rows(components, note),
                }
            )
            continue
        badges.append(_badge(row.value, _unit(row.metric)))
        groups.append({"label": _label(row.metric), "count": 1, "rows": _table_rows([row], note)})
    return {
        "at": at,
        "title": _event_title(rows, groups),
        "note": note,
        "badges": badges,
        "groups": groups,
        "count": sum(group["count"] for group in groups),
    }


def _events(rows) -> list[dict]:
    grouped: dict[datetime, list[Measurement]] = {}
    for row in rows:
        grouped.setdefault(row.at, []).append(row)
    return [_event(at, members) for at, members in grouped.items()]


def _count_phrase(phrase: str, count: int) -> str:
    return phrase % {"count": num(count)}


def _readings_summary(total_readings: int, total_events: int, matched: int | None) -> str:
    readings = _count_phrase(
        ngettext("%(count)s reading", "%(count)s readings", total_readings), total_readings
    )
    events = _count_phrase(
        ngettext("%(count)s event", "%(count)s events", total_events), total_events
    )
    if matched is None:
        return gettext("%(readings)s in %(events)s stored for your account.") % {
            "readings": readings,
            "events": events,
        }
    match = _count_phrase(
        ngettext(
            "%(count)s event matches these filters.",
            "%(count)s events match these filters.",
            matched,
        ),
        matched,
    )
    return gettext("%(readings)s in %(events)s stored for your account; %(match)s") % {
        "readings": readings,
        "events": events,
        "match": match,
    }


def _metric_options() -> list[dict]:
    return [{"code": code, "label": _label(code)} for code in METRICS]


@login_required
def readings(request):
    metric = request.GET.get("metric", "").strip()
    selected_metric = metric if metric in METRICS else ""
    query = request.GET.get("q", "").strip()
    date_from, date_from_value, from_notice = _date_filter(request.GET.get("from", ""))
    date_to, date_to_value, to_notice = _date_filter(request.GET.get("to", ""))
    date_notices = [notice for notice in (from_notice, to_notice) if notice]
    filtered = bool(selected_metric or query or date_from or date_to)

    stored = owner_measurements(request.user)
    has_data = stored.exists()
    total_readings = stored.exclude(metric=PANEL).count()
    total_events = event_count(request.user)

    since = _day_start(date_from) if date_from else None
    until = _day_start(date_to + timedelta(days=1)) if date_to and date_to < date.max else None
    rows = panel_rows(
        request.user,
        metric=selected_metric,
        since=since,
        until=until,
        note=query,
    )
    times = event_times(rows)
    page = Paginator(times, PAGE_SIZE).get_page(request.GET.get("page"))
    events = _events(
        rows.filter(at__in=list(page.object_list)).prefetch_related(
            component_prefetch(request.user)
        )
    )
    return render(
        request,
        "records/readings.html",
        {
            "page": page,
            "events": events,
            "has_data": has_data,
            "summary": _readings_summary(
                total_readings, total_events, page.paginator.count if filtered else None
            ),
            "metrics": _metric_options(),
            "selected_metric": selected_metric,
            "query": query,
            "date_from_value": date_from_value,
            "date_to_value": date_to_value,
            "date_notices": date_notices,
        },
    )


@login_required
def reports(request):
    return render(
        request,
        "records/reports.html",
        build_reports(request.user, request.GET, timezone.localdate()),
    )


@login_required
def report_weight(request):
    if request.GET.get("metric") in COMPOSITION_METRICS:
        return redirect(filtered_url(reverse("report_composition"), request.GET))
    return render(
        request,
        "records/report_weight.html",
        build_report_weight(request.user, request.GET, timezone.localdate()),
    )


@login_required
def report_composition(request):
    params = request.GET.copy()
    if params.get("metric") not in COMPOSITION_METRICS:
        remembered = request.COOKIES.get(COMPOSITION_METRIC_COOKIE)
        if remembered in COMPOSITION_METRICS:
            params["metric"] = remembered
    context = build_report_composition(request.user, params, timezone.localdate())
    response = render(request, "records/report_composition.html", context)
    chosen = context.get("metric")
    if chosen in COMPOSITION_METRICS:
        response.set_cookie(
            COMPOSITION_METRIC_COOKIE,
            chosen,
            max_age=YEAR_IN_SECONDS,
            path="/",
            samesite="Lax",
            secure=not settings.DEBUG,
            httponly=True,
        )
    return response


@login_required
def report_consistency(request):
    return render(
        request,
        "records/report_consistency.html",
        build_report_consistency(request.user, request.GET, timezone.localdate()),
    )


@login_required
def report_metric(request, metric):
    context = build_metric_report(request.user, metric, request.GET, timezone.localdate())
    if context is None:
        raise Http404(UNKNOWN_METRIC_MESSAGE)
    template = (
        "records/report_blood_pressure.html" if metric == PANEL else "records/report_metric.html"
    )
    return render(request, template, context)


def _stamp(at: datetime) -> str:
    if timezone.is_aware(at):
        return timezone.localtime(at).strftime("%Y-%m-%d %H:%M")
    return at.strftime("%Y-%m-%d %H:%M")


def _decimal_text(value) -> str:
    return value_text(value)


def _counts_line(report: dict) -> str:
    counts = ", ".join(f"{report[field]} {COUNT_LABELS[field]}" for field in COUNTS)
    return ngettext(
        "%(readings)s reading, %(counts)s",
        "%(readings)s readings, %(counts)s",
        report["readings"],
    ) % {"readings": report["readings"], "counts": counts}


def _invalid_sentence(stamps: list[str], hidden: int, zone: str) -> str:
    moments = ", ".join(stamps)
    if hidden:
        moments = gettext("%(moments)s and %(count)s more") % {
            "moments": moments,
            "count": num(hidden),
        }
    return gettext(
        "%(moments)s do not exist in %(zone)s, so they are not imported. "
        "Check OMRON_TIME_ZONE in settings if the zone is wrong."
    ) % {"moments": moments, "zone": zone}


def _unstorable_sentence(values: list[str], hidden: int, count: int) -> str:
    listed = ", ".join(values)
    if hidden:
        listed = gettext("%(values)s and %(count)s more") % {
            "values": listed,
            "count": num(hidden),
        }
    return ngettext(
        "%(values)s is outside the range this app stores, so it is not imported.",
        "%(values)s are outside the range this app stores, so they are not imported.",
        count,
    ) % {"values": listed}


def _mismatch_sentence(values: list[str], hidden: int) -> str:
    listed = ", ".join(values)
    if hidden:
        listed = gettext("%(values)s and %(count)s more") % {
            "values": listed,
            "count": num(hidden),
        }
    return gettext("%(values)s do not form a blood pressure reading, so they are not imported.") % {
        "values": listed
    }


def _confirm_summary(created: int, panels: int) -> str:
    readings = _count_phrase(
        ngettext("%(count)s new reading", "%(count)s new readings", created), created
    )
    new_panels = _count_phrase(
        ngettext("%(count)s new panel", "%(count)s new panels", panels), panels
    )
    return gettext("Confirming stores %(readings)s and %(panels)s.") % {
        "readings": readings,
        "panels": new_panels,
    }


def _replay_offered(report: dict) -> bool:
    return any((report["already_imported"] is not None, report["skipped"], report["conflicts"]))


def _preview_summary(report: dict, readings, file_name: str) -> dict:
    rejected = report["rejected"]
    conflicts = [item for item in rejected if item.kind == CONFLICT]
    invalid = [item for item in rejected if item.kind == INVALID]
    unstorable = [item for item in rejected if item.kind == UNSTORABLE]
    mismatched = [item for item in rejected if item.kind == MISMATCH]
    ordered = sorted(readings, key=lambda reading: reading.at, reverse=True)
    shown = ordered[:PREVIEW_READING_LIMIT]
    invalid_stamps = [_stamp(item.at) for item in invalid[:WARNING_ROW_LIMIT]]
    return {
        "file_name": file_name,
        "counts": {field: report[field] for field in REPORTED},
        "readings_total": report["readings"],
        "readings_in_file": len(ordered),
        "readings_shown": len(shown),
        "already_imported": (
            None if report["already_imported"] is None else _stamp(report["already_imported"])
        ),
        "readings": [
            {
                "at": _stamp(reading.at),
                "code": reading.metric,
                "value": _decimal_text(reading.value),
            }
            for reading in shown
        ],
        "conflicts": [
            {
                "at": _stamp(item.at),
                "code": item.metric,
                "stored": _decimal_text(item.stored),
                "incoming": _decimal_text(item.incoming),
            }
            for item in conflicts[:WARNING_ROW_LIMIT]
        ],
        "conflict_total": len(conflicts),
        "conflict_hidden": len(conflicts) - len(conflicts[:WARNING_ROW_LIMIT]),
        "invalid": invalid_stamps,
        "invalid_total": len(invalid),
        "invalid_hidden": len(invalid) - len(invalid[:WARNING_ROW_LIMIT]),
        "unstorable": [
            {
                "at": _stamp(item.at),
                "code": item.metric,
                "value": _decimal_text(item.incoming),
            }
            for item in unstorable[:WARNING_ROW_LIMIT]
        ],
        "unstorable_total": len(unstorable),
        "unstorable_hidden": len(unstorable) - len(unstorable[:WARNING_ROW_LIMIT]),
        "mismatch": [
            {
                "at": _stamp(item.at),
                "code": item.metric,
                "value": _decimal_text(item.incoming),
            }
            for item in mismatched[:WARNING_ROW_LIMIT]
        ],
        "mismatch_total": len(mismatched),
        "mismatch_hidden": len(mismatched) - len(mismatched[:WARNING_ROW_LIMIT]),
        "replay": _replay_offered(report),
        "time_zone": settings.OMRON_TIME_ZONE,
    }


def _preview_report(owner, path: Path) -> dict:
    with transaction.atomic():
        report = import_report(owner, path)
        transaction.set_rollback(True)
    return report


def _with_display_counts(summary: dict, content: bytes) -> dict | None:
    if "readings_in_file" in summary and "readings_shown" in summary:
        return summary
    try:
        total = len(parse_text(content.decode("utf-8-sig")))
    except UnknownReportError, UnicodeDecodeError:
        return None
    return summary | {"readings_in_file": total, "readings_shown": len(summary["readings"])}


def _display_summary(summary: dict) -> dict:
    counts = summary["counts"]
    unstorable = [
        item if "code" not in item else item | {"metric": _label(item["code"])}
        for item in summary.get("unstorable", [])
    ]
    mismatch = [
        item if "code" not in item else item | {"metric": _label(item["code"])}
        for item in summary.get("mismatch", [])
    ]
    return summary | {
        "confirm_summary": _confirm_summary(counts["created"], counts["panels"]),
        "warning_total": sum(
            summary.get(field, 0)
            for field in ("conflict_total", "invalid_total", "unstorable_total", "mismatch_total")
        ),
        "invalid_sentence": _invalid_sentence(
            summary["invalid"],
            summary["invalid_hidden"],
            summary.get("time_zone") or settings.OMRON_TIME_ZONE,
        ),
        "unstorable": unstorable,
        "mismatch": mismatch,
        "mismatch_sentence": _mismatch_sentence(
            [f"{item['metric']} {item['value']}" for item in mismatch],
            summary.get("mismatch_hidden", 0),
        ),
        "unstorable_sentence": _unstorable_sentence(
            [f"{item['metric']} {item['value']}" for item in unstorable],
            summary.get("unstorable_hidden", 0),
            summary.get("unstorable_total", 0),
        ),
        "readings": [
            reading
            if "code" not in reading
            else reading | {"label": _label(reading["code"]), "unit": _unit(reading["code"])}
            for reading in summary["readings"]
        ],
        "conflicts": [
            conflict if "code" not in conflict else conflict | {"metric": _label(conflict["code"])}
            for conflict in summary["conflicts"]
        ],
    }


def _imports_page(request, form, too_large=None):
    if too_large:
        form.fields["csv_file"].widget.attrs["aria-describedby"] = (
            "id_csv_file_helptext id_csv_file_error"
        )
    runs = import_runs(request.user)
    page = Paginator(runs, IMPORTS_PAGE_SIZE).get_page(request.GET.get("page"))
    return render(
        request,
        "records/imports.html",
        {
            "page": page,
            "has_runs": page.paginator.count > 0,
            "coverage": _coverage(request.user),
            "form": form,
            "too_large": too_large,
            "max_upload_bytes": MAX_UPLOAD_BYTES,
            "max_upload_megabytes": MAX_UPLOAD_MEGABYTES,
            "too_large_message": TOO_LARGE_MESSAGE,
        },
    )


def _pending_session(request) -> dict | None:
    stored = request.session.get(PENDING_IMPORT_KEY)
    return stored if isinstance(stored, dict) else None


def _discard_pending(request, import_id: str) -> None:
    pending.discard(import_id)
    request.session.pop(PENDING_IMPORT_KEY, None)


def _expired_preview(request, import_id: str):
    _discard_pending(request, import_id)
    messages.error(request, PREVIEW_EXPIRED_MESSAGE)
    return redirect("imports")


class UploadForm(forms.Form):
    csv_file = forms.FileField(
        label=gettext_lazy("OMRON connect CSV export"),
        help_text=format_lazy(
            gettext_lazy("Up to {size} MB. Nothing is written until you confirm on the next page."),
            size=MAX_UPLOAD_MEGABYTES,
        ),
        widget=forms.ClearableFileInput(attrs={"accept": ".csv,text/csv"}),
    )


def _handle_upload(request):
    content_length = request.META.get("CONTENT_LENGTH", "")
    size = int(content_length) if content_length.isdigit() else 0
    if size > MAX_REQUEST_BODY_BYTES:
        return _imports_page(request, UploadForm(), too_large=TOO_LARGE_MESSAGE)

    form = UploadForm(request.POST, request.FILES)
    if not form.is_valid():
        return _imports_page(request, form)
    upload_file = form.cleaned_data["csv_file"]
    if upload_file.size > MAX_UPLOAD_BYTES:
        form.add_error("csv_file", TOO_LARGE_MESSAGE)
        return _imports_page(request, form)

    content = upload_file.read()
    try:
        readings = parse_text(content.decode("utf-8-sig"))
    except UnicodeDecodeError:
        form.add_error("csv_file", NOT_UTF8_MESSAGE)
        return _imports_page(request, form)
    except UnknownReportError:
        form.add_error("csv_file", UNREADABLE_REPORT_MESSAGE)
        return _imports_page(request, form)
    if not readings:
        form.add_error("csv_file", NO_ROWS_MESSAGE)
        return _imports_page(request, form)

    previous = _pending_session(request)
    if previous:
        pending.discard(str(previous.get("id", "")))
    import_id = pending.new_import_id()
    try:
        staged = pending.save(import_id, upload_file.name, content)
        report = _preview_report(request.user, staged)
        pending.save_summary(import_id, _preview_summary(report, readings, upload_file.name))
    except UnknownReportError:
        pending.discard(import_id)
        form.add_error("csv_file", UNREADABLE_REPORT_MESSAGE)
        return _imports_page(request, form)
    except OSError, ValueError:
        pending.discard(import_id)
        form.add_error("csv_file", STORE_FAILED_MESSAGE)
        return _imports_page(request, form)

    request.session[PENDING_IMPORT_KEY] = {
        "id": import_id,
        "fingerprint": pending.fingerprint(content),
        "created_at": timezone.now().timestamp(),
    }
    return redirect("import_preview")


@login_required
def import_preview(request):
    pending.purge_stale()
    stored = _pending_session(request)
    if stored is None:
        messages.warning(request, PREVIEW_MISSING_MESSAGE)
        return redirect("imports")

    import_id = str(stored.get("id", ""))
    created_at = stored.get("created_at")
    fingerprint = str(stored.get("fingerprint", ""))
    if not isinstance(created_at, int | float):
        return _expired_preview(request, import_id)
    if timezone.now().timestamp() - created_at > pending.PENDING_TTL_SECONDS:
        return _expired_preview(request, import_id)

    summary = pending.load_summary(import_id)
    content = pending.read_staged(import_id)
    if summary is None or content is None:
        return _expired_preview(request, import_id)
    if not hmac.compare_digest(pending.fingerprint(content), fingerprint):
        _discard_pending(request, import_id)
        messages.error(request, PREVIEW_STALE_MESSAGE)
        return redirect("imports")

    if request.method == "POST":
        posted_id = request.POST.get("import_id", "")
        posted_fingerprint = request.POST.get("fingerprint", "")
        if posted_id != import_id or not hmac.compare_digest(posted_fingerprint, fingerprint):
            messages.error(request, PREVIEW_STALE_MESSAGE)
            return redirect("imports")
        if request.POST.get("action") == "cancel":
            _discard_pending(request, import_id)
            messages.info(request, PREVIEW_CANCELLED_MESSAGE)
            return redirect("imports")
        if request.POST.get("action") != "confirm":
            messages.error(request, PREVIEW_STALE_MESSAGE)
            return redirect("imports")
        staged = pending.staged_path(import_id)
        if staged is None:
            return _expired_preview(request, import_id)
        report = import_report(request.user, staged, replay=bool(request.POST.get("replay")))
        _discard_pending(request, import_id)
        messages.success(
            request,
            gettext("Imported %(file)s: %(counts)s.")
            % {"file": report["file_name"], "counts": _counts_line(report)},
        )
        return redirect("imports")

    summary = _with_display_counts(summary, content)
    if summary is None:
        return _expired_preview(request, import_id)
    return render(
        request,
        "records/import_preview.html",
        {
            "summary": _display_summary(summary),
            "import_id": import_id,
            "fingerprint": fingerprint,
        },
    )


def _span_text(delta: timedelta) -> str:
    return f"{delta.days}d {delta.seconds // 3600}h"


def _julian_days(value):
    return Func(value, function="julianday", output_field=FloatField())


def _gap_candidates(owner):
    moments = (
        Measurement.objects.filter(owner=owner)
        .order_by()
        .annotate(previous=Window(expression=Lag("at"), partition_by="metric", order_by="at"))
    )
    return (
        moments.filter(previous__isnull=False)
        .annotate(apart=_julian_days(F("at")) - _julian_days(F("previous")))
        .filter(apart__gt=GAP_DAYS - GAP_SLACK)
        .values_list("metric", "previous", "at")
    )


def _gaps(owner):
    gaps: dict[str, list[dict]] = {}
    candidates = sorted(_gap_candidates(owner), key=lambda row: (row[0], row[2]))
    for metric, before, after in candidates:
        if after - before > GAP:
            gaps.setdefault(metric, []).append(
                {"before": before, "after": after, "span": _span_text(after - before)}
            )
    return gaps


def _coverage(owner) -> dict:
    gaps = _gaps(owner)
    metrics = [
        {
            "metric": row["metric"],
            "label": _label(row["metric"]),
            "count": row["count"],
            "first": row["first"],
            "last": row["last"],
            "gaps": gaps.get(row["metric"], []),
        }
        for row in metric_bounds(owner)
    ]
    return {
        "readings": sum(row["count"] for row in metrics if row["metric"] != PANEL),
        "events": event_count(owner),
        "first": min((row["first"] for row in metrics), default=None),
        "last": max((row["last"] for row in metrics), default=None),
        "metrics": metrics,
        "gap_days": GAP.days,
        "gaps": sum(len(row["gaps"]) for row in metrics),
    }


@login_required
def imports(request):
    pending.purge_stale()
    if request.method == "POST":
        return _handle_upload(request)
    return _imports_page(request, UploadForm())


@login_required
@require_POST
def purge_import_run(request, pk):
    run = owner_runs(request.user).filter(pk=pk).first()
    if run is None:
        messages.error(request, RUN_NOT_FOUND_MESSAGE)
        return redirect("imports")
    if not request.POST.get("confirm"):
        messages.error(request, PURGE_UNCONFIRMED_MESSAGE)
        return redirect("imports")
    file_name = run.file_name
    rows = Measurement.objects.filter(import_run=run).count()
    try:
        call_command(
            "purge_import",
            id=run.pk,
            owner=request.user.get_username(),
            stdout=io.StringIO(),
        )
    except CommandError:
        messages.error(request, RUN_NOT_FOUND_MESSAGE)
        return redirect("imports")
    messages.success(
        request,
        ngettext(
            "Purged %(file)s: %(count)s measurement deleted.",
            "Purged %(file)s: %(count)s measurements deleted.",
            rows,
        )
        % {"file": file_name, "count": rows},
    )
    return redirect("imports")


class TokenForm(forms.Form):
    name = forms.CharField(
        max_length=64,
        label=gettext_lazy("Name"),
        help_text=gettext_lazy(
            "A name you will recognise, such as the device or script that uses it."
        ),
    )
    expires_in_days = forms.IntegerField(
        required=False,
        min_value=1,
        max_value=3650,
        label=gettext_lazy("Expires in days"),
        help_text=gettext_lazy(
            "Optional. Leave empty for a token that does not expire on its own."
        ),
    )

    def __init__(self, *args, owner=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.owner = owner

    def clean_name(self):
        name = self.cleaned_data["name"]
        if self.owner is not None and owner_tokens(self.owner).filter(name=name).exists():
            raise forms.ValidationError(TOKEN_NAME_TAKEN_MESSAGE)
        return name


@login_required
def tokens(request):
    secret = None
    created_name = ""
    if request.method == "POST":
        form = TokenForm(request.POST, owner=request.user)
        if form.is_valid():
            created_name = form.cleaned_data["name"]
            days = form.cleaned_data["expires_in_days"]
            expires_at = timezone.now() + timedelta(days=days) if days else None
            try:
                with transaction.atomic():
                    secret = issue(request.user, created_name, expires_at=expires_at)
            except IntegrityError:
                secret = None
                created_name = ""
                form.add_error("name", TOKEN_NAME_TAKEN_MESSAGE)
            else:
                messages.success(
                    request,
                    gettext("Created %(name)s. Copy the secret now; it is shown only once.")
                    % {"name": created_name},
                )
                form = TokenForm(owner=request.user)
    else:
        form = TokenForm(owner=request.user)
    return render(
        request,
        "records/tokens.html",
        {
            "tokens": owner_tokens(request.user),
            "form": form,
            "secret": secret,
            "created_name": created_name,
            "hide_language_form": secret is not None,
        },
    )


@login_required
@require_POST
def revoke_token(request, pk):
    token = owner_tokens(request.user).filter(pk=pk).first()
    if token is None:
        messages.error(request, TOKEN_MISSING_MESSAGE)
        return redirect("tokens")
    if token.revoked_at is not None:
        messages.info(request, gettext("%(name)s was already revoked.") % {"name": token.name})
        return redirect("tokens")
    token.revoked_at = timezone.now()
    token.save(update_fields=["revoked_at"])
    messages.success(
        request,
        gettext("Revoked %(name)s. Clients using it stop working now.") % {"name": token.name},
    )
    return redirect("tokens")


@login_required
@require_POST
def delete_token(request, pk):
    token = owner_tokens(request.user).filter(pk=pk).first()
    if token is None:
        messages.error(request, TOKEN_MISSING_MESSAGE)
        return redirect("tokens")
    if token.status == "active":
        messages.error(
            request,
            gettext("Revoke %(name)s first; a working token cannot be deleted.")
            % {"name": token.name},
        )
        return redirect("tokens")
    name = token.name
    token.delete()
    messages.success(
        request, gettext("Deleted %(name)s. That name can be used again.") % {"name": name}
    )
    return redirect("tokens")
