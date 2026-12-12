import html
import math
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext

from records.models import COMPONENTS, METRICS, PANEL, ImportRun, Measurement
from records.reports import (
    BOOKKEEPING_METRICS,
    CARD_ROW_LIMIT,
    COMPOSITION_METRICS,
    HEATMAP_WEEKS,
    MAX_BAR_BUCKETS,
    METRIC_DOMAINS,
    METRIC_LABELS,
    RANGE_KEYS,
    TALL_CHART_HEIGHT,
    WEEKDAYS,
    WEIGHT_METRICS,
    _bp_category,
    _bucket_count,
    _day_start,
    _diastolic_tone,
    _fetch_window,
    _history,
    _reference_tone,
    _rolling_average,
    _tick_bucket_label,
    build_metric_report,
    build_report_composition,
    build_report_consistency,
    build_report_weight,
    build_reports,
    period_label,
)

SPAN = 60
STEP = 3
PINNED_TODAY = date(2026, 3, 18)
CSRF = re.compile(rb'name="csrfmiddlewaretoken" value="[^"]*"')
NONCE = re.compile(rb' nonce="[^"]*"')
COORDINATES = re.compile(r'\b(?:x|y|width|height|cx|cy|dx|dy|points)="([^"]*)"')
SVG_OPEN = re.compile(r"<svg[^>]*>")
RAW_FLOAT = re.compile(r"\d+\.\d{3,}")
DELTA = re.compile(
    r'<span class="delta[^"]* delta-(?P<kind>\w+)">\s*'
    r'<span aria-hidden="true">(?P<arrow>[^<]*(?:<abbr\b[^>]*>[^<]*</abbr>)?)</span>\s*'
    r'<span class="visually-hidden">(?P<words>[^<]+)</span>',
    re.S,
)


def stable_body(content: bytes) -> bytes:
    return NONCE.sub(b"", CSRF.sub(b"", content))


def zone() -> ZoneInfo:
    return ZoneInfo(settings.OMRON_TIME_ZONE)


def moment(day: date) -> datetime:
    return datetime.combine(day, time(8, 0), tzinfo=zone())


def measurement(owner, metric: str, at: datetime, value, note: str = "") -> Measurement:
    return Measurement(
        owner=owner,
        metric=metric,
        at=at,
        value=Decimal(str(value)),
        unit=METRICS[metric].unit,
        note=note,
    )


def history(owner, today: date) -> None:
    rows = []
    for index, offset in enumerate(range(0, SPAN, STEP)):
        day = today - timedelta(days=offset)
        at = moment(day)
        panel = Measurement(owner=owner, metric=PANEL, at=at, unit="", note="resting")
        rows.append(panel)
        for metric, value in (
            ("systolic_bp", 126 + index % 5),
            ("diastolic_bp", 78 + index % 4),
            ("pulse", 64 + index % 6),
        ):
            rows.append(measurement(owner, metric, at, value, "resting"))
        for metric, value in (
            ("body_weight", round(72.5 + (index % 7) * 0.2, 1)),
            ("body_fat_pct", round(22.0 + (index % 3) * 0.3, 1)),
            ("skeletal_muscle_pct", round(38.4 - (index % 4) * 0.1, 1)),
            ("visceral_fat", 7 + index % 2),
            ("resting_metabolism", 1620 + index),
            ("impedance", 486 + index % 9),
        ):
            rows.append(measurement(owner, metric, at, value))
    Measurement.objects.bulk_create(rows)
    for row in rows:
        if row.metric in {"systolic_bp", "diastolic_bp", "pulse"}:
            row.parent = Measurement.objects.get(owner=owner, metric=PANEL, at=row.at)
    run = ImportRun.objects.create(
        owner=owner,
        file_name="history.csv",
        content_sha256="h" * 64,
        readings=len(rows),
    )
    ImportRun.objects.filter(pk=run.pk).update(imported_at=moment(today))


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch):
    monkeypatch.setattr(timezone, "localdate", lambda: PINNED_TODAY)
    return PINNED_TODAY


@pytest.fixture
def owner(db):
    user = get_user_model().objects.create_user(username="reports")
    history(user, timezone.localdate())
    return user


@pytest.fixture
def signed_in(client, owner):
    client.force_login(owner)
    return client


def content_of(response) -> str:
    return response.content.decode()


def hrefs(body: str) -> list[str]:
    return [html.unescape(match) for match in re.findall(r'href="([^"]+)"', body)]


def query_of(link: str) -> dict[str, list[str]]:
    return parse_qs(urlparse(link).query)


def links_with(body: str, key: str) -> list[dict[str, list[str]]]:
    return [params for params in map(query_of, hrefs(body)) if key in params]


def group(body: str, label: str) -> str:
    start = body.index(f'aria-label="{label}">')
    return body[start : body.index("</span>", start)]


def composition_card(body: str) -> str:
    return body.split('class="card report-card"', 1)[1].split("</section>", 1)[0]


def heatmap_grid(body: str) -> str:
    start = body.index('class="heatmap-grid"')
    end = body.index('class="heat-legend"')
    return body[start:end]


def delta_blocks(body: str) -> list[tuple[str, str, str]]:
    return [match.groups() for match in DELTA.finditer(body)]


def weigh_ins(owner, today: date, offsets: list[int]) -> None:
    Measurement.objects.bulk_create(
        [
            measurement(owner, "body_weight", moment(today - timedelta(days=offset)), 72.0)
            for offset in offsets
        ]
    )


def centre(bar) -> float:
    return bar["x"] + bar["width"] / 2


def bp_url() -> str:
    return reverse("report_metric", kwargs={"metric": PANEL})


def chart_pages() -> list[str]:
    return [
        reverse("report_weight"),
        reverse("report_composition"),
        reverse("report_consistency"),
        bp_url(),
        reverse("report_metric", kwargs={"metric": "body_weight"}),
    ]


@pytest.mark.django_db
def test_the_first_visit_sends_anonymous_visitors_to_the_login_page(client):
    response = client.get(reverse("reports"))

    assert response.status_code == 302
    assert reverse("login") in response.url


def test_the_nav_marks_reports_active_on_every_report_page(signed_in):
    pages = [
        reverse("reports"),
        reverse("report_weight"),
        reverse("report_composition"),
        reverse("report_consistency"),
        bp_url(),
        reverse("report_metric", kwargs={"metric": "body_weight"}),
        reverse("report_metric", kwargs={"metric": "pulse"}),
    ]
    for page in pages:
        body = content_of(signed_in.get(page))
        assert 'href="/reports/" class="active" aria-current="page"' in body

    body = content_of(signed_in.get(reverse("reports")))
    assert body.count('aria-current="page"') == 2
    drill = content_of(signed_in.get(reverse("report_metric", kwargs={"metric": "pulse"})))
    assert drill.count('aria-current="page"') == 1


def test_no_report_page_carries_a_back_link(signed_in):
    pages = [
        reverse("reports"),
        *chart_pages(),
        reverse("report_metric", kwargs={"metric": "pulse"}),
    ]
    for page in pages:
        body = content_of(signed_in.get(page))

        assert "report-back" not in body
        assert "←" not in body


def test_the_sub_nav_lists_the_five_sections_and_marks_the_active_one(signed_in):
    sections = ["Overview", "Blood pressure", "Weight", "Body composition", "Consistency"]
    cases = [
        (reverse("reports"), "Overview"),
        (bp_url(), "Blood pressure"),
        (reverse("report_weight"), "Weight"),
        (reverse("report_composition"), "Body composition"),
        (reverse("report_consistency"), "Consistency"),
        (reverse("report_metric", kwargs={"metric": "body_weight"}), "Weight"),
        (
            reverse("report_metric", kwargs={"metric": "body_fat_pct"}),
            "Body composition",
        ),
        (
            reverse("report_metric", kwargs={"metric": "visceral_fat"}),
            "Body composition",
        ),
        (reverse("report_metric", kwargs={"metric": "pulse"}), None),
    ]
    for page, active in cases:
        body = content_of(signed_in.get(page, {"range": "90d"}))
        nav = body.split('aria-label="Report sections">', 1)[1].split("</nav>", 1)[0]
        labels = [
            match[1]
            for match in re.findall(
                r'<a class="segmented-item[^"]*" href="([^"]+)"[^>]*>([^<]+)</a>', nav
            )
        ]
        assert labels == sections
        marked = re.findall(
            r'<a class="segmented-item is-current" href="([^"]+)" aria-current="page">([^<]+)</a>',
            nav,
        )
        if active is None:
            assert marked == []
        else:
            assert len(marked) == 1
            assert marked[0][1] == active
        queries = {urlparse(href).path: query_of(href) for href in hrefs(nav)}
        drilled = {
            reverse("report_metric", kwargs={"metric": "body_fat_pct"}): "body_fat_pct",
            reverse("report_metric", kwargs={"metric": "visceral_fat"}): "visceral_fat",
        }.get(page)
        assert queries.pop("/reports/composition/") == (
            {"range": ["90d"], "metric": [drilled]} if drilled else {"range": ["90d"]}
        )
        assert set(queries) == {
            "/reports/",
            "/reports/blood_pressure/",
            "/reports/weight/",
            "/reports/consistency/",
        }
        assert all(query == {"range": ["90d"]} for query in queries.values())


def test_the_section_nav_switches_between_the_weight_and_composition_pages(signed_in):
    body = content_of(
        signed_in.get(reverse("report_composition"), {"range": "1y", "metric": "visceral_fat"})
    )
    nav = body.split('aria-label="Report sections">', 1)[1].split("</nav>", 1)[0]
    queries = {urlparse(href).path: query_of(href) for href in hrefs(nav)}

    assert list(queries) == [
        "/reports/",
        "/reports/blood_pressure/",
        "/reports/weight/",
        "/reports/composition/",
        "/reports/consistency/",
    ]
    assert queries["/reports/composition/"] == {"range": ["1y"], "metric": ["visceral_fat"]}
    for path in (
        "/reports/",
        "/reports/blood_pressure/",
        "/reports/weight/",
        "/reports/consistency/",
    ):
        assert queries[path] == {"range": ["1y"]}

    weight = signed_in.get("/reports/weight/?range=1y")
    weight_nav = (
        content_of(weight).split('aria-label="Report sections">', 1)[1].split("</nav>", 1)[0]
    )
    current = re.findall(
        r'<a class="segmented-item is-current" href="([^"]+)" aria-current="page">([^<]+)</a>',
        weight_nav,
    )

    assert weight.status_code == 200
    assert weight.context["range_key"] == "1y"
    assert current == [("/reports/weight/?range=1y", "Weight")]
    assert 'href="/reports/composition/?range=1y"' in weight_nav
    assert "metric=" not in weight_nav


def test_the_section_nav_keeps_a_custom_window_on_every_item(signed_in):
    body = content_of(
        signed_in.get(
            reverse("report_composition"),
            {**_custom(date(2026, 3, 1), date(2026, 3, 10)), "metric": "visceral_fat"},
        )
    )
    nav = body.split('aria-label="Report sections">', 1)[1].split("</nav>", 1)[0]
    queries = {urlparse(href).path: query_of(href) for href in hrefs(nav)}
    window = {"range": ["custom"], "from": ["2026-03-01"], "to": ["2026-03-10"]}

    assert queries["/reports/composition/"] == {**window, "metric": ["visceral_fat"]}
    for path in (
        "/reports/",
        "/reports/blood_pressure/",
        "/reports/weight/",
        "/reports/consistency/",
    ):
        assert queries[path] == window


def test_the_dedicated_paths_beat_the_metric_slug(signed_in):
    for name in ("report_weight", "report_composition", "report_consistency"):
        response = signed_in.get(reverse(name))

        assert response.status_code == 200
        assert response.resolver_match.url_name == name


def test_the_new_pages_return_200_with_their_cards(signed_in):
    weight = signed_in.get(reverse("report_weight"), {"range": "90d"})
    weight_body = content_of(weight)
    assert weight.status_code == 200
    assert weight.context["weight"]["has_points"] is True
    assert "composition" not in weight.context
    assert weight_body.count('class="chart chart-lines"') == 1
    assert "Line: 7-day rolling average." in weight_body
    assert 'role="group" aria-label="Body composition metric"' not in weight_body
    assert 'class="heatmap-grid"' not in weight_body

    composition = signed_in.get(reverse("report_composition"), {"range": "90d"})
    composition_body = content_of(composition)
    assert composition.status_code == 200
    assert composition.context["composition"]["has_points"] is True
    assert "weight" not in composition.context
    assert composition_body.count('class="chart chart-lines"') == 1
    assert 'role="group" aria-label="Body composition metric"' in composition_body
    assert 'class="heatmap-grid"' not in composition_body

    consistency = signed_in.get(reverse("report_consistency"), {"range": "90d"})
    consistency_body = content_of(consistency)
    assert consistency.status_code == 200
    assert consistency.context["weekly"]["has_points"] is True
    assert 'class="heatmap-grid"' in consistency_body
    assert consistency.context["weekday"]["has_points"] is True
    assert consistency_body.count('class="chart chart-bars"') == 2
    assert consistency_body.count('class="chart chart-lines"') == 0


def test_the_weight_page_sends_a_composition_metric_on_to_the_composition_page(signed_in):
    response = signed_in.get(reverse("report_weight"), {"range": "90d", "metric": "impedance"})

    assert response.status_code == 302
    assert response["Location"] == "/reports/composition/?range=90d&metric=impedance"


def test_the_redirect_keeps_a_custom_window_and_the_chosen_metric(signed_in):
    params = {**_custom(date(2026, 3, 1), date(2026, 3, 10)), "metric": "visceral_fat"}
    response = signed_in.get(reverse("report_weight"), params)

    assert response.status_code == 302
    assert response["Location"] == (
        "/reports/composition/?range=custom&from=2026-03-01&to=2026-03-10&metric=visceral_fat"
    )


def test_the_redirect_lands_on_the_composition_page_with_that_metric_chosen(signed_in):
    response = signed_in.get(
        reverse("report_weight"), {"range": "90d", "metric": "impedance"}, follow=True
    )

    assert response.redirect_chain == [("/reports/composition/?range=90d&metric=impedance", 302)]
    assert response.status_code == 200
    assert response.resolver_match.url_name == "report_composition"
    assert response.context["range_key"] == "90d"
    assert response.context["composition"]["metric"] == "impedance"
    assert response.context["report_nav"][3]["current"] is True


def test_the_weight_page_still_renders_its_own_card_without_a_composition_metric(signed_in):
    for params in ({}, {"range": "90d"}, {"range": "90d", "metric": "bogus"}):
        response = signed_in.get(reverse("report_weight"), params)
        body = content_of(response)

        assert response.status_code == 200, params
        assert response.context["weight"]["has_points"] is True
        assert "composition" not in response.context
        assert "single" not in response.context
        assert "<h1>Weight</h1>" in body
        assert 'role="group" aria-label="Body composition metric"' not in body
        assert 'role="group" aria-label="Weight metric"' in body
        assert "chart chart-lines" in body
        assert "7-day average" in body


def test_the_weight_page_switches_to_bmi_without_leaving_the_page(owner, client):
    today = timezone.localdate()
    Measurement.objects.bulk_create(
        [
            measurement(owner, "bmi", moment(today - timedelta(days=offset)), 24.5 + offset)
            for offset in (1, 2, 4)
        ]
    )
    client.force_login(owner)

    response = client.get(reverse("report_weight"), {"range": "30d", "metric": "bmi"})
    body = content_of(response)
    card = response.context["single"]

    assert response.status_code == 200
    assert response.context["metric"] == "bmi"
    assert "weight" not in response.context
    assert card["label"] == "BMI"
    assert card["unit"] == ""
    assert card["chart"]["aria_label"].startswith("BMI from ")
    assert card["note"] == "BMI as your export reported it, not a calculated figure."
    assert card["has_points"] is True
    assert [row["value"] for row in card["rows"]] == ["28.5", "26.5", "25.5"]
    assert "<h2>BMI</h2>" in body
    assert card["note"] in body
    assert (
        'class="segmented-item is-current" href="?range=30d&amp;metric=bmi" aria-current="true"'
        in body
    )
    assert [(o["key"], o["current"]) for o in response.context["metric_options"]] == [
        ("body_weight", False),
        ("bmi", True),
    ]


def test_each_section_page_stacks_its_one_card_full_width_like_the_blood_pressure_page(signed_in):
    weight = content_of(signed_in.get(reverse("report_weight"), {"range": "90d"}))
    composition = content_of(signed_in.get(reverse("report_composition"), {"range": "90d"}))

    for body, heading in (
        (weight, "<h1>Weight</h1>"),
        (composition, "<h1>Body composition</h1>"),
    ):
        assert 'class="report-grid"' not in body
        assert body.count('class="card report-card"') == 1
        assert heading in body
        assert body.count('viewBox="0 0 720 380"') == 1

    assert "<h2>Weight</h2>" in weight
    assert "<h2>Body fat &amp; skeletal muscle</h2>" in composition
    assert "<h2>Body fat &amp; skeletal muscle</h2>" not in weight
    assert "<h2>Weight</h2>" not in composition


def test_the_blood_pressure_metric_page_renders_the_real_panel(signed_in):
    response = signed_in.get(bp_url(), {"range": "90d"})
    body = content_of(response)

    assert response.status_code == 200
    assert response.context["has_points"] is True
    assert response.context["range_empty"] is False
    assert "No blood pressure readings" not in body
    assert body.count('class="chart chart-lines"') == 2
    assert "chart-band" not in body
    assert 'class="chart-dot series-1 cat-elevated"' in body
    assert 'class="chart-dot series-1 cat-stage1"' in body
    assert 'class="chart-dot series-2 cat-stage1"' in body
    assert '<th scope="col" class="num">Systolic</th>' in body
    assert "126/78 mmHg" in body
    assert 'class="segmented-item is-current" href="?range=90d" aria-current="true">' in body
    card = response.context["blood_pressure"]
    assert [line["label"] for line in card["chart"]["lines"]] == [
        "Systolic",
        "Diastolic",
        "Systolic 7-day average",
        "Diastolic 7-day average",
    ]


