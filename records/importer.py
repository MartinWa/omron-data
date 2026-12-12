from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction

from parsing.report import Reading, parse_text

from .models import COMPONENTS, METRICS, PANEL, ImportRun, Measurement

_VALUE = Measurement._meta.get_field("value")
VALUE_STEP = Decimal(1).scaleb(-_VALUE.decimal_places)
VALUE_LIMIT = Decimal(1).scaleb(_VALUE.max_digits - _VALUE.decimal_places)
VALUE_TEXT_PLACES = _VALUE.decimal_places + 3
VALUE_TEXT_LENGTH = 13
VALUE_TEXT_FIXED_LIMIT = Decimal(1).scaleb(9)
VALUE_TEXT_DIGITS = 6
PLAUSIBLE = {
    "systolic_bp": (Decimal(50), Decimal(300)),
    "diastolic_bp": (Decimal(20), Decimal(200)),
    "pulse": (Decimal(20), Decimal(250)),
    "body_weight": (Decimal(10), Decimal(500)),
    "bmi": (Decimal(5), Decimal(100)),
    "body_fat_pct": (Decimal(1), Decimal(75)),
    "skeletal_muscle_pct": (Decimal(1), Decimal(90)),
    "body_water_pct": (Decimal(1), Decimal(90)),
    "visceral_fat": (Decimal(1), Decimal(60)),
    "resting_metabolism": (Decimal(200), Decimal(6000)),
    "impedance": (Decimal(50), Decimal(2000)),
    "fat_mass": (Decimal("0.5"), Decimal(300)),
    "body_temperature": (Decimal(25), Decimal(45)),
}
COUNTS = ("created", "skipped", "conflicts", "overwritten", "panels")
REPORTED = (*COUNTS, "invalid")
CONFLICT = "conflict"
INVALID = "invalid"
UNSTORABLE = "unstorable"
MISMATCH = "mismatch"


@dataclass(frozen=True)
class Rejected:
    kind: str
    at: datetime
    metric: str = ""
    stored: Decimal | None = None
    incoming: Decimal | None = None


def local_zone() -> ZoneInfo:
    return ZoneInfo(settings.OMRON_TIME_ZONE)


def _local(at: datetime, tz: ZoneInfo) -> datetime:
    return at.replace(tzinfo=tz)


def _instant(at: datetime) -> datetime:
    return at.astimezone(UTC).replace(tzinfo=None)


def _exists(at: datetime, tz: ZoneInfo) -> bool:
    return at.replace(tzinfo=tz).astimezone(UTC).astimezone(tz).replace(tzinfo=None) == at


def _stored_value(metric: str, value: Decimal) -> Decimal | None:
    if not value.is_finite() or value.copy_abs() >= VALUE_LIMIT:
        return None
    quantized = value.quantize(VALUE_STEP)
    if quantized.copy_abs() >= VALUE_LIMIT:
        return None
    bounds = PLAUSIBLE.get(metric)
    if bounds is not None and not bounds[0] <= quantized <= bounds[1]:
        return None
    return quantized


def _non_finite_text(value: Decimal) -> str:
    if value.is_snan():
        return "sNaN"
    if value.is_nan():
        return "NaN"
    return "-Infinity" if value.is_signed() else "Infinity"


def value_text(value: Decimal | None) -> str:
    if value is None:
        return ""
    if not value.is_finite():
        return _non_finite_text(value)
    if not value:
        return "0"
    if VALUE_STEP <= value.copy_abs() < VALUE_TEXT_FIXED_LIMIT:
        whole, _, fraction = f"{value:.{VALUE_TEXT_PLACES}f}".partition(".")
        text = f"{whole}.{fraction.rstrip('0')}".rstrip(".")
        if len(text) <= VALUE_TEXT_LENGTH:
            return text
    return f"{value:.{VALUE_TEXT_DIGITS}E}"


def _stored(owner, first: datetime, last: datetime) -> dict[tuple[str, datetime], Measurement]:
    rows = Measurement.objects.filter(owner=owner, at__gte=first, at__lte=last)
    return {(row.metric, _instant(row.at)): row for row in rows}