@pytest.mark.django_db
def test_the_blood_pressure_page_shows_the_notice_when_the_range_has_none(client, db):
    user = get_user_model().objects.create_user(username="bp-stale")
    today = timezone.localdate()
    at = moment(today - timedelta(days=400))
    panel = Measurement.objects.create(owner=user, metric=PANEL, at=at, unit="", note="")
    for metric, value in (("systolic_bp", 128), ("diastolic_bp", 80), ("pulse", 70)):
        row = measurement(user, metric, at, value)
        row.parent = panel
        Measurement.objects.create(
            owner=user, metric=metric, at=at, value=Decimal(str(value)), unit=METRICS[metric].unit
        )
    Measurement.objects.create(
        owner=user,
        metric="body_weight",
        at=moment(today),
        value=Decimal("72.0"),
        unit="kg",
        note="",
    )
    client.force_login(user)

    response = client.get(bp_url(), {"range": "30d"})
    body = content_of(response)

    assert response.status_code == 200
    assert response.context["range_empty"] is True
    assert "No blood pressure readings in" in body
    assert "Show all time" in body


def test_the_overview_is_four_cards_of_numbers_with_no_chart_of_any_kind(signed_in):
    response = signed_in.get(reverse("reports"))
    body = content_of(response)

    assert response.status_code == 200
    assert response.context["has_data"] is True
    assert body.count('<section class="card report-card">') == 4
    assert '<div class="report-grid report-grid-2x2">' in body
    assert body.count("report-grid-2x2") == 1
    assert 'class="chart' not in body
    assert "<polyline" not in body
    assert "<table" not in body
    assert 'class="data-table"' not in body
    assert 'class="chart-legend"' not in body
    assert 'class="heatmap-grid"' not in body
    assert "legend-swatch" not in body


def test_every_overview_card_head_links_to_its_page_with_the_selected_range(signed_in):
    body = content_of(signed_in.get(reverse("reports"), {"range": "90d"}))

    for href in (
        "/reports/blood_pressure/?range=90d",
        "/reports/weight/?range=90d",
        "/imports/",
    ):
        assert f'<h2><a href="{href}">' in body
    for metric in ("body_fat_pct", "skeletal_muscle_pct"):
        assert (
            f'<a class="record-name" href="/reports/composition/?range=90d&amp;metric={metric}">'
            in body
        )
    assert "<h2>Body composition</h2>" not in body


@pytest.mark.django_db
def test_every_overview_card_head_keeps_a_custom_window(client, db):
    user = get_user_model().objects.create_user(username="overview-window")
    Measurement.objects.create(
        owner=user,
        metric="body_weight",
        at=moment(date(2026, 3, 5)),
        value=Decimal("72.0"),
        unit="kg",
        note="",
    )
    client.force_login(user)

    response = client.get(reverse("reports"), _custom(date(2026, 3, 1), date(2026, 3, 10)))
    body = content_of(response)
    window = "range=custom&amp;from=2026-03-01&amp;to=2026-03-10"

    assert response.status_code == 200
    for page in ("blood_pressure", "weight"):
        assert f'<h2><a href="/reports/{page}/?{window}">' in body
    for metric in ("body_fat_pct", "skeletal_muscle_pct"):
        assert (
            f'<a class="record-name" href="/reports/composition/?{window}&amp;metric={metric}">'
            in body
        )


def test_the_overview_blood_pressure_card_names_the_pair_the_category_and_the_change(signed_in):
    response = signed_in.get(reverse("reports"))
    body = content_of(response)
    card = response.context["blood_pressure"]

    assert card["latest"] == "126/78 mmHg"
    assert card["category"]["text"] == "Elevated"
    assert card["change"]["text"] == "−4 mmHg"
    assert card["change"]["direction"] == "down"
    assert card["change"]["tone"] == "better"
    assert card["change"]["aria"] == "down 4 mmHg versus the first reading in the range"
    assert card["note"] == f"{response.context['period_label']} · 10 readings"
    assert (
        '<p class="report-fact">\n'
        '      <span>126/78 mmHg · <span class="band-warn">Elevated</span></span>'
    ) in body
    assert card["change_label"] == "Systolic"
    assert '<span class="muted report-change">Systolic</span>' in body
    assert '<span class="delta report-change delta-better">' in body
    assert "−4 mmHg" in body
    assert card["note"] in body


def test_the_overview_weight_card_names_the_latest_weight_and_the_change(signed_in):
    response = signed_in.get(reverse("reports"))
    body = content_of(response)
    card = response.context["weight"]

    assert card["latest"] == "72.5 kg"
    assert card["change"]["text"] == "−0.4 kg"
    assert card["change"]["tone"] == "neutral"
    assert card["change"]["aria"] == "down 0.4 kg versus the first reading in the range"
    assert card["note"] == f"{response.context['period_label']} · 10 readings"
    assert '<p class="report-fact">\n      <span>72.5 kg</span>' in body
    assert "−0.4 kg" in body


def test_the_overview_composition_card_shows_both_metrics_with_change_and_count(signed_in):
    response = signed_in.get(reverse("reports"))
    body = content_of(response)
    rows = {row["key"]: row for row in response.context["composition"]["rows"]}

    assert [row["label"] for row in response.context["composition"]["rows"]] == [
        "Body fat",
        "Skeletal muscle",
    ]
    assert rows["body_fat_pct"]["latest"] == "22.0%"
    assert "note" not in rows["body_fat_pct"]
    assert rows["body_fat_pct"]["change"]["text"] == "—"
    assert rows["body_fat_pct"]["change"]["aria"] == (
        "unchanged versus the first reading in the range"
    )
    assert rows["skeletal_muscle_pct"]["latest"] == "38.4%"
    assert rows["skeletal_muscle_pct"]["change"]["text"] == "+0.1"
    assert rows["skeletal_muscle_pct"]["change"]["tone"] == "neutral"
    assert response.context["composition"]["note"] == (
        f"{response.context['period_label']} · 10 readings"
    )
    assert response.context["composition"]["note"] in body
    assert rows["body_fat_pct"]["url"] == "/reports/composition/?range=30d&metric=body_fat_pct"
    assert rows["skeletal_muscle_pct"]["url"] == (
        "/reports/composition/?range=30d&metric=skeletal_muscle_pct"
    )
    assert (
        '<a class="record-name" href="/reports/composition/?range=30d&amp;metric=body_fat_pct">'
        "Body fat</a>" in body
    )
    assert (
        '<a class="record-name" href="/reports/composition/?range=30d&amp;metric=skeletal_muscle_pct">'
        "Skeletal muscle</a>" in body
    )
    assert "<span>22.0%</span>" in body
    assert '<span class="delta report-change delta-neutral">' in body
    assert '<span class="record-detail muted small">' not in body
    assert 'class="record-value"' not in body
    assert '+0.1 <abbr title="percentage points">pp</abbr>' in body


@pytest.mark.django_db
def test_the_composition_foot_line_counts_the_moments_the_two_metrics_share(client, db):
    user = get_user_model().objects.create_user(username="shared-moments")
    today = timezone.localdate()
    Measurement.objects.bulk_create(
        [
            measurement(user, "body_fat_pct", moment(today - timedelta(days=5)), 22.0),
            measurement(user, "skeletal_muscle_pct", moment(today - timedelta(days=3)), 38.4),
        ]
    )
    client.force_login(user)

    response = client.get(reverse("reports"), {"range": "30d"})
    note = response.context["composition"]["note"]
    rows = response.context["composition"]["rows"]

    assert [row["latest"] for row in rows] == ["22.0%", "38.4%"]
    assert note == f"{response.context['period_label']} · 2 readings"
    assert note in content_of(response)


@pytest.mark.django_db
def test_the_composition_change_is_spoken_in_percentage_points(client, db):
    user = get_user_model().objects.create_user(username="percentage-points")
    today = timezone.localdate()
    earlier = moment(today - timedelta(days=5))
    panel = Measurement.objects.create(owner=user, metric=PANEL, at=earlier, unit="", note="")
    now = Measurement.objects.create(owner=user, metric=PANEL, at=moment(today), unit="", note="")
    Measurement.objects.bulk_create(
        [
            measurement(user, "body_fat_pct", earlier, 20.0),
            measurement(user, "body_fat_pct", moment(today), 25.0),
            measurement(user, "body_weight", earlier, 72.0),
            measurement(user, "body_weight", moment(today), 71.0),
            Measurement(
                owner=user,
                metric="systolic_bp",
                at=earlier,
                value=Decimal("130"),
                unit="mmHg",
                note="",
                parent=panel,
            ),
            Measurement(
                owner=user,
                metric="diastolic_bp",
                at=earlier,
                value=Decimal("80"),
                unit="mmHg",
                note="",
                parent=panel,
            ),
            Measurement(
                owner=user,
                metric="systolic_bp",
                at=moment(today),
                value=Decimal("126"),
                unit="mmHg",
                note="",
                parent=now,
            ),
            Measurement(
                owner=user,
                metric="diastolic_bp",
                at=moment(today),
                value=Decimal("78"),
                unit="mmHg",
                note="",
                parent=now,
            ),
        ]
    )
    client.force_login(user)

    response = client.get(reverse("reports"), {"range": "30d"})
    body = content_of(response)
    change = response.context["composition"]["rows"][0]["change"]

    assert change["text"] == "+5.0"
    assert change["aria"] == "up 5.0 percentage points versus the first reading in the range"
    assert gettext("percentage points") == "percentage points"
    assert '<span aria-hidden="true">+5.0 <abbr title="percentage points">pp</abbr></span>' in body
    assert '<span class="visually-hidden">up 5.0 percentage points' in body
    assert "%" not in change["text"]
    weight = response.context["weight"]["change"]
    blood_pressure = response.context["blood_pressure"]["change"]
    assert weight["text"].endswith(" kg")
    assert blood_pressure["text"].endswith(" mmHg")


@pytest.mark.django_db
def test_a_flat_composition_change_shows_no_unit(client, db):
    user = get_user_model().objects.create_user(username="flat-percentage")
    today = timezone.localdate()
    Measurement.objects.bulk_create(
        [
            measurement(user, "body_fat_pct", moment(today - timedelta(days=5)), 22.0),
            measurement(user, "body_fat_pct", moment(today), 22.0),
        ]
    )
    client.force_login(user)

    response = client.get(reverse("reports"), {"range": "30d"})
    body = content_of(response)
    change = response.context["composition"]["rows"][0]["change"]

    assert change["text"] == "—"
    assert change["direction"] == "flat"
    assert '<span aria-hidden="true">—</span>' in body
    assert "<abbr" not in body
    assert " pp" not in body


def test_the_spoken_composition_unit_comes_from_the_catalogue(signed_in):
    english = content_of(signed_in.get(reverse("reports")))
    change = signed_in.get(reverse("reports")).context["composition"]["rows"][1]["change"]

    assert gettext("percentage points") == "percentage points"
    assert change["aria"] == "up 0.1 percentage points versus the first reading in the range"
    assert '<abbr title="percentage points">pp</abbr>' in english

    signed_in.cookies[settings.LANGUAGE_COOKIE_NAME] = "sv"
    response = signed_in.get(reverse("reports"))
    swedish_body = content_of(response)
    swedish = response.context["composition"]["rows"][1]["change"]

    with translation.override("sv"):
        unit = gettext("percentage points")
    assert unit == "procentenheter"
    assert f'<abbr title="{unit}">pp</abbr>' in swedish_body
    assert f" {unit}" in swedish["aria"]
    assert "percentage points" not in swedish["aria"]


@pytest.mark.django_db
def test_the_overview_says_when_the_window_holds_no_composition_readings(client, db):
    user = get_user_model().objects.create_user(username="overview-weight-only")
    today = timezone.localdate()
    weigh_ins(user, today, [0])
    Measurement.objects.create(
        owner=user,
        metric="body_fat_pct",
        at=moment(today - timedelta(days=400)),
        value=Decimal("22.0"),
        unit="%",
        note="",
    )
    client.force_login(user)

    response = client.get(reverse("reports"), {"range": "30d"})
    body = content_of(response)
    rows = response.context["composition"]["rows"]

    assert [row["latest"] for row in rows] == [None, None]
    assert all(row["change"] is None for row in rows)
    assert all(row["empty"].startswith("No readings in ") for row in rows)
    assert body.count("No readings in ") == 3
    assert "<span>22.0%</span>" not in body
    assert "<span>72.0 kg</span>" in body


@pytest.mark.django_db
def test_the_overview_shows_no_change_line_for_a_single_reading(client, db):
    user = get_user_model().objects.create_user(username="overview-one-reading")
    today = timezone.localdate()
    at = moment(today)
    panel = Measurement.objects.create(owner=user, metric=PANEL, at=at, unit="", note="")
    for metric, value in (("systolic_bp", 128), ("diastolic_bp", 81)):
        Measurement.objects.create(
            owner=user,
            metric=metric,
            at=at,
            value=Decimal(str(value)),
            unit=METRICS[metric].unit,
            note="",
            parent=panel,
        )
    Measurement.objects.create(
        owner=user, metric="body_fat_pct", at=at, value=Decimal("22.0"), unit="%", note=""
    )
    Measurement.objects.create(
        owner=user, metric="body_weight", at=at, value=Decimal("72.0"), unit="kg", note=""
    )
    client.force_login(user)

    response = client.get(reverse("reports"), {"range": "7d"})
    body = content_of(response)

    assert response.status_code == 200
    assert response.context["blood_pressure"]["latest"] == "128/81 mmHg"
    assert response.context["blood_pressure"]["change"] is None
    assert response.context["weight"]["latest"] == "72.0 kg"
    assert response.context["weight"]["change"] is None
    assert all(row["change"] is None for row in response.context["composition"]["rows"])
    assert 'class="delta ' not in body


@pytest.mark.django_db
def test_the_overview_imports_card_names_the_newest_run_and_its_counters(client, owner):
    run = ImportRun.objects.create(
        owner=owner,
        file_name="newest.csv",
        content_sha256="n" * 64,
        readings=9,
        created=4,
        skipped=2,
        conflicts=1,
        overwritten=3,
        first_at=moment(date(2026, 3, 1)),
        last_at=moment(date(2026, 3, 15)),
    )
    ImportRun.objects.filter(pk=run.pk).update(imported_at=moment(timezone.localdate()))
    client.force_login(owner)

    response = client.get(reverse("reports"))
    body = content_of(response)
    card = response.context["imports"]

    assert card["imported"] == timezone.localdate()
    assert (card["created"], card["skipped"], card["conflicts"], card["overwritten"]) == (
        4,
        2,
        1,
        3,
    )
    assert f"Last import {timezone.localdate().isoformat()}" in body
    facts = body.split('class="import-facts"', 1)[1].split("</dl>", 1)[0]
    for label, value in (
        ("Created", "4"),
        ("Skipped", "2"),
        ("Conflicts", "1"),
        ("Overwritten", "3"),
    ):
        assert f"<dt>{label}</dt>" in facts
        assert f"<dd>{value}</dd>" in facts
    assert "<dd>2026-03-01 – 2026-03-15</dd>" in facts


@pytest.mark.django_db
def test_the_overview_imports_card_says_so_when_nothing_was_imported(client, db):
    user = get_user_model().objects.create_user(username="overview-no-import")
    Measurement.objects.create(
        owner=user,
        metric="body_weight",
        at=moment(timezone.localdate()),
        value=Decimal("72.0"),
        unit="kg",
        note="",
    )
    client.force_login(user)

    response = client.get(reverse("reports"))
    body = content_of(response)

    assert response.context["imports"] is None
    assert "No imports yet." in body
    assert 'class="import-facts"' not in body


def test_every_metric_is_reachable_from_the_page_of_its_session(signed_in):
    weight_body = content_of(signed_in.get(reverse("report_weight"), {"range": "90d"}))
    composition_body = content_of(signed_in.get(reverse("report_composition"), {"range": "90d"}))
    bp = signed_in.get(bp_url(), {"range": "90d"})

    weight_pills = {params["metric"][0] for params in links_with(weight_body, "metric")}
    composition_pills = {params["metric"][0] for params in links_with(composition_body, "metric")}

    assert weight_pills == set(WEIGHT_METRICS)
    assert composition_pills == set(COMPOSITION_METRICS)
    assert bp.context["blood_pressure"]["pulse_chart"] is not None
    assert PANEL not in weight_pills | composition_pills
    reachable = weight_pills | composition_pills | {"pulse", PANEL, *COMPONENTS}
    assert set(METRICS) - set(BOOKKEEPING_METRICS) - reachable == set()
    assert BOOKKEEPING_METRICS == ("average_weight_reported", "average_fat_mass")


def test_the_overview_carries_no_kpi_strip_extremes_list_or_section_blurbs(signed_in):
    body = content_of(signed_in.get(reverse("reports")))

    assert "report-kpis" not in body
    assert "stat-grid" not in body
    assert "Extremes" not in body
    assert "Highest, lowest and latest per metric" not in body
    assert "Open the blood-pressure page" not in body
    assert "Open consistency" not in body
    assert "AHA category:" not in body
    assert body.count('<li class="record-row report-metric-row">') == 2


def test_the_default_range_is_thirty_days(signed_in):
    context = signed_in.get(reverse("reports")).context

    assert context["range_key"] == "30d"
    assert context["range"]["start"] == timezone.localdate() - timedelta(days=29)
    assert context["range"]["end"] == timezone.localdate()
    assert context["range"]["previous"]["end"] == timezone.localdate() - timedelta(days=30)


@pytest.mark.parametrize("key", RANGE_KEYS)
def test_each_range_key_renders_and_marks_the_current_option(signed_in, key):
    response = signed_in.get(reverse("reports"), {"range": key})
    body = content_of(response)
    options = group(body, "Date range")

    assert response.status_code == 200
    assert response.context["range_key"] == key
    if key == "custom":
        button = re.search(
            r'<button type="button" popovertarget="custom-range-popover" aria-expanded="false" '
            r'class="segmented-item is-current" aria-current="true">([^<]+)</button>',
            options,
        )
        assert button
        assert button.group(1).startswith("Custom")
    else:
        assert (
            f'class="segmented-item is-current" href="?range={key}" aria-current="true">' in options
        )
        current = re.findall(r'class="segmented-item is-current" href="\?range=([^"&]+)', options)
        assert current == [key]


def test_an_unknown_range_key_falls_back_to_the_default(signed_in):
    response = signed_in.get(reverse("reports"), {"range": "forever"})

    assert response.status_code == 200
    assert response.context["range_key"] == "30d"


def custom_params(today, back=13, to_back=4):
    return {
        "range": "custom",
        "from": (today - timedelta(days=back)).isoformat(),
        "to": (today - timedelta(days=to_back)).isoformat(),
    }