@transaction.atomic
def import_readings(
    owner,
    readings: list[Reading],
    *,
    overwrite: bool = False,
    run: ImportRun | None = None,
    rejected: list[Rejected] | None = None,
) -> dict[str, int]:
    tz = local_zone()
    counts: dict[str, int] = dict.fromkeys(REPORTED, 0)
    missing: set[datetime] = set()

    unique: dict[tuple[str, datetime], tuple[Reading, Decimal]] = {}
    unstorable_keys: set[tuple[str, datetime]] = set()
    for reading in readings:
        if not _exists(reading.at, tz):
            if reading.at not in missing:
                missing.add(reading.at)
                counts[INVALID] += 1
                if rejected is not None:
                    rejected.append(Rejected(INVALID, reading.at))
            continue
        key = (reading.metric, _instant(_local(reading.at, tz)))
        value = _stored_value(reading.metric, reading.value)
        if value is None:
            if key not in unstorable_keys:
                unstorable_keys.add(key)
                counts[INVALID] += 1
                if rejected is not None:
                    rejected.append(
                        Rejected(
                            UNSTORABLE,
                            _local(reading.at, tz),
                            reading.metric,
                            incoming=reading.value,
                        )
                    )
            continue
        if key in unique:
            counts["skipped"] += 1
            continue
        unique[key] = (reading, value)
    for instant in dict.fromkeys(instant for _, instant in unique):
        systolic = unique.get(("systolic_bp", instant))
        diastolic = unique.get(("diastolic_bp", instant))
        if systolic is None or diastolic is None or diastolic[1] < systolic[1]:
            continue
        for metric in ("systolic_bp", "diastolic_bp"):
            reading, _ = unique.pop((metric, instant))
            counts[INVALID] += 1
            if rejected is not None:
                rejected.append(
                    Rejected(MISMATCH, _local(reading.at, tz), metric, incoming=reading.value)
                )
    if not unique:
        return counts

    moments = [instant for _, instant in unique]
    first = min(moments).replace(tzinfo=UTC)
    last = max(moments).replace(tzinfo=UTC)
    existing = _stored(owner, first, last)

    rows: list[Measurement] = []
    changed: list[Measurement] = []
    conflicted: set[tuple[str, datetime]] = set()
    for (metric, instant), (reading, value) in unique.items():
        row = existing.get((metric, instant))
        if row is None:
            rows.append(
                Measurement(
                    owner=owner,
                    metric=metric,
                    at=_local(reading.at, tz),
                    value=value,
                    unit=METRICS[metric].unit,
                    note=reading.note,
                    import_run=run,
                )
            )
            counts["created"] += 1
            continue
        note = reading.note or row.note
        if row.value != value and not overwrite:
            counts["conflicts"] += 1
            conflicted.add((metric, instant))
            if rejected is not None:
                rejected.append(
                    Rejected(CONFLICT, _local(reading.at, tz), metric, row.value, value)
                )
        elif row.value == value and (note == row.note or not overwrite):
            counts["skipped"] += 1
            if not overwrite and not row.note and reading.note:
                row.note = reading.note
                changed.append(row)
        else:
            row.value = value
            row.note = note
            changed.append(row)
            counts["overwritten"] += 1

    notes: dict[datetime, str] = {}
    panel_at: dict[datetime, datetime] = {}
    for (metric, instant), (reading, _) in unique.items():
        if metric not in COMPONENTS:
            continue
        panel_at.setdefault(instant, _local(reading.at, tz))
        if reading.note and (metric, instant) not in conflicted:
            notes.setdefault(instant, reading.note)

    panels: list[Measurement] = []
    for instant, at in panel_at.items():
        if (PANEL, instant) in existing:
            continue
        panels.append(
            Measurement(
                owner=owner,
                metric=PANEL,
                at=at,
                unit="",
                note=notes.get(instant, ""),
                import_run=run,
            )
        )
        counts["panels"] += 1

    if changed:
        Measurement.objects.bulk_update(changed, ["value", "note"])
    if panels:
        Measurement.objects.bulk_create(panels)
    if rows:
        Measurement.objects.bulk_create(rows, ignore_conflicts=True)

    stored = _stored(owner, first, last) if rows or panels else existing

    linked: list[Measurement] = []
    refreshed: list[Measurement] = []
    for instant in panel_at:
        panel = stored.get((PANEL, instant))
        if panel is None:
            continue
        for metric in COMPONENTS:
            component = stored.get((metric, instant))
            if component is None or component.parent_id == panel.pk:
                continue
            component.parent = panel
            linked.append(component)
        note = notes.get(instant, "")
        rewrite = bool(note) and (panel.note != note if overwrite else not panel.note)
        if rewrite:
            panel.note = note
            refreshed.append(panel)

    if linked:
        Measurement.objects.bulk_update(linked, ["parent"])
    if refreshed:
        Measurement.objects.bulk_update(refreshed, ["note"])

    return counts


def _rejected_entirely(run: ImportRun) -> bool:
    touched = run.created + run.panels + run.skipped + run.conflicts + run.overwritten
    return run.readings > 0 and touched == 0


def _span(readings: list[Reading], tz: ZoneInfo) -> tuple[datetime | None, datetime | None]:
    moments = [_local(reading.at, tz) for reading in readings if _exists(reading.at, tz)]
    if not moments:
        return (None, None)
    return (min(moments), max(moments))


@transaction.atomic
def import_report(
    owner, path: Path, *, overwrite: bool = False, replay: bool = False
) -> dict[str, object]:
    content = path.read_bytes()
    digest = sha256(content).hexdigest()
    result: dict[str, object] = {
        "file_name": path.name,
        "readings": 0,
        **dict.fromkeys(REPORTED, 0),
        "rejected": [],
        "run": None,
        "already_imported": None,
    }

    if not (overwrite or replay):
        recorded = list(
            ImportRun.objects.filter(owner=owner, content_sha256=digest).order_by("-imported_at")
        )
        if recorded and not all(_rejected_entirely(run) for run in recorded):
            result["already_imported"] = recorded[0].imported_at
            return result

    readings = parse_text(content.decode("utf-8-sig"))
    result["readings"] = len(readings)

    first_at, last_at = _span(readings, local_zone())
    run = ImportRun.objects.create(
        owner=owner,
        file_name=path.name,
        content_sha256=digest,
        readings=len(readings),
        first_at=first_at,
        last_at=last_at,
    )
    rejected: list[Rejected] = []
    counts = import_readings(owner, readings, overwrite=overwrite, run=run, rejected=rejected)
    result.update(counts)
    result["rejected"] = rejected
    for field in COUNTS:
        setattr(run, field, counts[field])
    run.save(update_fields=list(COUNTS))
    result["run"] = run
    return result