def _custom(from_day, to_day):
    return {"range": "custom", "from": from_day.isoformat(), "to": to_day.isoformat()}


def test_the_custom_button_and_popover_are_on_every_report_page(signed_in):
    today = timezone.localdate()
    params = custom_params(today)
    for page in [reverse("reports"), *chart_pages()]:
        response = signed_in.get(page, params)
        body = content_of(response)

        assert response.status_code == 200
        assert response.context["range_key"] == "custom"
        options = group(body, "Date range")
        button = re.search(
            r'<button type="button" popovertarget="custom-range-popover" aria-expanded="false" '
            r'class="segmented-item is-current" aria-current="true">([^<]+)</button>',
            options,
        )
        assert button
        assert button.group(1) == f"Custom · {response.context['range']['label']}"
        assert '<div id="custom-range-popover" popover class="range-popover">' in body
        popover = body.split('id="custom-range-popover"', 1)[1].split("</form>", 1)[0]
        assert 'method="get"' in popover
        assert '<input type="hidden" name="range" value="custom">' in popover
        assert (
            f'<input id="range-from" type="date" name="from" value="{params["from"]}">' in popover
        )
        assert f'<input id="range-to" type="date" name="to" value="{params["to"]}">' in popover
        assert ">Apply</button>" in popover
        assert popover.count('<div class="range-field">') == 2
        assert '<button class="btn btn-primary btn-sm" type="submit">Apply</button>' in popover
        bar = body.split('class="report-toolbar filters"', 1)[1].split(
            'id="custom-range-popover"', 1
        )[0]
        assert 'type="date"' not in bar


def test_submitting_the_popover_form_applies_the_chosen_window(signed_in):
    today = timezone.localdate()
    page = signed_in.get(reverse("reports"), {"range": "90d"})
    popover = content_of(page).split('id="custom-range-popover"', 1)[1].split("</form>", 1)[0]
    fields = dict(re.findall(r'name="([^"]+)" value="([^"]*)"', popover))
    assert fields["range"] == "custom"
    date_from = today - timedelta(days=20)
    date_to = today - timedelta(days=6)
    fields.update({"from": date_from.isoformat(), "to": date_to.isoformat()})

    response = signed_in.get(reverse("reports"), fields)

    assert response.status_code == 200
    assert response.context["range_key"] == "custom"
    assert response.context["range"]["key"] == "custom"
    assert response.context["range"]["start"] == date_from
    assert response.context["range"]["end"] == date_to


def test_the_custom_form_keeps_the_metric_param_only_when_present(signed_in):
    body = content_of(
        signed_in.get(reverse("report_composition"), {"range": "30d", "metric": "impedance"})
    )
    form = body.split('id="custom-range-popover"', 1)[1].split("</form>", 1)[0]
    assert '<input type="hidden" name="metric" value="impedance">' in form

    body = content_of(signed_in.get(reverse("reports"), {"range": "30d"}))
    form = body.split('id="custom-range-popover"', 1)[1].split("</form>", 1)[0]
    assert 'name="metric"' not in form

    drill = content_of(
        signed_in.get(reverse("report_metric", kwargs={"metric": "pulse"}), {"range": "90d"})
    )
    form = drill.split('id="custom-range-popover"', 1)[1].split("</form>", 1)[0]
    assert 'name="metric"' not in form


def test_the_popover_dates_default_to_the_current_window_when_switching_from_another_range(
    signed_in,
):
    today = timezone.localdate()
    body = content_of(signed_in.get(reverse("reports"), {"range": "90d"}))
    popover = body.split('id="custom-range-popover"', 1)[1].split("</form>", 1)[0]

    assert (
        f'<input id="range-from" type="date" name="from" value="{(today - timedelta(days=89)).isoformat()}">'
        in popover
    )
    assert f'<input id="range-to" type="date" name="to" value="{today.isoformat()}">' in popover


def test_both_weight_pages_carry_the_same_toolbar_dates(client, owner):
    empty = get_user_model().objects.create_user(username="weight-toolbar-empty")
    today = timezone.localdate()
    client.force_login(owner)

    def dates(response) -> tuple:
        return response.context["custom_from"], response.context["custom_to"]

    def popover(response) -> str:
        body = content_of(response)
        return body.split('id="custom-range-popover"', 1)[1].split("</form>", 1)[0]

    for key in RANGE_KEYS:
        params = {"range": key}
        card = client.get(reverse("report_weight"), params)
        drill = client.get(reverse("report_metric", kwargs={"metric": "body_weight"}), params)

        assert dates(card) == dates(drill), key
        assert popover(card) == popover(drill), key

    client.force_login(empty)
    for key in RANGE_KEYS:
        params = {"range": key}
        card = client.get(reverse("report_weight"), params)
        drill = client.get(reverse("report_metric", kwargs={"metric": "body_weight"}), params)

        assert dates(card) == dates(drill), key

    assert dates(
        client.get(reverse("report_metric", kwargs={"metric": "body_weight"}), {"range": "all"})
    ) == ((today - timedelta(days=29)).isoformat(), today.isoformat())


def test_the_other_pills_drop_from_and_to(signed_in):
    today = timezone.localdate()
    body = content_of(signed_in.get(reverse("reports"), custom_params(today)))
    options = group(body, "Date range")

    assert re.search(
        r'<button type="button" popovertarget="custom-range-popover" aria-expanded="false" class="segmented-item',
        options,
    )
    hrefs_found = re.findall(r'href="([^"]+)"', options)
    assert len(hrefs_found) == len(RANGE_KEYS) - 1
    for href in hrefs_found:
        params = query_of(html.unescape(href))
        assert params["range"] != ["custom"]
        assert "from" not in params
        assert "to" not in params


def test_the_custom_range_resolves_on_the_page(signed_in):
    today = timezone.localdate()
    date_from = today - timedelta(days=13)
    date_to = today - timedelta(days=4)
    response = signed_in.get(reverse("reports"), custom_params(today))
    context = response.context

    assert context["range_key"] == "custom"
    assert context["range"]["key"] == "custom"
    assert context["range"]["start"] == date_from
    assert context["range"]["end"] == date_to
    assert context["range"]["previous"] == {
        "start": date_from - timedelta(days=10),
        "end": date_from - timedelta(days=1),
    }
    assert context["period_label"].endswith(str(date_to.year))
    assert "versus the first reading in the range" in content_of(response)


def test_a_custom_end_in_the_future_is_clamped_to_today(signed_in):
    today = timezone.localdate()
    params = {
        "range": "custom",
        "from": (today - timedelta(days=9)).isoformat(),
        "to": (today + timedelta(days=30)).isoformat(),
    }
    response = signed_in.get(reverse("reports"), params)

    assert response.context["range"]["key"] == "custom"
    assert response.context["range"]["end"] == today
    assert f'<input id="range-to" type="date" name="to" value="{today.isoformat()}">' in content_of(
        response
    )


def test_a_broken_custom_range_falls_back_to_the_default_window(signed_in):
    today = timezone.localdate()
    cases = [
        {"range": "custom"},
        {"range": "custom", "from": "not-a-date", "to": (today - timedelta(days=5)).isoformat()},
        {
            "range": "custom",
            "from": (today - timedelta(days=2)).isoformat(),
            "to": (today - timedelta(days=5)).isoformat(),
        },
        {
            "range": "custom",
            "from": (today + timedelta(days=3)).isoformat(),
            "to": (today + timedelta(days=9)).isoformat(),
        },
    ]
    for params in cases:
        response = signed_in.get(reverse("reports"), params)

        assert response.context["range_key"] == "custom", params
        assert response.context["range"]["key"] == "30d", params
        assert response.context["range"]["start"] == today - timedelta(days=29), params
        assert response.context["range"]["end"] == today, params


def test_the_consistency_cards_work_for_a_custom_window(signed_in):
    today = timezone.localdate()
    date_from = today - timedelta(days=40)
    response = signed_in.get(
        reverse("report_consistency"),
        {"range": "custom", "from": date_from.isoformat(), "to": today.isoformat()},
    )
    body = content_of(response)

    assert response.status_code == 200
    assert response.context["range"]["key"] == "custom"
    assert response.context["weekly"]["has_points"] is True
    assert 'class="heatmap-grid"' in body
    assert 'class="chart chart-bars"' in body
    bars = response.context["weekly"]["chart"]["bars"]
    assert bars[-1]["in_progress"] is True
    assert any(bar["partial"] for bar in bars)


def test_a_custom_range_across_a_year_boundary_labels_january_ticks_with_the_year(client, db):
    user = get_user_model().objects.create_user(username="custom-years")
    for day, weight in ((date(2025, 12, 20), "72.0"), (date(2026, 1, 10), "71.5")):
        Measurement.objects.create(
            owner=user,
            metric="body_weight",
            at=moment(day),
            value=Decimal(weight),
            unit="kg",
            note="",
        )

    across = build_report_weight(
        user, {"range": "custom", "from": "2025-12-20", "to": "2026-01-10"}, date(2026, 1, 10)
    )
    labels = [label["label"] for label in across["weight"]["chart"]["xlabels"]]

    assert "3 Jan 2026" in labels
    assert "20 Dec" in labels
    assert all("2025" not in label for label in labels if "Jan" not in label)


def test_the_last_seven_days_chip_is_offered_first_and_custom_last(signed_in):
    body = content_of(signed_in.get(reverse("reports")))
    options_group = group(body, "Date range")
    options = re.findall(r'href="\?range=([^"&]+)[^"]*"[^>]*>([^<]+)</a>', options_group)

    assert [key for key, _ in options] == list(RANGE_KEYS)[:-1]
    assert options[0] == ("7d", "Last 7 days")
    assert options[-1] == ("all", "All time")
    assert re.search(
        r'<button type="button" popovertarget="custom-range-popover"[^>]*>Custom</button>',
        options_group,
    )

    response = signed_in.get(reverse("reports"), {"range": "7d"})
    today = timezone.localdate()

    assert response.status_code == 200
    assert response.context["range_key"] == "7d"
    assert response.context["range"]["start"] == today - timedelta(days=6)
    assert response.context["range"]["end"] == today
    assert response.context["range"]["previous"] == {
        "start": today - timedelta(days=13),
        "end": today - timedelta(days=7),
    }
    card = response.context["blood_pressure"]

    assert card["note"] == f"{period_label(today - timedelta(days=6), today)} · 3 readings"
    assert card["note"] in content_of(response)


def test_the_dedicated_pages_render_the_taller_chart_frame(signed_in):
    for page in chart_pages():
        body = content_of(signed_in.get(page))

        assert 'viewBox="0 0 720 380"' in body
        assert 'viewBox="0 0 720 240"' not in body

    overview = content_of(signed_in.get(reverse("reports")))
    assert 'class="chart chart-' not in overview


def test_range_and_metric_links_preserve_each_other(signed_in):
    body = content_of(
        signed_in.get(reverse("report_composition"), {"range": "1y", "metric": "impedance"})
    )

    range_links = links_with(group(body, "Date range"), "range")
    metric_links = links_with(group(body, "Body composition metric"), "metric")
    assert range_links
    assert metric_links
    assert {params["metric"][0] for params in range_links} == {"impedance"}
    assert {params["range"][0] for params in metric_links} == {"1y"}


def test_a_one_point_series_still_draws_a_marker(client, db):
    user = get_user_model().objects.create_user(username="single")
    at = moment(timezone.localdate())
    panel = Measurement.objects.create(owner=user, metric=PANEL, at=at, unit="", note="")
    for metric, value in (("systolic_bp", 128), ("diastolic_bp", 81), ("pulse", 66)):
        Measurement.objects.create(
            owner=user,
            metric=metric,
            at=at,
            value=Decimal(str(value)),
            unit=METRICS[metric].unit,
            note="",
            parent=panel,
        )
    client.force_login(user)

    body = content_of(client.get(bp_url(), {"range": "all"}))

    assert '<circle class="chart-dot series-1 cat-' in body
    assert '<rect class="chart-dot series-2 cat-' in body
    assert body.count("<circle") >= 2


def test_an_empty_range_shows_the_notice_without_a_traceback(client, db):
    user = get_user_model().objects.create_user(username="stale")
    old = moment(timezone.localdate() - timedelta(days=400))
    Measurement.objects.create(
        owner=user,
        metric="body_weight",
        at=old,
        value=Decimal("80.5"),
        unit="kg",
        note="",
    )
    client.force_login(user)

    response = client.get(reverse("reports"), {"range": "30d"})
    body = content_of(response)

    assert response.status_code == 200
    assert response.context["range_empty"] is True
    assert "No readings in" in body
    assert "Show all time" in body
    assert 'class="card report-card"' not in body
    assert 'class="chart chart-' not in body


def test_an_empty_database_shows_the_import_call_to_action(client, db):
    user = get_user_model().objects.create_user(username="nothing")
    client.force_login(user)

    body = content_of(client.get(reverse("reports")))

    assert "No readings yet." in body
    assert 'href="/imports/"' in body
    assert "Import a CSV export" in body
    assert 'class="card report-card"' not in body


@pytest.mark.django_db
def test_the_composition_page_offers_the_import_when_there_are_no_readings_yet(client, db):
    user = get_user_model().objects.create_user(username="nothing-to-compose")
    client.force_login(user)

    response = client.get(reverse("report_composition"))
    body = content_of(response)

    assert response.status_code == 200
    assert response.context["has_data"] is False
    assert "<h1>Body composition</h1>" in body
    assert "No readings yet." in body
    assert "Import an OMRON connect CSV export to see body composition here." in body
    assert 'class="card report-card"' not in body


@pytest.mark.django_db
def test_the_composition_page_shows_the_notice_when_the_range_holds_no_readings(client, db):
    user = get_user_model().objects.create_user(username="fat-stale")
    old = moment(timezone.localdate() - timedelta(days=400))
    Measurement.objects.create(
        owner=user,
        metric="body_fat_pct",
        at=old,
        value=Decimal("22.0"),
        unit="%",
        note="",
    )
    client.force_login(user)

    response = client.get(reverse("report_composition"), {"range": "30d"})
    body = content_of(response)

    assert response.status_code == 200
    assert response.context["range_empty"] is True
    assert "No readings in" in body
    assert "Show all time" in body
    assert 'class="card report-card"' not in body
    assert "<h1>Body composition</h1>" in body


@pytest.mark.django_db
def test_the_composition_card_names_the_metric_with_nothing_in_the_window(client, db):
    user = get_user_model().objects.create_user(username="weight-without-fat")
    today = timezone.localdate()
    weigh_ins(user, today, [0])
    Measurement.objects.create(
        owner=user,
        metric="body_fat_pct",
        at=moment(today - timedelta(days=400)),
        value=Decimal("22.0"),
        unit="%",
        note="",
    )
    client.force_login(user)

    response = client.get(reverse("report_composition"), {"range": "30d"})
    body = content_of(response)
    visceral = content_of(
        client.get(reverse("report_composition"), {"range": "30d", "metric": "visceral_fat"})
    )

    assert response.context["range_empty"] is False
    assert response.context["composition"]["has_points"] is False
    assert "No body fat &amp; skeletal muscle readings in" in body
    assert 'class="card report-card"' in body
    assert "No visceral fat readings in" in visceral


def test_every_svg_carries_a_role_and_a_label(signed_in):
    charts = []
    for page in chart_pages():
        body = content_of(signed_in.get(page))
        charts += [tag for tag in SVG_OPEN.findall(body) if 'class="chart chart-' in tag]

    assert len(charts) == 7
    for tag in charts:
        assert 'role="img"' in tag
        label = tag.split('aria-label="', 1)[1].split('"', 1)[0]
        assert label.strip()
        assert "nan" not in label.lower()
        assert "none" not in label.lower()


def range_params(today):
    for key in RANGE_KEYS:
        if key == "custom":
            yield _custom(today - timedelta(days=13), today - timedelta(days=4))
        else:
            yield {"range": key}


def test_no_chart_attribute_carries_nan_inf_or_none(signed_in):
    today = timezone.localdate()
    for page in [reverse("reports"), *chart_pages()]:
        for params in range_params(today):
            body = content_of(signed_in.get(page, params))
            for match in COORDINATES.finditer(body):
                value = match.group(1).lower()
                assert "nan" not in value
                assert "inf" not in value
                assert "none" not in value


def test_every_chart_coordinate_is_numeric(signed_in):
    checked = 0
    for page in chart_pages():
        body = content_of(signed_in.get(page))
        for match in COORDINATES.finditer(body):
            for token in match.group(1).replace(",", " ").split():
                assert float(token) == float(token)
                checked += 1
    assert checked > 100


def test_the_heatmap_is_a_fixed_strip_of_the_last_fifty_three_whole_weeks(signed_in):
    today = timezone.localdate()
    grid_end = today + timedelta(days=6 - today.weekday())
    grid_start = grid_end - timedelta(days=HEATMAP_WEEKS * 7 - 1)
    custom = {
        "range": "custom",
        "from": (today - timedelta(days=40)).isoformat(),
        "to": today.isoformat(),
    }

    for params in (
        {"range": "7d"},
        {"range": "30d"},
        {"range": "90d"},
        {"range": "1y"},
        {"range": "all"},
        custom,
    ):
        response = signed_in.get(reverse("report_consistency"), params)
        body = content_of(response)
        consistency = response.context["consistency"]
        weeks = consistency["weeks"]
        grid = heatmap_grid(body)

        assert len(weeks) == HEATMAP_WEEKS, params
        assert grid.count('<div class="heatmap-col">') == HEATMAP_WEEKS, params
        assert grid.count("heat-cell") == 7 * HEATMAP_WEEKS, params
        assert all(len(week["cells"]) == 7 for week in weeks), params
        assert [week["cells"][0]["date"] for week in weeks] == [
            grid_start + timedelta(days=7 * column) for column in range(HEATMAP_WEEKS)
        ], params
        assert weeks[-1]["cells"][-1]["date"] == grid_end, params
        assert consistency["window_label"] == period_label(grid_start, today), params
        assert "is-outside" in grid, params
        assert "clamped" not in consistency and "clamped_days" not in consistency, params
        assert "capped to the most recent" not in body, params
        assert "Mon" in body and "Sun" in body and "Less" in body and "More" in body, params


def test_the_highlight_dims_the_days_outside_the_selected_range(signed_in):
    today = timezone.localdate()
    grid_end = today + timedelta(days=6 - today.weekday())
    grid_start = grid_end - timedelta(days=HEATMAP_WEEKS * 7 - 1)

    for key in ("7d", "30d", "90d", "1y"):
        response = signed_in.get(reverse("report_consistency"), {"range": key})
        body = content_of(response)
        consistency = response.context["consistency"]
        rng = response.context["range"]
        cells = [cell for week in consistency["weeks"] for cell in week["cells"]]
        active = [cell for cell in cells if cell["level"] is not None]
        lit = [cell for cell in active if not cell["dimmed"]]
        dimmed = [cell for cell in active if cell["dimmed"]]

        assert len(cells) == 7 * HEATMAP_WEEKS, key
        assert len(active) == (today - grid_start).days + 1, key
        assert [cell["date"] for cell in cells if cell["level"] is None] == [
            today + timedelta(days=offset) for offset in range(1, (grid_end - today).days + 1)
        ], key
        assert consistency["highlighted"] is True, key
        assert [cell["date"] for cell in lit] == [
            rng["start"] + timedelta(days=offset)
            for offset in range((rng["end"] - rng["start"]).days + 1)
        ], key
        assert [cell["date"] for cell in dimmed] == [cell["date"] for cell in active][
            : len(active) - len(lit)
        ], key
        assert all(cell["title"] for cell in dimmed), key
        assert heatmap_grid(body).count("is-dimmed") == len(dimmed), key
        assert 'class="chart-note">Highlighted cells mark ' in body, key


def test_the_strip_names_the_highlighted_period_once(signed_in):
    response = signed_in.get(reverse("report_consistency"), {"range": "30d"})
    body = content_of(response)
    note = re.search(r'<p class="chart-note">Highlighted cells mark ([^<]+)\.</p>', body)

    assert note
    assert note.group(1) == response.context["range"]["label"]
    assert body.count("Highlighted cells mark") == 1


def test_a_history_older_than_the_strip_highlights_and_dims_nothing(client, db):
    user = get_user_model().objects.create_user(username="long-strip")
    today = timezone.localdate()
    Measurement.objects.bulk_create(
        [
            measurement(user, "body_weight", moment(today - timedelta(days=offset)), 72.0)
            for offset in (0, 400)
        ]
    )
    client.force_login(user)

    response = client.get(reverse("report_consistency"), {"range": "all"})
    body = content_of(response)
    consistency = response.context["consistency"]

    cells = [cell for week in consistency["weeks"] for cell in week["cells"]]

    assert consistency["highlighted"] is False
    assert any(cell["level"] is not None for cell in cells)
    assert not any(cell["dimmed"] for cell in cells)
    assert "is-dimmed" not in heatmap_grid(body)
    assert "Highlighted cells mark" not in body


def test_the_card_head_names_the_fixed_strip_not_the_toolbar_range(signed_in):
    today = timezone.localdate()
    response = signed_in.get(reverse("report_consistency"), {"range": "7d"})
    consistency = response.context["consistency"]
    body = content_of(response)
    grid_end = today + timedelta(days=6 - today.weekday())
    grid_start = grid_end - timedelta(days=HEATMAP_WEEKS * 7 - 1)

    head = body.split("<h2>Consistency</h2>", 1)[1].split("</div>", 1)[0]

    assert consistency["window_label"] == period_label(grid_start, today)
    assert consistency["window_label"] != response.context["range"]["label"]
    assert period_label(grid_start, today) in head
    assert response.context["range"]["label"] not in head
    assert "20 days with readings · 20 readings" in head
    assert "capped to the most recent" not in head


def test_the_heatmap_still_renders_when_the_selected_range_holds_nothing(client, db):
    user = get_user_model().objects.create_user(username="empty-window-strip")
    today = timezone.localdate()
    old = today - timedelta(days=10)
    Measurement.objects.create(
        owner=user,
        metric="body_weight",
        at=moment(old),
        value=Decimal("72.0"),
        unit="kg",
        note="",
    )
    client.force_login(user)

    response = client.get(reverse("report_consistency"), {"range": "7d"})
    body = content_of(response)
    consistency = response.context["consistency"]
    grid = heatmap_grid(body)
    cells = [cell for week in consistency["weeks"] for cell in week["cells"]]
    reading_day = [cell for cell in cells if cell["date"] == old]

    assert response.context["range_empty"] is True
    assert "No readings in" in body
    assert 'class="card report-card"' in body
    assert grid.count('<div class="heatmap-col">') == HEATMAP_WEEKS
    assert len(reading_day) == 1
    assert reading_day[0]["dimmed"] is True
    assert 'class="chart-note">Highlighted cells mark ' in body
    assert [cell["level"] for cell in cells if cell["dimmed"]] and not [
        cell for cell in cells if not cell["dimmed"] and cell["level"]
    ]
    assert "Readings per weekday" not in body
    assert "Readings per week" not in body


@pytest.mark.django_db
def test_the_empty_strip_still_draws_its_columns(client, db):
    user = get_user_model().objects.create_user(username="before-the-strip")
    today = timezone.localdate()
    Measurement.objects.create(
        owner=user,
        metric="body_weight",
        at=moment(today - timedelta(days=400)),
        value=Decimal("72.0"),
        unit="kg",
        note="",
    )
    client.force_login(user)

    response = client.get(reverse("report_consistency"), {"range": "all"})
    body = content_of(response)
    grid = heatmap_grid(body)
    consistency = response.context["consistency"]

    assert response.status_code == 200
    assert consistency["heat_rows"] == []
    assert consistency["readings"] == 0
    assert grid.count('<div class="heatmap-col">') == HEATMAP_WEEKS
    assert grid.count("heat-cell") == 7 * HEATMAP_WEEKS
    assert f"No readings in {consistency['window_label']}." in body


def test_a_range_ending_mid_week_in_the_past_dims_the_trailing_days(client, db):
    user = get_user_model().objects.create_user(username="end-before-today")
    today = timezone.localdate()
    end = today - timedelta(days=7)
    strip_end = end + timedelta(days=6 - end.weekday())
    Measurement.objects.bulk_create(
        [
            measurement(user, "body_weight", moment(end - timedelta(days=offset)), 72.0)
            for offset in (0, 3)
        ]
    )
    client.force_login(user)

    response = client.get(
        reverse("report_consistency"),
        {
            "range": "custom",
            "from": (today - timedelta(days=400)).isoformat(),
            "to": end.isoformat(),
        },
    )
    body = content_of(response)
    consistency = response.context["consistency"]
    cells = [cell for week in consistency["weeks"] for cell in week["cells"]]

    assert response.context["range"]["start"] < consistency["weeks"][0]["cells"][0]["date"]
    assert response.context["range"]["end"] == end
    assert consistency["highlighted"] is True
    assert [cell["date"] for cell in cells if cell["dimmed"]] == [
        end + timedelta(days=offset) for offset in range(1, (strip_end - end).days + 1)
    ]
    assert not [cell for cell in cells if cell["date"] <= end and cell["dimmed"]]
    assert heatmap_grid(body).count("is-dimmed") == (strip_end - end).days
    assert 'class="chart-note">Highlighted cells mark ' in body
    assert consistency["weeks"][-1]["cells"][-1]["date"] == strip_end


def test_the_weekly_and_weekday_cards_still_follow_the_selected_range(signed_in):
    for key, span in (("7d", 7), ("30d", 30), ("90d", 90), ("1y", 365), ("all", SPAN - STEP + 1)):
        response = signed_in.get(reverse("report_consistency"), {"range": key})
        rng = response.context["range"]
        weekly = response.context["weekly"]
        weekday = response.context["weekday"]

        assert (rng["end"] - rng["start"]).days + 1 == span, key
        assert len(weekly["chart"]["bars"]) == _bucket_count(rng["start"], rng["end"], "week"), key
        assert weekly["chart"]["bars"][-1]["in_progress"] is True, key
        assert weekly["total"] == weekday["total"] == response.context["readings_total"], key
        assert len(weekday["chart"]["bars"]) == 7, key
        assert weekday["chart"]["aria_label"].startswith("Readings per weekday from "), key


def test_the_heatmap_week_headings_never_collide(signed_in):
    today = timezone.localdate()
    grid_end = today + timedelta(days=6 - today.weekday())
    weeks = signed_in.get(reverse("report_consistency"), {"range": "7d"}).context["consistency"][
        "weeks"
    ]
    step = max(1, math.ceil(len(weeks) / 8))
    labeled = [column for column, week in enumerate(weeks) if week["label"]]

    assert len(weeks) == HEATMAP_WEEKS
    assert labeled == list(range(0, len(weeks), step))
    assert labeled
    assert all(later - earlier >= 2 for earlier, later in zip(labeled, labeled[1:], strict=False))
    multi_year = weeks[0]["cells"][0]["date"].year != grid_end.year
    for column in labeled:
        monday = weeks[column]["cells"][0]["date"]
        assert weeks[column]["label"] == _tick_bucket_label(monday, "day", multi_year)


def test_the_pulse_axis_uses_integer_ticks(signed_in):
    response = signed_in.get(bp_url(), {"range": "7d"})
    ticks = response.context["blood_pressure"]["pulse_chart"]["ticks"]

    assert ticks
    assert all(re.fullmatch(r"\d+ /min", tick["label"]) for tick in ticks)


def test_the_custom_button_carries_aria_expanded(signed_in):
    body = content_of(signed_in.get(reverse("reports")))

    assert (
        '<button type="button" popovertarget="custom-range-popover" aria-expanded="false" '
        'class="segmented-item">' in body
    )


def test_only_the_current_week_bar_is_shaded(signed_in):
    today = timezone.localdate()

    week = signed_in.get(reverse("report_consistency"), {"range": "7d"})
    bars = week.context["weekly"]["chart"]["bars"]
    assert bars
    assert [bar["partial"] for bar in bars[:-1]] == [False] * (len(bars) - 1)
    assert bars[-1]["partial"] is True
    assert bars[-1]["in_progress"] is True
    weekly_section = content_of(week).split("Readings per week<", 1)[1].split("</section>", 1)[0]
    assert weekly_section.count("bar-partial") == 1
    assert "Shaded bar: the current week, still in progress." in weekly_section

    past = signed_in.get(
        reverse("report_consistency"),
        {
            "range": "custom",
            "from": (today - timedelta(days=40)).isoformat(),
            "to": (today - timedelta(days=20)).isoformat(),
        },
    )
    bars = past.context["weekly"]["chart"]["bars"]
    assert bars
    assert all(bar["partial"] is False for bar in bars)
    assert all(bar["in_progress"] is False for bar in bars)
    past_section = content_of(past).split("Readings per week<", 1)[1].split("</section>", 1)[0]
    assert "bar-partial" not in past_section

    month = signed_in.get(reverse("report_consistency"), {"range": "30d"})
    bars = month.context["weekly"]["chart"]["bars"]
    assert [bar["partial"] for bar in bars[:-1]] == [False] * (len(bars) - 1)
    assert bars[-1]["partial"] is True


def test_a_week_that_ends_today_is_complete_rather_than_in_progress(signed_in, monkeypatch):
    sunday = date(2026, 3, 22)
    monkeypatch.setattr(timezone, "localdate", lambda: sunday)

    response = signed_in.get(reverse("report_consistency"), {"range": "7d"})
    bars = response.context["weekly"]["chart"]["bars"]

    assert bars[-1]["in_progress"] is False
    assert bars[-1]["partial"] is False
    assert "still in progress" not in content_of(response)


def test_an_in_progress_week_without_readings_claims_no_shaded_bar(client, db):
    user = get_user_model().objects.create_user(username="quiet-week")
    for offset in (32, 28, 25, 20, 16, 12, 9, 5):
        Measurement.objects.create(
            owner=user,
            metric="body_weight",
            at=moment(timezone.localdate() - timedelta(days=offset)),
            value=Decimal("80.5"),
            unit="kg",
            note="",
        )
    client.force_login(user)

    response = client.get(reverse("report_consistency"), {"range": "30d"})
    weekly = response.context["weekly"]
    bars = weekly["chart"]["bars"]

    assert bars[-1]["in_progress"] is True
    assert bars[-1]["height"] == 0
    assert weekly["in_progress"] is False
    assert "still in progress" not in content_of(response)


def test_the_heatmap_card_is_full_width_with_thinned_week_headings_above_the_grid(signed_in):
    response = signed_in.get(reverse("report_consistency"), {"range": "all"})
    body = content_of(response)
    weeks = response.context["consistency"]["weeks"]

    assert body.count('<section class="card report-card">') == 3
    heatmap_card = body.split('<section class="card report-card">', 1)[1].split("</section>", 1)[0]
    assert 'class="heatmap-scroll"' in heatmap_card
    assert 'class="report-grid"' not in heatmap_card
    assert body.index('class="heatmap-scroll"') < body.index('<div class="report-grid">')

    headings = re.search(r'<div class="heatmap-weeks"[^>]*>(.*?)</div>', body, re.S).group(1)
    assert headings.count("<span>") == HEATMAP_WEEKS
    labeled = [column for column, week in enumerate(weeks) if week["label"]]
    step = max(1, math.ceil(len(weeks) / 8))
    assert labeled == list(range(0, len(weeks), step))
    assert len(labeled) <= 8
    multi_year = weeks[0]["cells"][0]["date"].year != weeks[-1]["cells"][-1]["date"].year
    for column in labeled:
        monday = weeks[column]["cells"][0]["date"]
        expected = _tick_bucket_label(monday, "day", multi_year)
        assert weeks[column]["label"] == expected
        assert f"<span>{expected}</span>" in headings


def test_the_weekly_and_weekday_cards_sit_side_by_side_in_one_grid(signed_in):
    body = content_of(signed_in.get(reverse("report_consistency"), {"range": "30d"}))
    grid = body.split('<div class="report-grid">', 1)[1]

    assert "Readings per week" in grid
    assert "Readings per weekday" in grid
    assert grid.count('<section class="card report-card">') == 2
    assert 'class="chart chart-bars"' in grid


def test_the_readings_per_weekday_card_charts_mon_to_sun_counts(signed_in, owner):
    response = signed_in.get(reverse("report_consistency"), {"range": "30d"})
    weekday = response.context["weekday"]
    resolved = response.context["range"]
    body = content_of(response)

    assert weekday["has_points"] is True
    assert len(weekday["chart"]["bars"]) == 7
    assert [label["label"] for label in weekday["chart"]["xlabels"]] == list(WEEKDAYS)
    assert weekday["chart"]["aria_label"].startswith("Readings per weekday from ")
    titles = [bar["title"] for bar in weekday["chart"]["bars"]]
    counts = [int(re.fullmatch(r"\w+: (\d+) readings?", title).group(1)) for title in titles]
    assert [title.split(":")[0] for title in titles] == list(WEEKDAYS)

    start, end = resolved["start"], resolved["end"]
    series = _history(owner, _fetch_window(resolved))
    moments = {
        point["at"]: point
        for metric, points in series.items()
        if metric != PANEL
        for point in points
    }
    expected = [0] * len(WEEKDAYS)
    for point in moments.values():
        if start <= point["date"] <= end:
            expected[point["date"].weekday()] += 1
    assert counts == expected
    assert sum(counts) == response.context["readings_total"] == weekday["total"]
    assert weekday["rows_total"] == 7
    assert [row["date"] for row in weekday["rows"]] == list(WEEKDAYS)
    assert weekday["rows_url"] == "/readings/"

    section = body.split("Readings per weekday", 1)[1].split("</section>", 1)[0]
    assert 'aria-label="Readings per weekday from ' in section
    assert re.search(rf"<title>Mon: {counts[0]} readings?</title>", section)
    assert "Readings per weekday for " in section


def test_the_heatmap_table_fallback_holds_the_same_counts(signed_in):
    body = content_of(signed_in.get(reverse("report_consistency")))
    grid = heatmap_grid(body)
    titles = re.findall(r'title="[^"]*: (\d+) reading', grid)
    cells_with_readings = len(re.findall(r"heat-cell level-[123]", grid))

    table = body.split("Readings per day from", 1)[1].split("</table>", 1)[0]
    rows = re.findall(
        r"<tr><td>[^<]+</td><td>[A-Z][a-z]{2}</td><td class=\"num\">(\d+)</td>", table
    )

    assert titles
    assert sum(int(value) for value in titles) == sum(int(value) for value in rows)
    assert len(rows) == cells_with_readings


@pytest.mark.django_db
def test_one_cuff_press_counts_as_one_reading_on_every_report_page(client, db):
    user = get_user_model().objects.create_user(username="one-press")
    today = timezone.localdate()
    at = moment(today)
    panel = Measurement.objects.create(owner=user, metric=PANEL, at=at, unit="", note="")
    for metric, value in (("systolic_bp", 128), ("diastolic_bp", 81), ("pulse", 62)):
        Measurement.objects.create(
            owner=user,
            metric=metric,
            at=at,
            value=Decimal(str(value)),
            unit=METRICS[metric].unit,
            note="",
            parent=panel,
        )
    client.force_login(user)

    overview = client.get(reverse("reports")).context
    weight = client.get(reverse("report_weight")).context
    consistency = client.get(reverse("report_consistency")).context
    panel_page = client.get(bp_url()).context

    assert overview["readings_total"] == 1
    assert weight["readings_total"] == 1
    assert consistency["readings_total"] == 1
    assert panel_page["readings_total"] == 1
    assert panel_page["blood_pressure"]["rows_total"] == 1
    assert consistency["consistency"]["readings"] == 1
    assert consistency["weekly"]["total"] == consistency["weekday"]["total"] == 1

    cell = next(
        cell
        for week in consistency["consistency"]["weeks"]
        for cell in week["cells"]
        if cell["date"] == today
    )
    assert cell["count"] == 1
    assert cell["level"] == 1
    assert cell["title"].endswith(": 1 reading")


def test_series_colours_come_only_from_css_classes(signed_in):
    body = content_of(signed_in.get(bp_url()))

    assert "series-1" in body
    assert "series-2" in body
    assert "series-1 avg" in body
    assert not re.search(r'(?:fill|stroke)="(#|rgb|hsl)', body)
    assert not re.search(r"#[0-9a-fA-F]{3,6}\b", body)


def test_the_rendered_pages_carry_no_raw_floats(signed_in):
    today = timezone.localdate()
    for page in [reverse("reports"), *chart_pages()]:
        for params in range_params(today):
            body = content_of(signed_in.get(page, params))

            assert not RAW_FLOAT.search(body), (page, params)


def test_the_overview_deltas_pair_an_arrow_with_hidden_words(signed_in):
    body = content_of(signed_in.get(reverse("reports")))
    blocks = delta_blocks(body)

    assert len(blocks) == 4
    assert body.count('class="delta ') == len(blocks)
    for kind, arrow, words in blocks:
        assert kind in {"worse", "better", "neutral"}
        assert arrow.strip()
        assert words.startswith(("up ", "down ", "unchanged", "no reading"))
    assert any(re.sub(r"<[^>]+>", "", arrow).endswith(" pp") for _, arrow, _ in blocks)


def test_the_blood_pressure_card_draws_two_panels_with_coloured_dots_and_a_category(signed_in):
    response = signed_in.get(bp_url(), {"range": "90d"})
    body = content_of(response)
    card = response.context["blood_pressure"]
    chart = card["chart"]

    assert [line["label"] for line in chart["lines"]] == [
        "Systolic",
        "Diastolic",
        "Systolic 7-day average",
        "Diastolic 7-day average",
    ]
    assert [line["class"] for line in chart["lines"]] == [
        "series-1",
        "series-2",
        "series-1 avg",
        "series-2 avg",
    ]
    assert "bands" not in chart
    assert {dot["class"] for dot in chart["lines"][0]["dots"]} == {"cat-elevated", "cat-stage1"}
    assert all(dot["class"].startswith("cat-") for dot in chart["lines"][0]["dots"])
    assert all(dot["class"].startswith("cat-") for dot in chart["lines"][1]["dots"])
    assert [(item["class"], item["label"]) for item in card["category_legend"]] == [
        ("cat-low", "Low: systolic <90 or diastolic <60"),
        ("cat-ok", "Normal <120 mmHg"),
        ("cat-elevated", "Elevated 120–129 mmHg"),
        ("cat-stage1", "Stage 1 130–139 mmHg"),
        ("cat-danger", "Stage 2 ≥140 mmHg"),
    ]
    assert [item["unit"] for item in card["legend"]] == ["mmHg"] * 4
    assert card["pulse_chart"]["lines"][0]["label"] == "Pulse"
    assert [item["unit"] for item in card["pulse_legend"]] == ["/min"]
    assert card["pulse_chart"]["xlabels"] == chart["xlabels"]
    assert response.context["period_label"] in chart["aria_label"]
    assert "All three series share one axis" not in body
    assert "A 7-day average of 130/80 mmHg or higher is stage 1 hypertension." in body
    assert "pairs a home 135/85 with an office 140/90" in body
    assert "coloured by the AHA/ACC 2017 category" in body
    assert '<span class="legend-swatch legend-dot cat-danger"></span>Stage 2 ≥140 mmHg' in body
    assert '<div class="card-head-notes">' in body
    assert "AHA category:" in body
    assert card["category"]["text"] in body
    assert '<th scope="col">Note</th>' in body


@pytest.mark.django_db
def test_the_blood_pressure_card_renders_when_only_diastolic_exists(client, db):
    user = get_user_model().objects.create_user(username="dia-only")
    today = timezone.localdate()
    Measurement.objects.bulk_create(
        [
            measurement(user, metric, moment(today - timedelta(days=offset)), value)
            for offset in range(8)
            for metric, value in (("diastolic_bp", 78), ("pulse", 64))
        ]
    )
    client.force_login(user)

    response = client.get(bp_url())
    body = content_of(response)
    card = response.context["blood_pressure"]

    assert response.status_code == 200
    assert card["has_points"] is True
    assert [line["label"] for line in card["chart"]["lines"]] == [
        "Diastolic",
        "Diastolic 7-day average",
    ]
    assert card["pulse_chart"]["lines"][0]["label"] == "Pulse"
    assert "Diastolic" in body


def test_the_blood_pressure_dots_carry_the_aha_tone_and_the_axis_is_not_stretched(client, db):
    user = get_user_model().objects.create_user(username="dot-cats")
    today = timezone.localdate()
    rows = []
    for offset, systolic, diastolic in ((20, 118, 82), (10, 141, 92), (5, 125, 85)):
        at = moment(today - timedelta(days=offset))
        panel = Measurement.objects.create(owner=user, metric=PANEL, at=at, unit="", note="")
        for metric, value in (("systolic_bp", systolic), ("diastolic_bp", diastolic)):
            row = measurement(user, metric, at, value)
            row.parent = panel
            rows.append(row)
    Measurement.objects.bulk_create(rows)
    client.force_login(user)

    response = client.get(bp_url(), {"range": "all"})
    chart = response.context["blood_pressure"]["chart"]
    body = content_of(response)

    assert "bands" not in chart
    assert [dot["class"] for dot in chart["lines"][0]["dots"]] == [
        "cat-stage1",
        "cat-danger",
        "cat-stage1",
    ]
    assert [dot["class"] for dot in chart["lines"][1]["dots"]] == [
        "cat-stage1",
        "cat-danger",
        "cat-stage1",
    ]
    titles = [dot["title"] for dot in chart["lines"][0]["dots"]]
    assert "118/82 mmHg — Stage 1" in titles[0]
    assert "141/92 mmHg — Stage 2" in titles[1]
    assert chart["y_min"] == 80.0
    assert chart["y_max"] == 160.0
    assert [tick["label"] for tick in chart["ticks"]] == ["80 mmHg", "120 mmHg", "160 mmHg"]
    assert '<circle class="chart-dot series-1 cat-danger"' in body
    assert '<rect class="chart-dot series-2 cat-danger"' in body
    assert '<circle class="chart-dot series-1 cat-stage1"' in body
    assert "chart-band" not in body
    swatches = [
        (cls, html.unescape(label))
        for cls, label in re.findall(
            r'<span class="legend-swatch legend-dot ([^"]+)"></span>([^<]+)</li>', body
        )
    ]
    assert swatches == [
        ("cat-low", "Low: systolic <90 or diastolic <60"),
        ("cat-ok", "Normal <120 mmHg"),
        ("cat-elevated", "Elevated 120–129 mmHg"),
        ("cat-stage1", "Stage 1 130–139 mmHg"),
        ("cat-danger", "Stage 2 ≥140 mmHg"),
    ]


def test_a_single_stage_two_point_gets_a_danger_dot_and_a_data_only_axis(client, db):
    user = get_user_model().objects.create_user(username="one-high")
    today = timezone.localdate()
    at = moment(today)
    panel = Measurement.objects.create(owner=user, metric=PANEL, at=at, unit="", note="")
    rows = []
    for metric, value in (("systolic_bp", 141), ("diastolic_bp", 92)):
        row = measurement(user, metric, at, value)
        row.parent = panel
        rows.append(row)
    Measurement.objects.bulk_create(rows)
    client.force_login(user)

    chart = client.get(bp_url(), {"range": "all"}).context["blood_pressure"]["chart"]

    assert [dot["class"] for dot in chart["lines"][0]["dots"]] == ["cat-danger"]
    assert [dot["class"] for dot in chart["lines"][1]["dots"]] == ["cat-danger"]
    assert chart["y_max"] == 160.0
    assert chart["y_max"] < 180.0


def test_high_readings_get_outlier_marks_and_a_note_on_the_blood_pressure_chart(client, db):
    user = get_user_model().objects.create_user(username="outliers")
    today = timezone.localdate()
    at = moment(today)
    panel = Measurement.objects.create(owner=user, metric=PANEL, at=at, unit="", note="afib")
    rows = []
    for metric, value in (("systolic_bp", 141), ("diastolic_bp", 92), ("pulse", 70)):
        row = measurement(user, metric, at, value, "afib")
        row.parent = panel
        rows.append(row)
    at2 = moment(today - timedelta(days=1))
    panel2 = Measurement.objects.create(owner=user, metric=PANEL, at=at2, unit="", note="")
    for metric, value in (("systolic_bp", 139), ("diastolic_bp", 89), ("pulse", 68)):
        row = measurement(user, metric, at2, value)
        row.parent = panel2
        rows.append(row)
    Measurement.objects.bulk_create(rows)
    client.force_login(user)

    response = client.get(bp_url(), {"range": "all"})
    body = content_of(response)
    chart = response.context["blood_pressure"]["chart"]

    marks = {mark["title"]: mark["class"] for line in chart["lines"] for mark in line["marks"]}
    assert marks == {
        f"Systolic 141 mmHg on {today:%d %b %Y} 08:00": "series-1",
        f"Diastolic 92 mmHg on {today:%d %b %Y} 08:00": "series-2",
    }
    assert 'class="chart-dot series-1 outlier"' in body
    assert 'class="chart-dot series-2 outlier"' in body
    assert "afib" in body


def test_the_latest_reading_pair_is_classified_into_an_aha_category():
    assert _bp_category(118, 79) == {"text": "Normal", "class": "band-ok"}
    assert _bp_category(125, 79) == {"text": "Elevated", "class": "band-warn"}
    assert _bp_category(129, 85) == {"text": "Stage 1", "class": "band-warn"}
    assert _bp_category(139, 79) == {"text": "Stage 1", "class": "band-warn"}
    assert _bp_category(140, 79) == {"text": "Stage 2", "class": "band-danger"}
    assert _bp_category(120, 90) == {"text": "Stage 2", "class": "band-danger"}
    assert _bp_category(181, 110) == {"text": "Hypertensive crisis", "class": "band-danger"}
    assert _bp_category(130, 121) == {"text": "Hypertensive crisis", "class": "band-danger"}


def test_a_reading_below_the_low_threshold_is_called_low_and_anything_high_still_wins():
    assert _bp_category(85, 55) == {"text": "Low", "class": "band-low"}
    assert _bp_category(105, 55) == {"text": "Low", "class": "band-low"}
    assert _bp_category(85, 95) == {"text": "Stage 2", "class": "band-danger"}
    assert _bp_category(90, 60) == {"text": "Normal", "class": "band-ok"}


def test_a_reading_is_classified_by_the_whole_number_it_is_printed_as():
    assert _bp_category(129.5, 70) == {"text": "Stage 1", "class": "band-warn"}
    assert _bp_category(119.4, 79) == {"text": "Normal", "class": "band-ok"}


@pytest.mark.django_db
def test_the_blood_pressure_card_reports_the_window_average_and_the_two_day_moments(client, db):
    user = get_user_model().objects.create_user(username="moments")
    today = timezone.localdate()
    readings = (
        (today - timedelta(days=2), time(8, 0), 130, 85),
        (today - timedelta(days=1), time(8, 0), 128, 84),
        (today, time(8, 0), 132, 86),
        (today, time(20, 0), 122, 78),
    )
    rows = []
    for day, clock, systolic, diastolic in readings:
        at = datetime.combine(day, clock, tzinfo=zone())
        panel = Measurement.objects.create(owner=user, metric=PANEL, at=at, unit="", note="")
        for metric, value in (("systolic_bp", systolic), ("diastolic_bp", diastolic)):
            row = measurement(user, metric, at, value)
            row.parent = panel
            rows.append(row)
    Measurement.objects.bulk_create(rows)
    client.force_login(user)

    response = client.get(bp_url(), {"range": "30d"})
    body = content_of(response)
    card = response.context["blood_pressure"]

    assert card["latest"] == "122/78 mmHg"
    assert card["average"]["text"] == "128/83 mmHg"
    assert card["average"]["category"]["text"] == "Stage 1"
    assert card["moments"] == (
        "Morning 04:00–10:59: 130/85 mmHg · Stage 1 · 3 readings"
        " · Evening 16:00–23:59: 122/78 mmHg · Elevated · 1 reading"
    )
    assert "Average 128/83 mmHg of 4 readings · AHA category:" in body
    assert "Morning 04:00–10:59" in body
    assert '<th scope="col" class="num">7-day average</th>' in body
    assert card["rows"][-1]["average"] == "128/83"
    assert len(card["chart"]["references"]) == 2


@pytest.mark.django_db
def test_the_average_column_stays_empty_until_the_window_holds_three_readings(client, db):
    user = get_user_model().objects.create_user(username="two-readings")
    today = timezone.localdate()
    rows = []
    for offset in (1, 0):
        at = moment(today - timedelta(days=offset))
        panel = Measurement.objects.create(owner=user, metric=PANEL, at=at, unit="", note="")
        for metric, value in (("systolic_bp", 130), ("diastolic_bp", 85)):
            row = measurement(user, metric, at, value)
            row.parent = panel
            rows.append(row)
    Measurement.objects.bulk_create(rows)
    client.force_login(user)

    card = client.get(bp_url(), {"range": "30d"}).context["blood_pressure"]

    assert [row["average"] for row in card["rows"]] == ["—", "—"]
    assert card["average"]["text"] == "130/85 mmHg"
    assert [line["label"] for line in card["chart"]["lines"]] == ["Systolic", "Diastolic"]


def _pairs(owner, readings):
    rows = []
    for day, clock, systolic, diastolic in readings:
        at = datetime.combine(day, clock, tzinfo=zone())
        rows.append(Measurement(owner=owner, metric=PANEL, at=at, unit="", note=""))
        rows.append(measurement(owner, "systolic_bp", at, systolic))
        rows.append(measurement(owner, "diastolic_bp", at, diastolic))
    Measurement.objects.bulk_create(rows)


@pytest.mark.django_db
def test_the_overview_reports_the_window_average_of_the_complete_pairs(client, db):
    user = get_user_model().objects.create_user(username="overview-average")
    today = timezone.localdate()
    _pairs(
        user,
        [
            (today - timedelta(days=2), time(8, 0), 130, 85),
            (today - timedelta(days=1), time(8, 0), 128, 84),
            (today, time(8, 0), 132, 86),
        ],
    )
    client.force_login(user)

    response = client.get(reverse("reports"), {"range": "30d"})
    summary = response.context["blood_pressure"]

    assert response.status_code == 200
    assert summary["latest"] == "132/86 mmHg"
    assert summary["average"] == {
        "text": "130/85 mmHg",
        "category": {"text": "Stage 1", "class": "band-warn"},
        "count": 3,
    }
    assert "Average 130/85 mmHg of 3 readings ·" in content_of(response)


@pytest.mark.django_db
def test_a_crisis_reading_gets_the_thicker_ring_on_the_page(client, db):
    user = get_user_model().objects.create_user(username="crisis-ring")
    _pairs(user, [(timezone.localdate(), time(8, 0), 185, 125)])
    client.force_login(user)

    response = client.get(bp_url(), {"range": "all"})
    body = content_of(response)
    marks = [
        mark
        for line in response.context["blood_pressure"]["chart"]["lines"]
        for mark in line["marks"]
    ]

    assert [(mark["class"], mark["crisis"]) for mark in marks] == [
        ("series-1 outlier-crisis", True),
        ("series-2 outlier-crisis", True),
    ]
    assert 'class="chart-dot series-1 outlier-crisis outlier"' in body
    assert 'class="chart-dot series-2 outlier-crisis outlier"' in body


@pytest.mark.django_db
def test_an_unpaired_reading_stays_out_of_the_pair_average(client, db):
    user = get_user_model().objects.create_user(username="orphan-average")
    today = timezone.localdate()
    _pairs(
        user,
        [
            (today - timedelta(days=2), time(8, 0), 130, 85),
            (today - timedelta(days=1), time(8, 0), 128, 84),
            (today, time(8, 0), 132, 86),
        ],
    )
    orphan = datetime.combine(today - timedelta(days=5), time(8, 0), tzinfo=zone())
    Measurement.objects.create(
        owner=user, metric="diastolic_bp", at=orphan, value=Decimal("150"), unit="mmHg"
    )
    client.force_login(user)

    card = client.get(bp_url(), {"range": "30d"}).context["blood_pressure"]

    assert card["average"]["text"] == "130/85 mmHg"
    assert card["average"]["count"] == 3
    assert card["rows"][0]["diastolic"] == "150"
    assert card["rows"][0]["average"] == "—"
    assert card["rows"][-1]["average"] == "130/85"


def test_the_fallback_tone_is_the_whole_number_the_reading_prints_as():
    assert _reference_tone(129.5) == "cat-stage1"
    assert _reference_tone(129.4) == "cat-elevated"
    assert _reference_tone(89.5) == "cat-ok"
    assert _reference_tone(89.4) == "cat-low"
    assert _diastolic_tone(89.5) == "cat-danger"
    assert _diastolic_tone(59.5) == "cat-ok"
    assert _diastolic_tone(59.4) == "cat-low"


@pytest.mark.django_db
def test_a_reading_half_a_millimetre_over_a_threshold_rings_the_dot_it_prints_as(client, db):
    user = get_user_model().objects.create_user(username="half-mm")
    today = timezone.localdate()
    _pairs(user, [(today, time(8, 0), 139.5, 89.5)])
    client.force_login(user)

    chart = client.get(bp_url(), {"range": "all"}).context["blood_pressure"]["chart"]
    stamp = f"{today:%d %b %Y} 08:00"

    assert [dot["class"] for dot in chart["lines"][0]["dots"]] == ["cat-danger"]
    assert [dot["class"] for dot in chart["lines"][1]["dots"]] == ["cat-danger"]
    assert [mark["title"] for mark in chart["lines"][0]["marks"]] == [
        f"Systolic 140 mmHg on {stamp}"
    ]
    assert [mark["title"] for mark in chart["lines"][1]["marks"]] == [
        f"Diastolic 90 mmHg on {stamp}"
    ]


def test_the_weight_card_draws_daily_points_a_seven_day_average_and_a_latest_dot(signed_in):
    response = signed_in.get(reverse("report_weight"), {"range": "90d"})
    body = content_of(response)
    weight = response.context["weight"]

    assert [line["label"] for line in weight["chart"]["lines"]] == ["Daily weight", "7-day average"]
    assert [line["class"] for line in weight["chart"]["lines"]] == ["series-1", "series-2 avg"]
    assert [(item["label"], item["class"]) for item in weight["legend"]] == [
        ("Daily weight", "series-1"),
        ("7-day average", "series-2 avg"),
    ]
    assert len(weight["chart"]["lines"][0]["dots"]) == weight["readings"]
    latest = [dot for dot in weight["chart"]["lines"][0]["dots"] if dot["class"] == "dot-latest"]
    assert len(latest) == 1
    assert latest[0]["title"].startswith("Latest ")
    assert "kg" in latest[0]["title"]
    assert weight["chart"]["y_min"] > 0
    assert "Line: 7-day rolling average. The line breaks across gaps longer than 7 days." in body
    assert "chart-legend" in body
    weight_section = body.split("Weight</h2>", 1)[1].split("</section>", 1)[0]
    assert "bar-partial" not in weight_section
    assert weight["rows"][0]["value"].endswith(" kg")
    assert "average" in weight["rows"][0]


def test_the_seven_day_average_starts_at_the_first_reading(client, db):
    user = get_user_model().objects.create_user(username="six-days")
    today = timezone.localdate()
    weigh_ins(user, today, list(range(6)))
    client.force_login(user)

    weight = client.get(reverse("report_weight"), {"range": "all"}).context["weight"]
    assert [line["label"] for line in weight["chart"]["lines"]] == ["Daily weight", "7-day average"]
    average_line = weight["chart"]["lines"][1]
    assert len(average_line["segments"]) == 1
    assert len(average_line["segments"][0].split()) == 6
    assert all(row["average"] == "72.0 kg" for row in weight["rows"])

    weigh_ins(user, today, [6])
    weight = client.get(reverse("report_weight"), {"range": "all"}).context["weight"]
    assert [line["label"] for line in weight["chart"]["lines"]] == ["Daily weight", "7-day average"]
    average_line = weight["chart"]["lines"][1]
    assert len(average_line["segments"][0].split()) == 7
    assert weight["rows"][-1]["average"] == "72.0 kg"


def test_the_weight_page_shows_the_average_caption_whenever_the_average_line_is_drawn(signed_in):
    response = signed_in.get(reverse("report_weight"), {"range": "7d"})
    weight = response.context["weight"]
    assert weight["has_average"] is True
    assert [line["label"] for line in weight["chart"]["lines"]] == ["Daily weight", "7-day average"]
    assert [(item["label"], item["class"]) for item in weight["legend"]] == [
        ("Daily weight", "series-1"),
        ("7-day average", "series-2 avg"),
    ]
    assert (
        "Line: 7-day rolling average. The line breaks across gaps longer than 7 days."
        in content_of(response)
    )

    drill = signed_in.get(
        reverse("report_metric", kwargs={"metric": "body_weight"}), {"range": "7d"}
    )
    assert [(item["label"], item["class"]) for item in drill.context["legend"]] == [
        ("Daily weight", "series-1"),
        ("7-day average", "series-2 avg"),
    ]
    assert "Line: 7-day rolling average." not in content_of(drill)

    response = signed_in.get(reverse("report_weight"), {"range": "30d"})
    weight = response.context["weight"]
    assert weight["has_average"] is True
    assert [line["label"] for line in weight["chart"]["lines"]] == ["Daily weight", "7-day average"]
    assert (
        "Line: 7-day rolling average. The line breaks across gaps longer than 7 days."
        in content_of(response)
    )


def test_the_weight_drill_down_legend_comes_from_the_catalogue(signed_in):
    signed_in.cookies[settings.LANGUAGE_COOKIE_NAME] = "sv"
    response = signed_in.get(
        reverse("report_metric", kwargs={"metric": "body_weight"}), {"range": "7d"}
    )
    body = content_of(response)

    with translation.override("sv"):
        average = gettext("7-day average")
        daily = gettext("Daily weight")

    assert average == "7-dagarsmedel"
    assert [(item["label"], item["class"]) for item in response.context["legend"]] == [
        (daily, "series-1"),
        (average, "series-2 avg"),
    ]
    assert f'<span class="legend-swatch series-2 avg"></span>{average}' in body
    assert "7-day average" not in body


def test_the_rolling_average_covers_every_reading_day_from_the_first_one():
    points = [
        {"date": date(2026, 3, 1), "value": 70.0},
        {"date": date(2026, 3, 3), "value": 74.0},
        {"date": date(2026, 3, 10), "value": 80.0},
    ]

    assert _rolling_average(points) == {
        date(2026, 3, 1): 70.0,
        date(2026, 3, 3): 72.0,
        date(2026, 3, 10): 80.0,
    }
    assert _rolling_average([{"date": date(2026, 3, 1), "value": 70.0}]) == {date(2026, 3, 1): 70.0}


def test_the_seven_day_window_arithmetic_crosses_a_month_boundary():
    today = date(2026, 3, 2)
    points = [
        {"date": today - timedelta(days=offset), "value": float(70 + offset)} for offset in range(7)
    ]
    averages = _rolling_average(points)

    assert set(averages) == {today - timedelta(days=offset) for offset in range(7)}
    assert averages[today] == pytest.approx(sum(range(70, 77)) / 7)
    assert averages[today - timedelta(days=6)] == pytest.approx(76.0)

    sparse = [{"date": date(2026, 2, 20), "value": 80.0}, {"date": date(2026, 3, 2), "value": 72.0}]
    assert _rolling_average(sparse) == {date(2026, 2, 20): 80.0, date(2026, 3, 2): 72.0}


def test_a_custom_range_ending_in_the_past_shows_the_year_ending_there(signed_in):
    today = timezone.localdate()
    end = today - timedelta(days=200)
    response = signed_in.get(
        reverse("report_consistency"),
        {
            "range": "custom",
            "from": (end - timedelta(days=40)).isoformat(),
            "to": end.isoformat(),
        },
    )
    body = content_of(response)
    consistency = response.context["consistency"]
    grid_end = end + timedelta(days=6 - end.weekday())
    grid_start = grid_end - timedelta(days=HEATMAP_WEEKS * 7 - 1)
    cells = [
        cell for week in consistency["weeks"] for cell in week["cells"] if cell["level"] is not None
    ]

    assert consistency["weeks"][0]["cells"][0]["date"] == grid_start
    assert consistency["weeks"][-1]["cells"][-1]["date"] == grid_end
    assert cells[-1]["date"] == grid_end
    assert consistency["window_label"] == period_label(grid_start, grid_end)
    assert consistency["highlighted"] is True
    assert "capped to the most recent" not in body


@pytest.mark.django_db
def test_a_custom_range_ending_mid_week_shows_the_days_after_it(client, db):
    user = get_user_model().objects.create_user(username="mid-week-strip")
    end = date(2025, 6, 11)
    later = [end + timedelta(days=offset) for offset in (1, 2, 4)]
    Measurement.objects.bulk_create(
        [measurement(user, "body_weight", moment(day), 72.0) for day in [end, *later]]
    )
    client.force_login(user)

    response = client.get(
        reverse("report_consistency"),
        {
            "range": "custom",
            "from": (end - timedelta(days=30)).isoformat(),
            "to": end.isoformat(),
        },
    )
    consistency = response.context["consistency"]
    cells = {cell["date"]: cell for week in consistency["weeks"] for cell in week["cells"]}
    grid_end = end + timedelta(days=6 - end.weekday())

    assert end.weekday() == 2
    assert grid_end == date(2025, 6, 15)
    assert consistency["weeks"][-1]["cells"][-1]["date"] == grid_end
    for day in later:
        assert cells[day]["level"] == 1, day
        assert cells[day]["count"] == 1, day
        assert cells[day]["title"].endswith(": 1 reading"), day
        assert cells[day]["dimmed"] is True, day
    assert cells[end]["dimmed"] is False
    assert consistency["days"] == 4
    assert consistency["readings"] == 4
    assert [row["readings"] for row in consistency["heat_rows"]] == [1, 1, 1, 1]


def test_the_metric_drill_down_renders_a_dot_per_point_and_a_tab_stop(signed_in):
    response = signed_in.get(
        reverse("report_metric", kwargs={"metric": "visceral_fat"}), {"range": "30d"}
    )
    chart = response.context["chart"]
    body = content_of(response)

    assert len(chart["lines"][0]["dots"]) == response.context["readings_total"]
    assert all(dot["title"] for dot in chart["lines"][0]["dots"])
    assert re.search(r'<svg class="chart chart-lines"[^>]*tabindex="0"', body)
    assert "tabindex" not in re.search(r'<circle class="chart-dot[^>]*>', body).group(0)


@pytest.mark.django_db
def test_the_day_start_bound_never_raises_for_date_min(owner):
    bound = _day_start(date.min)

    assert bound.tzinfo is not None
    assert bound.year == 1
    assert Measurement.objects.filter(at__gte=bound).count() == Measurement.objects.count()


def test_the_reading_age_uses_the_real_today_not_the_range_end(signed_in):
    today = timezone.localdate()
    response = signed_in.get(
        reverse("report_weight"),
        {
            "range": "custom",
            "from": (today - timedelta(days=40)).isoformat(),
            "to": (today - timedelta(days=20)).isoformat(),
        },
    )

    assert response.context["last_reading_days"] == 21
    assert "last reading 21 days ago" in content_of(response)


def test_a_single_weigh_in_still_renders_a_dot_and_a_row(client, db):
    user = get_user_model().objects.create_user(username="once")
    weigh_ins(user, timezone.localdate(), [0])
    client.force_login(user)

    response = client.get(reverse("report_weight"), {"range": "all"})
    weight = response.context["weight"]
    body = content_of(response)

    assert weight["has_points"] is True
    assert weight["chart"]["y_max"] > weight["chart"]["y_min"]
    line = weight["chart"]["lines"][0]
    assert len(line["segments"]) == 1
    assert len(line["dots"]) == 1
    assert len(weight["chart"]["lines"][1]["dots"]) == 1
    assert 'class="chart-dot series-2 avg"' in body
    assert len(weight["rows"]) == 1
    assert weight["rows"][0]["value"] == "72.0 kg"
    assert weight["rows"][0]["average"] == "72.0 kg"
    assert "72.0 kg" in body


def test_weigh_ins_more_than_a_week_apart_break_the_line_into_segments(client, db):
    user = get_user_model().objects.create_user(username="gappy")
    today = timezone.localdate()
    weigh_ins(user, today, [0, 8, 16, 24, 32, 40, 48])
    client.force_login(user)

    weight = client.get(reverse("report_weight"), {"range": "all"}).context["weight"]
    line = weight["chart"]["lines"][0]

    assert len(line["segments"]) == 7
    assert all(len(segment.split()) == 1 for segment in line["segments"])
    assert len(line["dots"]) == 7


def test_the_weight_table_caps_at_two_hundred_rows_with_a_note_and_a_link(client, db):
    user = get_user_model().objects.create_user(username="daily")
    today = timezone.localdate()
    weigh_ins(user, today, list(range(CARD_ROW_LIMIT + 50)))
    client.force_login(user)

    response = client.get(reverse("report_weight"), {"range": "all"})
    weight = response.context["weight"]
    body = content_of(response)

    assert len(weight["rows"]) == CARD_ROW_LIMIT
    assert weight["rows_total"] == CARD_ROW_LIMIT + 50
    assert weight["rows_url"] == "/readings/?metric=body_weight"
    assert f"Showing the {CARD_ROW_LIMIT} most recent of {CARD_ROW_LIMIT + 50} readings" in body
    assert 'href="/readings/?metric=body_weight"' in body


def test_the_metric_switch_draws_the_combined_chart_for_the_two_percentages(signed_in):
    for metric in ("body_fat_pct", "skeletal_muscle_pct"):
        response = signed_in.get(reverse("report_composition"), {"metric": metric})
        composition = response.context["composition"]

        assert composition["metric"] == metric
        assert composition["combined"] is True
        assert [line["label"] for line in composition["chart"]["lines"]] == [
            "Body fat",
            "Skeletal muscle",
            "Body fat 7-day average",
            "Skeletal muscle 7-day average",
        ]
        assert [line["class"] for line in composition["chart"]["lines"]] == [
            "series-1",
            "series-4",
            "series-1 avg",
            "series-4 avg",
        ]
        assert composition["chart"]["aria_label"].startswith("Body fat and skeletal muscle")
        assert composition["unit"] == "%"
        assert [(item["label"], item["class"]) for item in composition["legend"]] == [
            ("Body fat", "series-1"),
            ("Skeletal muscle", "series-4"),
            ("Body fat 7-day average", "series-1 avg"),
            ("Skeletal muscle 7-day average", "series-4 avg"),
        ]
        today = timezone.localdate()
        expected = [
            f"/readings/?metric=body_fat_pct&from={(today - timedelta(days=29)).isoformat()}&to={today.isoformat()}",
            f"/readings/?metric=skeletal_muscle_pct&from={(today - timedelta(days=29)).isoformat()}&to={today.isoformat()}",
        ]
        assert [link["url"] for link in composition["links"]] == expected

    body = content_of(signed_in.get(reverse("report_composition")))
    section = composition_card(body)
    assert section.count("<polyline") == 4
    assert 'class="chart-line series-1"' in section
    assert 'class="chart-line series-4"' in section
    assert 'class="chart-line series-1 avg"' in section
    assert 'class="chart-line series-4 avg"' in section
    assert "chart-legend" in section
    assert "Body fat 7-day average (%)" in section
    assert "Skeletal muscle 7-day average (%)" in section
    assert '<th scope="col" class="num">Body fat (%)</th>' in section
    assert '<th scope="col" class="num">Skeletal muscle (%)</th>' in section
    today = timezone.localdate()
    window = f"from={(today - timedelta(days=29)).isoformat()}&amp;to={today.isoformat()}"
    assert f'href="/readings/?metric=body_fat_pct&amp;{window}"' in section
    assert f'href="/readings/?metric=skeletal_muscle_pct&amp;{window}"' in section


def test_the_composition_switcher_offers_one_pill_for_the_combined_chart(signed_in):
    body = content_of(signed_in.get(reverse("report_composition")))
    switcher = group(body, "Body composition metric")
    pills = re.findall(r'<a class="segmented-item[^"]*" href="([^"]+)"[^>]*>([^<]+)</a>', switcher)

    assert [(query_of(href)["metric"][0], label) for href, label in pills] == [
        ("body_fat_pct", "Body fat &amp; muscle"),
        ("visceral_fat", "Visceral fat"),
        ("resting_metabolism", "Resting metabolism"),
        ("impedance", "Impedance"),
        ("body_water_pct", "Body water"),
        ("fat_mass", "Fat mass"),
        ("body_temperature", "Body temperature"),
    ]
    assert "skeletal_muscle_pct" not in switcher
    card = composition_card(body)
    assert card.index('role="group" aria-label="Body composition metric"') > card.index(
        "<h2>Body fat &amp; skeletal muscle</h2>"
    )

    for metric in ("body_fat_pct", "skeletal_muscle_pct"):
        response = signed_in.get(reverse("report_composition"), {"metric": metric})
        current = re.findall(
            r'class="segmented-item is-current" href="([^"]+)" aria-current="true">([^<]+)</a>',
            group(content_of(response), "Body composition metric"),
        )
        assert [(query_of(href)["metric"][0], label) for href, label in current] == [
            ("body_fat_pct", "Body fat &amp; muscle")
        ], metric
        assert response.context["composition"]["label"] == "Body fat & skeletal muscle"
        assert "<h2>Body fat &amp; skeletal muscle</h2>" in content_of(response)
        assert [(o["key"], o["current"]) for o in response.context["metric_options"]] == [
            ("body_fat_pct", True),
            ("visceral_fat", False),
            ("resting_metabolism", False),
            ("impedance", False),
            ("body_water_pct", False),
            ("fat_mass", False),
            ("body_temperature", False),
        ], metric

    for metric in (
        "visceral_fat",
        "resting_metabolism",
        "impedance",
        "body_water_pct",
        "fat_mass",
        "body_temperature",
    ):
        response = signed_in.get(reverse("report_composition"), {"metric": metric})
        current = re.findall(
            r'class="segmented-item is-current" href="\?metric=([^"]+)" aria-current="true">',
            group(content_of(response), "Body composition metric"),
        )
        assert current == [metric], metric
        label = response.context["composition"]["label"]
        assert label == str(METRIC_LABELS[metric])
        assert f"<h2>{label}</h2>" in content_of(response)


@pytest.mark.django_db
def test_the_weight_page_does_not_smuggle_a_metric_into_the_composition_nav(owner, client):
    today = timezone.localdate()
    Measurement.objects.bulk_create(
        [
            measurement(owner, "bmi", moment(today - timedelta(days=offset)), 24.5)
            for offset in (1, 2)
        ]
    )
    client.force_login(owner)
    client.get(reverse("report_composition"), {"range": "30d", "metric": "impedance"})

    weight_body = content_of(
        client.get(reverse("report_weight"), {"range": "30d", "metric": "bmi"})
    )
    nav = weight_body.split('aria-label="Report sections">', 1)[1].split("</nav>", 1)[0]
    composition_links = [
        href for href in hrefs(nav) if urlparse(href).path == reverse("report_composition")
    ]

    assert composition_links == ["/reports/composition/?range=30d"]
    assert "metric" not in query_of(composition_links[0])

    landed = client.get(composition_links[0])
    assert landed.status_code == 200
    assert landed.context["composition"]["metric"] == "impedance"
    assert "<h2>Impedance</h2>" in content_of(landed)


@pytest.mark.django_db
def test_the_new_composition_pills_chart_their_metric_with_an_automatic_domain(client, db):
    user = get_user_model().objects.create_user(username="new-pills")
    today = timezone.localdate()
    values = {
        "body_water_pct": (55.0, 61.0),
        "fat_mass": (18.0, 23.5),
        "body_temperature": (36.1, 41.2),
    }
    rows = []
    for metric, (low, high) in values.items():
        rows.append(measurement(user, metric, moment(today - timedelta(days=5)), low))
        rows.append(measurement(user, metric, moment(today), high))
    Measurement.objects.bulk_create(rows)
    client.force_login(user)

    for metric, (low, high) in values.items():
        response = client.get(reverse("report_composition"), {"range": "30d", "metric": metric})
        body = content_of(response)
        card = response.context["composition"]

        assert response.status_code == 200, metric
        assert metric not in METRIC_DOMAINS, metric
        assert card["metric"] == metric
        assert card["label"] == str(METRIC_LABELS[metric])
        assert card["unit"] == METRICS[metric].unit
        assert card["has_points"] is True
        assert card["chart"]["y_min"] <= low and card["chart"]["y_max"] >= high
        assert card["chart"]["aria_label"] == (
            f"{card['label']} from {response.context['period_label']}"
        )
        assert f"<h2>{card['label']}</h2>" in body
        assert "chart chart-lines" in body


def test_choosing_a_metric_remembers_it_in_a_cookie(signed_in):
    response = signed_in.get(reverse("report_composition"), {"range": "30d", "metric": "impedance"})
    cookie = response.cookies["omron_composition_metric"]

    assert cookie.value == "impedance"
    assert cookie["max-age"] == 365 * 24 * 60 * 60
    assert cookie["path"] == "/"
    assert cookie["samesite"] == "Lax"
    assert cookie["httponly"] is True
    assert cookie["secure"] is True
    assert cookie["expires"]


def test_a_remembered_metric_comes_back_without_a_metric_in_the_url(signed_in):
    signed_in.get(reverse("report_composition"), {"range": "30d", "metric": "impedance"})
    response = signed_in.get(reverse("report_composition"), {"range": "30d"})
    body = content_of(response)
    nav = body.split('aria-label="Report sections">', 1)[1].split("</nav>", 1)[0]

    assert response.context["composition"]["metric"] == "impedance"
    assert "<h2>Impedance</h2>" in body
    assert (
        '<a class="segmented-item is-current" href="?range=30d&amp;metric=impedance" '
        'aria-current="true">Impedance</a>' in body
    )
    assert response.cookies["omron_composition_metric"].value == "impedance"
    assert nav.count("metric=") == 1
    assert 'href="/reports/composition/?range=30d&amp;metric=impedance"' in nav


def test_an_explicit_metric_wins_over_the_cookie(signed_in):
    signed_in.get(reverse("report_composition"), {"range": "30d", "metric": "impedance"})
    response = signed_in.get(
        reverse("report_composition"), {"range": "30d", "metric": "visceral_fat"}
    )

    assert response.context["composition"]["metric"] == "visceral_fat"
    assert "<h2>Visceral fat</h2>" in content_of(response)
    assert response.cookies["omron_composition_metric"].value == "visceral_fat"


def test_an_unknown_cookie_value_falls_back_to_the_combined_chart(signed_in):
    signed_in.cookies["omron_composition_metric"] = "bogus"
    response = signed_in.get(reverse("report_composition"), {"range": "30d"})
    composition = response.context["composition"]

    assert composition["metric"] == "body_fat_pct"
    assert composition["combined"] is True
    assert "<h2>Body fat &amp; skeletal muscle</h2>" in content_of(response)
    assert response.cookies["omron_composition_metric"].value == "body_fat_pct"


def test_a_remembered_metric_does_not_change_the_weight_page(signed_in):
    signed_in.cookies["omron_composition_metric"] = "impedance"
    response = signed_in.get(reverse("report_weight"), {"range": "30d"})
    body = content_of(response)

    assert response.status_code == 200
    assert "omron_composition_metric" not in response.cookies
    assert "composition" not in response.context
    assert response.context["weight"]["has_points"] is True
    assert "<h1>Weight</h1>" in body
    assert 'role="group" aria-label="Body composition metric"' not in body


def test_the_composition_page_defaults_to_the_combined_fat_and_muscle_chart(signed_in):
    response = signed_in.get(reverse("report_composition"))
    composition = response.context["composition"]

    assert composition["metric"] == "body_fat_pct"
    assert composition["combined"] is True
    assert len(composition["chart"]["lines"]) == 4
    assert composition["chart"]["height"] == TALL_CHART_HEIGHT
    assert all(row["body_fat_pct"] != "—" for row in composition["rows"])
    assert all(row["skeletal_muscle_pct"] != "—" for row in composition["rows"])
    assert composition["rows"][0]["body_fat_pct"].endswith("%")
    assert composition["rows"][0]["skeletal_muscle_pct"].endswith("%")
    today = timezone.localdate()
    assert composition["rows_url"] == (
        f"/readings/?metric=body_fat_pct&from={(today - timedelta(days=29)).isoformat()}"
        f"&to={today.isoformat()}"
    )
    body = content_of(response)
    assert "Body fat and skeletal muscle are both percentages" in body


def test_the_metric_switch_draws_one_metric_at_a_time_for_the_other_metrics(signed_in):
    for metric in ("resting_metabolism", "visceral_fat", "impedance"):
        response = signed_in.get(reverse("report_composition"), {"metric": metric})
        composition = response.context["composition"]

        assert composition["metric"] == metric
        assert composition["combined"] is False
        assert composition["label"] in composition["chart"]["aria_label"]
        assert [line["label"] for line in composition["chart"]["lines"]] == [
            composition["label"],
            f"{composition['label']} 7-day average",
        ]
        assert [line["class"] for line in composition["chart"]["lines"]] == [
            "series-1",
            "series-2 avg",
        ]
        assert [(item["label"], item["class"]) for item in composition["legend"]] == [
            (composition["label"], "series-1"),
            (f"{composition['label']} 7-day average", "series-2 avg"),
        ]
        assert METRICS[metric].unit == composition["unit"]

    body = content_of(
        signed_in.get(reverse("report_composition"), {"metric": "resting_metabolism"})
    )
    section = composition_card(body)
    assert section.count("<polyline") == 2
    assert 'class="chart-line series-2 avg"' in section
    assert "Resting metabolism 7-day average (kcal)" in section
    assert "kcal" in section


def test_the_legend_omits_the_parens_when_the_unit_is_empty(signed_in):
    body = content_of(signed_in.get(reverse("report_composition"), {"metric": "visceral_fat"}))
    section = composition_card(body)

    assert '<span class="legend-swatch series-1"></span>Visceral fat</li>' in section
    assert (
        '<span class="legend-swatch series-2 avg"></span>Visceral fat 7-day average</li>' in section
    )
    assert "()" not in section

    weighted = content_of(signed_in.get(reverse("report_weight")))
    weight_section = weighted.split("Weight</h2>", 1)[1].split("</section>", 1)[0]
    assert '<span class="legend-swatch series-1"></span>Daily weight (kg)</li>' in weight_section
    assert (
        '<span class="legend-swatch series-2 avg"></span>7-day average (kg)</li>' in weight_section
    )

    bp = content_of(signed_in.get(bp_url()))
    assert '<span class="legend-swatch series-1"></span>Systolic (mmHg)</li>' in bp
    assert (
        '<span class="legend-swatch series-1 avg"></span>Systolic 7-day average (mmHg)</li>' in bp
    )


def _projected_segment(chart, x_max, points):
    height = chart["plot_bottom"] - chart["top"]

    def project(x, y):
        px = chart["left"] + chart["plot_width"] * (x / x_max)
        py = (
            chart["top"]
            + height
            - height * (y - chart["y_min"]) / (chart["y_max"] - chart["y_min"])
        )
        return f"{round(px, 2)},{round(py, 2)}"

    return " ".join(project(x, y) for x, y in points)


def test_the_combined_composition_chart_draws_a_seven_day_average_per_series(signed_in, owner):
    response = signed_in.get(reverse("report_composition"), {"range": "30d"})
    composition = response.context["composition"]
    resolved = response.context["range"]
    start, end = resolved["start"], resolved["end"]
    chart = composition["chart"]
    x_max = (end - start).days
    series = _history(owner, _fetch_window(resolved))

    for index, code in enumerate(("body_fat_pct", "skeletal_muscle_pct")):
        readings = [point for point in series[code] if start <= point["date"] <= end]
        averages = _rolling_average(readings)
        assert averages
        expected = [((day - start).days, value) for day, value in sorted(averages.items())]
        assert chart["lines"][2 + index]["segments"] == [_projected_segment(chart, x_max, expected)]
        assert chart["lines"][2 + index]["class"].endswith("avg")


def test_the_single_composition_card_draws_one_seven_day_average_line(signed_in, owner):
    response = signed_in.get(
        reverse("report_composition"), {"range": "30d", "metric": "visceral_fat"}
    )
    composition = response.context["composition"]
    resolved = response.context["range"]
    start, end = resolved["start"], resolved["end"]
    chart = composition["chart"]
    x_max = (end - start).days
    series = _history(owner, _fetch_window(resolved))

    assert len(chart["lines"]) == 2
    readings = [point for point in series["visceral_fat"] if start <= point["date"] <= end]
    averages = _rolling_average(readings)
    assert averages
    expected = [((day - start).days, value) for day, value in sorted(averages.items())]
    assert chart["lines"][1]["segments"] == [_projected_segment(chart, x_max, expected)]
    assert chart["lines"][1]["class"] == "series-2 avg"


def test_the_chart_dots_and_lines_carry_hover_titles_and_are_focusable(signed_in):
    body = content_of(signed_in.get(reverse("report_weight"), {"range": "30d"}))

    weight_section = body.split("Weight</h2>", 1)[1].split("</section>", 1)[0]
    assert re.search(
        r'<polyline class="chart-line series-1"[^>]*fill="none"><title>Daily weight</title></polyline>',
        weight_section,
    )
    assert re.search(
        r'<polyline class="chart-line series-2 avg"[^>]*fill="none"><title>7-day average</title></polyline>',
        weight_section,
    )
    assert re.search(r'<circle class="chart-dot series-1 dot-latest"[^>]*>', weight_section)
    weight_titles = re.findall(r"<title>([^<]+)</title>", weight_section)
    assert any(title.endswith("kg") and " — " in title for title in weight_titles)
    assert "Latest " in weight_titles[-1] or any(t.startswith("Latest ") for t in weight_titles)

    composition_section = composition_card(
        content_of(signed_in.get(reverse("report_composition"), {"range": "30d"}))
    )
    assert re.search(
        r'<polyline class="chart-line series-4 avg"[^>]*fill="none">'
        r"<title>Skeletal muscle 7-day average</title></polyline>",
        composition_section,
    )
    composition_titles = re.findall(r"<title>([^<]+)</title>", composition_section)
    assert any("Body fat" in title and "%" in title for title in composition_titles)
    assert any("Skeletal muscle" in title and "%" in title for title in composition_titles)

    bp_body = content_of(signed_in.get(bp_url(), {"range": "30d"}))
    assert re.search(r"<title>\d+ \w+ \d+ \d+:\d+ — \d+/\d+ mmHg — [A-Za-z ]+</title>", bp_body)
    assert re.search(r"<title>\d+ \w+ \d+ \d+:\d+ — \d+/\d+ mmHg — Stage 1</title>", bp_body)
    assert re.search(r'<circle class="chart-dot series-1[^"]*"[^>]*>', bp_body)
    assert re.search(r'<svg class="chart chart-lines"[^>]*tabindex="0"', bp_body)
    assert "tabindex" not in re.search(r'<circle class="chart-dot[^>]*>', bp_body).group(0)


def test_the_weekly_bars_carry_the_bucket_label_and_the_count_in_a_title(signed_in):
    body = content_of(signed_in.get(reverse("report_consistency"), {"range": "30d"}))

    titles = re.findall(r"<title>(Week of [^<]+)</title>", body)
    assert titles
    assert all(
        re.fullmatch(r"Week of \d+ \w+ \d+: \d+ readings?(, .+)?", title) for title in titles
    )


def test_the_drill_down_lists_every_reading_in_the_range(signed_in):
    response = signed_in.get(
        reverse("report_metric", kwargs={"metric": "body_weight"}), {"range": "90d"}
    )
    body = content_of(response)

    assert response.status_code == 200
    assert response.context["readings_total"] == len(response.context["rows"])
    assert response.context["readings_total"] >= 19
    assert "72.5 kg" in body
    assert '<th scope="col">Note</th>' in body
    assert '<th scope="col">Unit</th>' not in body
    assert "Highest" in body
    assert "Lowest" in body
    assert "Latest" in body
    extremes = response.context["extremes"]
    assert extremes["latest"]["value"].endswith(" kg")
    assert extremes["high"]["value"].endswith(" kg")


def test_the_weight_drill_down_charts_daily_weight_and_the_seven_day_average(signed_in):
    response = signed_in.get(
        reverse("report_metric", kwargs={"metric": "body_weight"}), {"range": "90d"}
    )
    body = content_of(response)
    chart = response.context["chart"]

    assert [line["label"] for line in chart["lines"]] == ["Daily weight", "7-day average"]
    assert [line["class"] for line in chart["lines"]] == ["series-1", "series-2 avg"]
    assert [(item["label"], item["class"]) for item in response.context["legend"]] == [
        ("Daily weight", "series-1"),
        ("7-day average", "series-2 avg"),
    ]
    assert 'class="chart-line series-2 avg"' in body
    assert "chart-legend" in body
    assert '<th scope="col" class="num">7-day average</th>' in body
    assert response.context["rows"][0]["average"] == "72.7 kg"
    assert '<td class="num">72.7 kg</td>' in body
    assert any(row["average"] != "—" for row in response.context["rows"])


def test_a_metric_drill_down_without_a_rolling_average_has_no_legend(signed_in):
    response = signed_in.get(reverse("report_metric", kwargs={"metric": "pulse"}), {"range": "90d"})

    assert response.context["legend"] is None
    assert [line["label"] for line in response.context["chart"]["lines"]] == ["Pulse"]
    assert "chart-legend" not in content_of(response)
    assert "7-day average" not in content_of(response)


def test_the_drill_down_marks_the_current_range(signed_in):
    for key in RANGE_KEYS:
        response = signed_in.get(
            reverse("report_metric", kwargs={"metric": "pulse"}), {"range": key}
        )
        body = content_of(response)

        assert response.status_code == 200
        if key == "custom":
            assert re.search(
                r'<button type="button" popovertarget="custom-range-popover" aria-expanded="false" '
                r'class="segmented-item is-current" aria-current="true">',
                group(body, "Date range"),
            )
        else:
            assert (
                f'class="segmented-item is-current" href="?range={key}" aria-current="true">'
                in body
            )
        assert body.count('aria-current="true"') == 1


def test_an_unknown_metric_slug_is_not_found(signed_in):
    response = signed_in.get(reverse("report_metric", kwargs={"metric": "blood_sugar"}))

    assert response.status_code == 404


def test_another_owners_data_never_appears(client, owner):
    other = get_user_model().objects.create_user(username="other")
    Measurement.objects.create(
        owner=other,
        metric="pulse",
        at=moment(timezone.localdate()),
        value=Decimal("61"),
        unit="/min",
        note="",
    )
    client.force_login(other)

    body_response = client.get(reverse("reports"))
    drill = client.get(reverse("report_metric", kwargs={"metric": "body_weight"}))
    panel = client.get(bp_url())
    composition = client.get(reverse("report_composition"))
    body = content_of(body_response)

    assert body.count("No readings in") == 4
    assert "No weight readings in" in content_of(drill)
    assert "No body fat &amp; skeletal muscle readings in" in content_of(composition)
    assert "72.5" not in body
    assert "72.5" not in content_of(drill)
    assert "72.5" not in content_of(composition)
    assert "72.5" not in content_of(panel)
    assert "61" in content_of(panel)
    assert body_response.context["readings_total"] == 1
    assert body_response.context["imports"] is None
    assert body_response.context["blood_pressure"]["latest"] is None
    assert body_response.context["weight"]["latest"] is None


@pytest.mark.django_db
def test_readings_outside_the_range_do_not_add_a_single_query(signed_in, owner):
    with CaptureQueriesContext(connection) as captured:
        before = signed_in.get(reverse("reports"), {"range": "30d"})
    queries = len(captured.captured_queries)

    old = moment(timezone.localdate() - timedelta(days=1500))
    Measurement.objects.bulk_create(
        [
            measurement(owner, metric, old + timedelta(days=day, hours=hour), value)
            for day in range(100)
            for hour, (metric, value) in enumerate(
                (
                    ("body_weight", 90.5),
                    ("body_fat_pct", 25.5),
                    ("systolic_bp", 150),
                    ("diastolic_bp", 95),
                )
            )
        ]
    )

    with CaptureQueriesContext(connection) as captured:
        after = signed_in.get(reverse("reports"), {"range": "30d"})

    assert len(captured.captured_queries) == queries
    assert after.context["readings_total"] == before.context["readings_total"]
    assert after.context["blood_pressure"]["latest"] == before.context["blood_pressure"]["latest"]
    assert after.context["weight"]["latest"] == before.context["weight"]["latest"]
    assert after.context["range"]["start"] == before.context["range"]["start"]
    assert stable_body(after.content) == stable_body(before.content)

    series = _history(owner, _fetch_window(after.context["range"]))
    assert sum(len(points) for points in series.values()) < 400


def test_the_page_stays_under_forty_queries(signed_in):
    today = timezone.localdate()
    with CaptureQueriesContext(connection) as captured:
        response = signed_in.get(reverse("reports"), {"range": "90d"})

    assert response.status_code == 200
    assert len(captured.captured_queries) < 40

    with CaptureQueriesContext(connection) as captured:
        custom = signed_in.get(reverse("reports"), custom_params(today))

    assert custom.status_code == 200
    assert custom.context["range"]["key"] == "custom"
    assert len(captured.captured_queries) < 40


def test_the_printed_pages_hide_the_nav_and_keep_tables_open(signed_in):
    bodies = [content_of(signed_in.get(page)) for page in [reverse("reports"), *chart_pages()]]
    body = "\n".join(bodies)
    css = Path(finders.find("records/app.css")).read_text(encoding="utf-8")
    print_block = css[css.index("@media print {") :]

    assert 'class="data-table" data-print-open' in body
    assert body.count("data-print-open") >= 5
    assert all("records/print.js" in page for page in bodies)
    assert 'type="button" data-print>Print</button>' in body
    assert ".site-header," in print_block
    assert print_block.index(".site-header,") < print_block.index("display: none")
    assert ".segmented," in print_block
    assert "details[data-print-open]::details-content" in print_block
    assert "content-visibility: visible" in print_block


def test_the_print_script_opens_the_data_tables():
    script = Path(finders.find("records/print.js")).read_text(encoding="utf-8")

    assert 'querySelectorAll("[data-print-open]")' in script
    assert 'querySelectorAll("[data-print]")' in script
    assert 'addEventListener("click"' in script
    assert "window.print()" in script
    assert "beforeprint" in script
    assert "afterprint" in script


def test_the_scroll_script_is_loaded_on_every_report_page(signed_in):
    bodies = [content_of(signed_in.get(page)) for page in [reverse("reports"), *chart_pages()]]

    assert len(bodies) == 6
    assert all("records/scroll.js" in page for page in bodies)


def test_the_scroll_script_saves_and_restores_the_scroll_position_per_path():
    script = Path(finders.find("records/scroll.js")).read_text(encoding="utf-8")

    assert '"omron-scroll:" + window.location.pathname' in script
    assert "window.scrollY" in script
    assert "sessionStorage.setItem(KEY" in script
    assert "sessionStorage.getItem(KEY)" in script
    assert "sessionStorage.removeItem(KEY)" in script
    assert "window.scrollTo(0, Number(saved) || 0)" in script
    assert "url.pathname === window.location.pathname" in script
    assert 'getElementById("custom-range-popover")' in script
    assert 'addEventListener("toggle"' in script
    assert 'setAttribute("aria-expanded", String(event.newState === "open"))' in script


def test_the_scroll_script_reveals_the_current_pill_and_then_restores_the_vertical_position():
    script = Path(finders.find("records/scroll.js")).read_text(encoding="utf-8")

    assert "function revealCurrent() {" in script
    assert 'document.querySelectorAll(".segmented")' in script
    assert "if (row.scrollWidth <= row.clientWidth) continue;" in script
    assert 'row.querySelector(".segmented-item.is-current")' in script
    assert "if (!current) continue;" in script
    assert "row.scrollLeft += offset - (row.clientWidth - current.offsetWidth) / 2;" in script

    assert "function settle() {" in script
    assert 'document.addEventListener("DOMContentLoaded", settle)' in script
    assert 'window.addEventListener("pageshow", settle)' in script
    assert script.index("revealCurrent();", script.index("function settle()")) < script.index(
        "restore();", script.index("function settle()")
    )
    assert "window.scrollTo(0, Number(saved) || 0)" in script


def test_the_chart_tip_script_is_loaded_on_every_report_page_with_a_chart(signed_in):
    bodies = [content_of(signed_in.get(page)) for page in chart_pages()]

    assert len(bodies) == 5
    assert all("records/chart-tips.js" in page for page in bodies)
    assert "records/chart-tips.js" not in content_of(signed_in.get(reverse("reports")))
    consistency = content_of(signed_in.get(reverse("report_consistency")))
    assert consistency.count('<g class="chart-tip"') == 2
    weight = content_of(signed_in.get(reverse("report_weight")))
    assert weight.count('<g class="chart-tip"') == 1
    composition = content_of(signed_in.get(reverse("report_composition")))
    assert composition.count('<g class="chart-tip"') == 1


def test_the_chart_tip_script_shows_and_hides_the_tip_from_the_shape_title():
    script = Path(finders.find("records/chart-tips.js")).read_text(encoding="utf-8")

    assert 'querySelectorAll("svg.chart")' in script
    assert 'querySelector(".chart-tip")' in script
    assert 'addEventListener("mouseover"' in script
    assert 'addEventListener("mouseout"' in script
    assert 'addEventListener("focusin"' in script
    assert 'addEventListener("focusout"' in script
    assert ".chart-dot, .chart-bar, .chart-line" in script
    assert 'querySelector("title")' in script
    assert 'setAttribute("visibility", "visible")' in script
    assert 'setAttribute("visibility", "hidden")' in script
    assert "getBBox()" in script
    assert 'addEventListener("keydown"' in script
    assert "ArrowRight" in script and "ArrowLeft" in script
    assert "ArrowDown" in script and "ArrowUp" in script
    assert "Home" in script and "End" in script
    assert "chart-point-active" in script
    assert ".chart-dot:not(.avg):not(.outlier), .chart-bar" in script
    assert "else hide(svg);" in script


def test_the_builders_return_the_whole_page_without_a_request(owner):
    today = timezone.localdate()
    context = build_reports(owner, {}, today)

    assert context["range_key"] == "30d"
    assert context["period_label"].endswith(str(today.year))
    assert set(context) >= {
        "has_data",
        "range",
        "range_options",
        "metric",
        "metric_options",
        "report_nav",
        "urls",
        "blood_pressure",
        "weight",
        "composition",
        "imports",
    }
    assert "extra_links" not in context
    assert "kpis" not in context
    assert "sections" not in context
    assert "extremes" not in context
    assert "weekly" not in context
    assert "pressure_mean" not in context
    assert context["blood_pressure"]["latest"] == "126/78 mmHg"
    assert context["weight"]["latest"] == "72.5 kg"
    assert [row["key"] for row in context["composition"]["rows"]] == [
        "body_fat_pct",
        "skeletal_muscle_pct",
    ]
    assert context["urls"]["weight"] == "/reports/weight/?range=30d"
    assert context["urls"]["composition"] == "/reports/composition/?range=30d"
    assert [option["key"] for option in context["metric_options"]] == [
        "body_fat_pct",
        "visceral_fat",
        "resting_metabolism",
        "impedance",
        "body_water_pct",
        "fat_mass",
        "body_temperature",
    ]
    assert [item["key"] for item in context["report_nav"]] == [
        "overview",
        "blood_pressure",
        "weight",
        "composition",
        "consistency",
    ]
    assert [str(item["label"]) for item in context["report_nav"]] == [
        "Overview",
        "Blood pressure",
        "Weight",
        "Body composition",
        "Consistency",
    ]
    assert context["report_nav"][0]["current"] is True
    assert context["report_nav"][0]["url"] == "/reports/?range=30d"

    weight_page = build_report_weight(owner, {"range": "90d", "metric": "impedance"}, today)
    assert "composition" not in weight_page
    assert weight_page["report_nav"][2]["current"] is True
    assert [item["url"] for item in weight_page["report_nav"]] == [
        "/reports/?range=90d",
        "/reports/blood_pressure/?range=90d",
        "/reports/weight/?range=90d",
        "/reports/composition/?range=90d&metric=impedance",
        "/reports/consistency/?range=90d",
    ]
    assert weight_page["weight"]["has_points"] is True

    composition_page = build_report_composition(
        owner, {"range": "90d", "metric": "impedance"}, today
    )
    assert "weight" not in composition_page
    assert composition_page["composition"]["combined"] is False
    assert composition_page["report_nav"][3]["current"] is True
    assert composition_page["report_nav"][3]["url"] == (
        "/reports/composition/?range=90d&metric=impedance"
    )

    consistency_page = build_report_consistency(owner, {}, today)
    assert set(consistency_page) >= {"consistency", "weekly", "report_nav"}
    assert consistency_page["report_nav"][4]["current"] is True
    assert "has_heatmap" not in consistency_page["consistency"]
    assert len(consistency_page["consistency"]["weeks"]) == HEATMAP_WEEKS

    panel_page = build_metric_report(owner, PANEL, {"range": "90d"}, today)
    assert panel_page["blood_pressure"]["has_points"] is True
    assert panel_page["has_points"] is True
    assert panel_page["readings_total"] == panel_page["blood_pressure"]["rows_total"]
    assert panel_page["report_nav"][1]["current"] is True

    drill = build_metric_report(owner, "body_weight", {"range": "all"}, today)
    assert drill["metric_label"] == "Weight"
    assert drill["rows"]
    assert drill["report_nav"][2]["current"] is True
    assert [line["label"] for line in drill["chart"]["lines"]] == [
        "Daily weight",
        "7-day average",
    ]
    assert any(row["average"] != "—" for row in drill["rows"])

    fat = build_metric_report(owner, "body_fat_pct", {"range": "all"}, today)
    assert fat["report_nav"][3]["current"] is True
    assert fat["metric_label"] == "Body fat"


def test_the_builders_return_none_for_an_unknown_metric(owner):
    assert build_metric_report(owner, "blood_sugar", {}, timezone.localdate()) is None


@pytest.mark.django_db
def test_the_composition_card_honours_each_metric_domain(signed_in):
    for metric, (low, high) in METRIC_DOMAINS.items():
        chart = signed_in.get(reverse("report_composition"), {"metric": metric}).context[
            "composition"
        ]["chart"]

        assert chart["y_min"] <= low, metric
        assert chart["y_max"] >= high, metric


@pytest.mark.django_db
def test_the_composition_domain_widens_instead_of_clipping_data_outside_it(client, db):
    user = get_user_model().objects.create_user(username="outside")
    today = timezone.localdate()
    Measurement.objects.bulk_create(
        [
            measurement(user, "body_fat_pct", moment(today - timedelta(days=offset)), value)
            for offset, value in ((0, 10.0), (5, 50.0))
        ]
    )
    client.force_login(user)

    chart = client.get(
        reverse("report_composition"), {"metric": "body_fat_pct", "range": "all"}
    ).context["composition"]["chart"]

    assert chart["y_min"] <= 10
    assert chart["y_max"] >= 50


@pytest.mark.django_db
def test_the_composition_table_caps_at_two_hundred_rows_with_a_note_and_a_link(client, db):
    user = get_user_model().objects.create_user(username="fat-daily")
    today = timezone.localdate()
    Measurement.objects.bulk_create(
        [
            measurement(user, "body_fat_pct", moment(today - timedelta(days=offset)), 22.0)
            for offset in range(CARD_ROW_LIMIT + 50)
        ]
    )
    client.force_login(user)

    response = client.get(reverse("report_composition"), {"metric": "body_fat_pct", "range": "all"})
    composition = response.context["composition"]
    body = content_of(response)

    assert len(composition["rows"]) == CARD_ROW_LIMIT
    assert composition["rows_total"] == CARD_ROW_LIMIT + 50
    today = timezone.localdate()
    window = f"from={(today - timedelta(days=CARD_ROW_LIMIT + 49)).isoformat()}&amp;to={today.isoformat()}"
    assert composition["rows_url"] == (
        f"/readings/?metric=body_fat_pct&from={(today - timedelta(days=CARD_ROW_LIMIT + 49)).isoformat()}"
        f"&to={today.isoformat()}"
    )
    assert f"Showing the {CARD_ROW_LIMIT} most recent of {CARD_ROW_LIMIT + 50} readings" in body
    assert f'href="/readings/?metric=body_fat_pct&amp;{window}"' in body
    assert f'href="/readings/?metric=skeletal_muscle_pct&amp;{window}"' in body
    assert "All body fat readings" in body
    assert "All skeletal muscle readings" in body

    uncapped = composition_card(
        content_of(client.get(reverse("report_composition"), {"metric": "body_fat_pct"}))
    )
    assert "Showing the" not in uncapped


@pytest.mark.django_db
def test_the_blood_pressure_table_caps_at_two_hundred_rows_with_a_note_and_a_link(client, db):
    user = get_user_model().objects.create_user(username="bp-daily")
    today = timezone.localdate()
    rows = []
    for offset in range(CARD_ROW_LIMIT + 10):
        at = moment(today - timedelta(days=offset))
        rows.append(Measurement(owner=user, metric=PANEL, at=at, unit="", note=""))
        for metric, value in (("systolic_bp", 128), ("diastolic_bp", 80), ("pulse", 70)):
            rows.append(measurement(user, metric, at, value))
    Measurement.objects.bulk_create(rows)
    client.force_login(user)

    response = client.get(bp_url(), {"range": "all"})
    card = response.context["blood_pressure"]
    body = content_of(response)

    assert len(card["rows"]) == CARD_ROW_LIMIT
    assert card["rows_total"] == CARD_ROW_LIMIT + 10
    assert card["rows_url"] == "/readings/?metric=blood_pressure"
    assert f"Showing the {CARD_ROW_LIMIT} most recent of {CARD_ROW_LIMIT + 10} readings" in body
    assert 'href="/readings/?metric=blood_pressure"' in body
    assert card["rows"][0]["note"] == ""


@pytest.mark.django_db
def test_the_weekly_card_aggregates_to_months_for_a_long_range(client, db):
    user = get_user_model().objects.create_user(username="weekly-years")
    today = timezone.localdate()
    Measurement.objects.bulk_create(
        [
            measurement(user, "body_weight", moment(today - timedelta(days=7 * week)), 72.0)
            for week in range(CARD_ROW_LIMIT + 10)
        ]
    )
    client.force_login(user)

    response = client.get(reverse("report_consistency"), {"range": "all"})
    weekly = response.context["weekly"]
    body = content_of(response)

    assert weekly["noun"] == "month"
    assert len(weekly["chart"]["bars"]) == weekly["buckets"] <= MAX_BAR_BUCKETS
    assert weekly["rows_total"] == weekly["buckets"]
    assert weekly["aggregate_note"].startswith("Bars aggregated per month")
    assert weekly["aggregate_note"] in body
    assert "<h2>Readings per month</h2>" in body
    assert "Readings per month for " in body
    assert weekly["chart"]["aria_label"].startswith("Readings per month from ")
    assert re.fullmatch(r"[A-Z][a-z]{2} \d{4}", weekly["chart"]["bars"][0]["title"].split(":")[0])
    assert weekly["rows_url"] == "/readings/"
    assert f"in {weekly['buckets']} months" in body


def test_the_weekly_card_caps_months_for_a_huge_custom_range(signed_in):
    today = timezone.localdate()
    response = signed_in.get(
        reverse("report_consistency"),
        {
            "range": "custom",
            "from": (today - timedelta(days=4000)).isoformat(),
            "to": today.isoformat(),
        },
    )
    weekly = response.context["weekly"]

    assert weekly["noun"] == "month"
    assert len(weekly["chart"]["bars"]) <= MAX_BAR_BUCKETS
    assert weekly["rows_total"] == weekly["buckets"] <= MAX_BAR_BUCKETS
    assert "capped to the most recent" in weekly["aggregate_note"]
    assert weekly["aggregate_note"] in content_of(response)
    assert "partial" not in response.context["range"]


def test_the_weekly_card_allocates_only_the_buckets_it_uses_for_a_long_range(signed_in):
    today = timezone.localdate()
    response = signed_in.get(
        reverse("report_consistency"),
        {
            "range": "custom",
            "from": (today - timedelta(days=799)).isoformat(),
            "to": today.isoformat(),
        },
    )
    weekly = response.context["weekly"]
    rng = response.context["range"]

    assert _bucket_count(rng["start"], rng["end"], "week") > MAX_BAR_BUCKETS
    assert weekly["noun"] == "month"
    assert len(weekly["chart"]["bars"]) == weekly["buckets"] <= MAX_BAR_BUCKETS
    assert weekly["rows_total"] == weekly["buckets"]
    assert "partial" not in rng


def test_outlier_rings_have_no_title_and_are_outside_the_navigable_selector(client, db):
    user = get_user_model().objects.create_user(username="ring-nav")
    at = moment(timezone.localdate())
    panel = Measurement.objects.create(owner=user, metric=PANEL, at=at, unit="", note="")
    rows = []
    for metric, value in (("systolic_bp", 141), ("diastolic_bp", 92), ("pulse", 70)):
        row = measurement(user, metric, at, value)
        row.parent = panel
        rows.append(row)
    Measurement.objects.bulk_create(rows)
    client.force_login(user)

    body = content_of(client.get(bp_url(), {"range": "all"}))
    dots = re.findall(r'<circle class="chart-dot([^"]*)"[^>]*>(.*?)</circle>', body, re.S)
    rings = [classes for classes, inner in dots if "outlier" in classes]
    plain = [(classes, inner) for classes, inner in dots if "outlier" not in classes]

    assert rings
    assert all(
        "<title>" not in inner
        for classes, inner in dots
        if "outlier" in classes or "avg" in classes
    )
    assert all("<title>" in inner for classes, inner in plain if "avg" not in classes)
    script = Path(finders.find("records/chart-tips.js")).read_text(encoding="utf-8")
    assert ".chart-dot:not(.avg):not(.outlier), .chart-bar" in script


def test_the_weekly_card_keeps_week_buckets_for_normal_ranges(signed_in):
    response = signed_in.get(reverse("report_consistency"), {"range": "30d"})
    weekly = response.context["weekly"]

    assert weekly["noun"] == "week"
    assert weekly["aggregate_note"] == ""
    rng = response.context["range"]
    assert len(weekly["chart"]["bars"]) == _bucket_count(rng["start"], rng["end"], "week")
    body = content_of(response)
    assert "<h2>Readings per week</h2>" in body
    assert "Readings per week for " in body


def test_the_lede_states_how_recent_the_last_reading_is(signed_in):
    body = content_of(signed_in.get(reverse("reports")))

    assert "last reading today" in body


@pytest.mark.django_db
def test_the_lede_counts_the_days_since_the_last_reading(client, db):
    user = get_user_model().objects.create_user(username="stale-lede")
    old = moment(timezone.localdate() - timedelta(days=400))
    Measurement.objects.create(
        owner=user, metric="body_weight", at=old, value=Decimal("80.5"), unit="kg", note=""
    )
    client.force_login(user)

    response = client.get(reverse("reports"), {"range": "all"})
    body = content_of(response)

    assert response.context["last_reading_days"] == 400
    assert "last reading 400 days ago" in body


def test_the_heatmap_carries_a_visually_hidden_summary(signed_in):
    response = signed_in.get(reverse("report_consistency"))
    body = content_of(response)
    consistency = response.context["consistency"]

    summary = re.search(r'<p class="visually-hidden">(Heatmap of [^<]+)</p>', body)

    assert summary
    assert consistency["window_label"] in summary.group(1)
    assert f"{consistency['days']} days with readings" in summary.group(1)
    assert f"{consistency['readings']} readings in total" in summary.group(1)
    assert "The table below lists each day." in summary.group(1)


@pytest.mark.django_db
def test_the_page_shows_the_year_on_january_day_ticks_across_a_year_boundary(client, db):
    user = get_user_model().objects.create_user(username="yearcross")
    for day, weight in ((date(2025, 12, 20), "72.0"), (date(2026, 1, 10), "71.5")):
        Measurement.objects.create(
            owner=user,
            metric="body_weight",
            at=moment(day),
            value=Decimal(weight),
            unit="kg",
            note="",
        )
    client.force_login(user)

    across = build_report_weight(user, {"range": "all"}, date(2026, 1, 10))
    labels = [label["label"] for label in across["weight"]["chart"]["xlabels"]]
    assert "3 Jan 2026" in labels
    assert "20 Dec" in labels
    assert all("2025" not in label for label in labels if "Jan" not in label)

    single_year_user = get_user_model().objects.create_user(username="january-only")
    for day in (date(2026, 1, 2), date(2026, 1, 9)):
        Measurement.objects.create(
            owner=single_year_user,
            metric="body_weight",
            at=moment(day),
            value=Decimal("72.0"),
            unit="kg",
            note="",
        )
    single = build_report_weight(single_year_user, {"range": "all"}, date(2026, 1, 9))
    labels = [label["label"] for label in single["weight"]["chart"]["xlabels"]]
    assert labels == ["2 Jan", "4 Jan", "7 Jan", "9 Jan"]
