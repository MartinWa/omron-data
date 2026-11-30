import re
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.urls import reverse

from parsing.report import parse_text
from records.importer import import_readings
from records.models import COMPONENTS, METRICS, PANEL, Measurement
from records.queries import measurement_page, timestamp
from records.reports import METRIC_LABELS
from tests.test_import import report

DETAILS = '<details class="card session" data-print-open>'
CLOCK = re.compile(r'<time datetime="([^"]+)"')
CELL = re.compile(r"<td>([^<]+)</td>")


def zone() -> ZoneInfo:
    return ZoneInfo(settings.OMRON_TIME_ZONE)


def owner_with(username: str, *rows: str):
    owner = get_user_model().objects.create_user(username=username)
    import_readings(owner, parse_text(report(*rows)))
    return owner


def stored(owner, metric: str, at: datetime, value=None, note: str = ""):
    return Measurement.objects.create(
        owner=owner,
        metric=metric,
        at=at,
        value=None if value is None else Decimal(str(value)),
        unit=METRICS[metric].unit,
        note=note,
    )


def panels(*days: int) -> list[str]:
    return [f"{day} juni 2024,08:00,130,85,70,," for day in days]


def events(content: str) -> list[str]:
    return content.split(DETAILS)[1:]


def card_time(card: str) -> str:
    return timestamp(datetime.fromisoformat(CLOCK.search(card)[1]))


def component_ids(owner) -> dict[tuple[str, str], int]:
    return {
        (timestamp(at), METRIC_LABELS[metric]): component_id
        for component_id, metric, at in Measurement.objects.filter(
            owner=owner, parent__isnull=False
        ).values_list("id", "metric", "at")
    }


def panel_ids(owner) -> dict[str, int]:
    return {
        timestamp(at): panel_id
        for at, panel_id in Measurement.objects.filter(
            owner=owner, parent__isnull=True
        ).values_list("at", "id")
    }


def pager_links(content: str) -> list[str]:
    pager = content.split('class="pager"')[1].split("</nav>")[0]
    return pager.split("<a ")[1:]


@pytest.mark.django_db
def test_anonymous_visitors_are_sent_to_the_login_page(client):
    response = client.get(reverse("readings"))

    assert response.status_code == 302
    assert reverse("login") in response.url


@pytest.mark.django_db
def test_twenty_five_events_fill_the_first_page_and_page_two_holds_the_rest(client):
    owner = owner_with("alice", *panels(*range(1, 27)))
    client.force_login(owner)

    first = client.get(reverse("readings")).content.decode()
    second = client.get(reverse("readings"), {"page": 2}).content.decode()

    assert first.count(DETAILS) == 25
    assert second.count(DETAILS) == 1


@pytest.mark.django_db
def test_two_metrics_at_one_moment_share_a_single_event(client):
    owner = get_user_model().objects.create_user(username="alice")
    at = datetime(2024, 6, 10, 8, 0, tzinfo=zone())
    stored(owner, "pulse", at, 70)
    stored(owner, "body_weight", at, "72.4")
    client.force_login(owner)

    content = client.get(reverse("readings")).content.decode()

    assert content.count(DETAILS) == 1
    assert content.count('scope="rowgroup"') == 0
    assert content.count('scope="row"') == 2
    assert content.count("<td>Pulse</td>") == 0
    assert content.count('<th scope="row">Pulse</th>') == 1
    assert content.count('<th scope="row">Weight</th>') == 1
    assert ">Weigh-in<" in content
    assert "2 readings" in content


@pytest.mark.django_db
def test_the_panel_components_sit_under_one_heading_in_pressure_order(client):
    owner = owner_with("alice", *panels(10))
    client.force_login(owner)

    event = events(client.get(reverse("readings")).content.decode())[0]

    assert event.count('scope="rowgroup"') == 1
    assert "Blood pressure" in event.split('scope="rowgroup"')[1]
    assert event.index("Systolic") < event.index("Diastolic") < event.index("Pulse")


@pytest.mark.django_db
def test_values_carry_their_unit_and_a_missing_value_is_an_em_dash(client):
    owner = owner_with("alice", *panels(10))
    stored(owner, "body_weight", datetime(2024, 6, 11, 8, 0, tzinfo=zone()), None)
    client.force_login(owner)

    content = client.get(reverse("readings")).content.decode()

    assert '<td class="num">130</td>' in content
    assert '<td class="muted">mmHg</td>' in content
    assert '<td class="num">—</td>' in content
    assert "None" not in content


@pytest.mark.django_db
def test_the_event_note_is_shown_once(client):
    owner = owner_with("alice", "10 juni 2024,08:00,130,85,70,,AFib")
    client.force_login(owner)

    content = client.get(reverse("readings")).content.decode()

    assert content.count("AFib") == 1


@pytest.mark.django_db
def test_the_metric_filter_narrows_the_list_and_stays_selected(client):
    owner = owner_with("alice", *panels(10))
    stored(owner, "body_weight", datetime(2024, 6, 11, 8, 0, tzinfo=zone()), "72.4")
    client.force_login(owner)

    content = client.get(reverse("readings"), {"metric": "body_weight"}).content.decode()

    assert content.count(DETAILS) == 1
    assert '<option value="body_weight" selected>Weight</option>' in content
    assert '<td class="muted">mmHg</td>' not in content


@pytest.mark.django_db
def test_a_component_metric_filter_still_finds_its_panel(client):
    owner = owner_with("alice", *panels(10, 11))
    client.force_login(owner)

    content = client.get(reverse("readings"), {"metric": "pulse"}).content.decode()

    assert content.count(DETAILS) == 2
    assert content.count('scope="rowgroup"') == 2


@pytest.mark.django_db
def test_a_panel_filtered_by_its_own_metric_renders_once_with_its_three_components(client):
    owner = owner_with("alice", *panels(10))
    client.force_login(owner)

    content = client.get(reverse("readings"), {"metric": "blood_pressure"}).content.decode()
    card = events(content)[0]

    assert content.count(DETAILS) == 1
    assert card.count('class="badge"') == 1
    assert card.count('scope="rowgroup"') == 1
    assert card.count("<tbody>") == 1
    assert card.count("<td>Systolic</td>") == 1
    assert card.count("<td>Diastolic</td>") == 1
    assert card.count("<td>Pulse</td>") == 1
    assert "3 readings</caption>" in card


@pytest.mark.django_db
def test_a_pulse_filter_still_reaches_the_panel_through_its_component_once(client):
    owner = owner_with("alice", *panels(10, 11))
    client.force_login(owner)

    content = client.get(reverse("readings"), {"metric": "pulse"}).content.decode()

    assert content.count(DETAILS) == 2
    assert [card.count('class="badge"') for card in events(content)] == [1, 1]
    assert content.count("3 readings</caption>") == 2


@pytest.mark.django_db
def test_the_date_filters_include_the_whole_boundary_day(client):
    owner = get_user_model().objects.create_user(username="alice")
    day = datetime(2024, 6, 10, tzinfo=zone())
    stored(owner, "body_weight", day.replace(hour=0, minute=1), "72.4")
    stored(owner, "body_weight", day.replace(hour=23, minute=59), "72.5")
    stored(owner, "body_weight", day - timedelta(minutes=1), "72.3")
    client.force_login(owner)

    content = client.get(
        reverse("readings"), {"from": "2024-06-10", "to": "2024-06-10"}
    ).content.decode()

    assert content.count(DETAILS) == 2
    assert "72.3" not in content


@pytest.mark.django_db
def test_the_extreme_date_filters_still_list_what_they_bound(client):
    owner = get_user_model().objects.create_user(username="alice")
    stored(owner, "body_weight", datetime(2024, 6, 10, 8, 0, tzinfo=zone()), "72.4")
    client.force_login(owner)

    earliest = client.get(reverse("readings"), {"from": "0001-01-01"}).content.decode()
    latest = client.get(reverse("readings"), {"to": "9999-12-31"}).content.decode()
    both = client.get(
        reverse("readings"), {"from": "0001-01-01", "to": "9999-12-31"}
    ).content.decode()

    for body in (earliest, latest, both):
        assert body.count(DETAILS) == 1
        assert "72.4" in body
        assert "is not a date" not in body
    assert '<input id="filter-from" type="date" name="from" value="0001-01-01">' in earliest
    assert '<input id="filter-to" type="date" name="to" value="9999-12-31">' in latest


@pytest.mark.django_db
def test_the_maximum_date_filter_keeps_the_day_it_names(client):
    owner = get_user_model().objects.create_user(username="alice")
    stored(owner, "body_weight", datetime(2024, 6, 10, 8, 0, tzinfo=zone()), "72.3")
    stored(owner, "body_weight", datetime(9999, 12, 31, 8, 0, tzinfo=zone()), "72.4")
    client.force_login(owner)

    from_last = client.get(reverse("readings"), {"from": "9999-12-31"}).content.decode()
    to_last = client.get(reverse("readings"), {"to": "9999-12-31"}).content.decode()
    to_previous = client.get(reverse("readings"), {"to": "9999-12-30"}).content.decode()

    assert from_last.count(DETAILS) == 1
    assert "72.4" in from_last
    assert "72.3" not in from_last
    assert '<input id="filter-from" type="date" name="from" value="9999-12-31">' in from_last
    assert to_last.count(DETAILS) == 2
    assert "72.4" in to_last
    assert '<input id="filter-to" type="date" name="to" value="9999-12-31">' in to_last
    assert to_previous.count(DETAILS) == 1
    assert "72.4" not in to_previous
    assert "72.3" in to_previous


@pytest.mark.django_db
def test_an_impossible_date_filter_is_announced_instead_of_applied(client):
    owner = owner_with("alice", *panels(9, 10))
    client.force_login(owner)

    content = client.get(reverse("readings"), {"to": "2024-02-31"}).content.decode()

    assert content.count(DETAILS) == 2
    assert "2024-02-31 is not a date, so the filter was ignored." in content
    assert '<input id="filter-to" type="date" name="to" value="">' in content
    hostile = client.get(
        reverse("readings"), {"to": '"><script>alert(1)</script>'}
    ).content.decode()
    assert "<script>alert(1)</script>" not in hostile


@pytest.mark.django_db
def test_a_basic_format_date_is_echoed_in_the_form_the_input_needs(client):
    owner = owner_with("alice", *panels(9, 10))
    client.force_login(owner)

    content = client.get(reverse("readings"), {"from": "20240610"}).content.decode()

    assert content.count(DETAILS) == 1
    assert '<input id="filter-from" type="date" name="from" value="2024-06-10">' in content
    assert 'value="20240610"' not in content
    assert "is not a date" not in content


@pytest.mark.django_db
def test_a_note_from_the_csv_reaches_the_page_as_text_not_markup(client):
    owner = get_user_model().objects.create_user(username="alice")
    note = "<img src=x onerror=alert(1)>"
    stored(owner, "body_weight", datetime(2024, 6, 10, 8, 0, tzinfo=zone()), "72.4", note=note)
    client.force_login(owner)

    content = client.get(reverse("readings")).content.decode()

    assert "&lt;img src=x onerror=alert(1)&gt;" in content
    assert note not in content


@pytest.mark.django_db
def test_the_search_matches_a_note_without_regard_to_case_and_is_echoed(client):
    owner = owner_with("alice", "10 juni 2024,08:00,130,85,70,,AFib")
    client.force_login(owner)

    content = client.get(reverse("readings"), {"q": "afib"}).content.decode()

    assert content.count(DETAILS) == 1
    assert 'value="afib"' in content


@pytest.mark.django_db
def test_a_filtered_empty_list_keeps_the_form_and_asks_for_other_filters(client, alice):
    client.force_login(alice)

    content = client.get(reverse("readings"), {"q": "nothing-matches"}).content.decode()

    assert "No readings match these filters." in content
    assert "No readings yet." not in content
    assert "data-filter-form" in content
    assert ">Clear filters<" in content


@pytest.mark.django_db
def test_an_account_with_nothing_stored_is_invited_to_import(client):
    owner = get_user_model().objects.create_user(username="alice")
    client.force_login(owner)

    content = client.get(reverse("readings")).content.decode()

    assert "No readings yet." in content
    assert "No readings match these filters." not in content
    assert f'href="{reverse("imports")}"' in content


@pytest.mark.django_db
def test_the_pager_keeps_the_metric_filter(client):
    owner = owner_with("alice", *panels(*range(1, 27)))
    client.force_login(owner)

    content = client.get(reverse("readings"), {"metric": "blood_pressure"}).content.decode()

    following = [link for link in pager_links(content) if 'rel="next"' in link][0]
    assert "metric=blood_pressure" in following
    assert "page=2" in following


@pytest.mark.django_db
def test_a_disabled_pager_link_has_no_target_to_activate(client):
    owner = owner_with("alice", *panels(*range(1, 27)))
    client.force_login(owner)

    content = client.get(reverse("readings"), {"page": 2}).content.decode()

    disabled = [link for link in pager_links(content) if 'aria-disabled="true"' in link]
    assert len(disabled) == 1
    assert "href=" not in disabled[0]


@pytest.mark.django_db
def test_each_event_table_is_captioned_for_screen_readers(client):
    owner = owner_with("alice", *panels(10))
    client.force_login(owner)

    content = client.get(reverse("readings")).content.decode()

    caption = '<caption class="visually-hidden">Blood pressure on 2024-06-10 08:00'
    assert caption in content
    assert "3 readings</caption>" in content


@pytest.mark.django_db
def test_the_page_count_matches_the_api_for_the_same_filters(client, auth, alice):
    client.force_login(alice)

    page = client.get(reverse("readings"), {"metric": "blood_pressure"})
    body = auth.get("/api/v1/measurements", {"metric": "blood_pressure"}).json()

    assert page.context["page"].paginator.count == body["count"]


@pytest.mark.django_db
def test_another_owners_readings_never_appear(client, alice, bob):
    client.force_login(alice)

    content = client.get(reverse("readings")).content.decode()

    assert content.count(DETAILS) == 4
    assert "AFib" not in content


@pytest.mark.django_db
def test_the_page_loads_the_filter_and_print_scripts(client):
    owner = owner_with("alice", *panels(10))
    client.force_login(owner)

    content = client.get(reverse("readings")).content.decode()

    assert "records/filters.js" in content
    assert "records/print.js" in content
    assert content.count("data-print-open") == 1


@pytest.mark.django_db
def test_a_row_header_does_not_borrow_the_column_header_style():
    css = Path(finders.find("records/app.css")).read_text(encoding="utf-8")
    block = css[css.index('.table tbody th[scope="row"]') :]

    assert "font-weight: 400" in block[:400]
    assert "text-transform: none" in block[:400]


@pytest.mark.django_db
def test_the_last_row_rule_still_draws_lines_between_single_row_groups():
    css = Path(finders.find("records/app.css")).read_text(encoding="utf-8")
    block = css[css.index(".table tbody:last-of-type tr:last-child") :][:140]

    assert "td," in block
    assert "th {" in block


@pytest.mark.django_db
def test_the_readings_page_renders_the_panels_measurement_page_returns(client):
    owner = owner_with("alice", *panels(9, 10, 11, 12, 13))
    import_readings(owner, parse_text(report("11 juni 2024,09:00,132,,66,,")))
    import_readings(owner, parse_text(report("11 juni 2024,09:00,,88,,,")))
    import_readings(owner, parse_text(report("12 juni 2024,09:00,140,90,,,")))
    client.force_login(owner)
    window = {"from": "2024-06-10", "to": "2024-06-12"}
    since = datetime(2024, 6, 10, tzinfo=zone())
    until = datetime(2024, 6, 12, 23, 59, tzinfo=zone())
    api = measurement_page(
        owner,
        metric=PANEL,
        level="panel",
        include_components=True,
        since=since,
        until=until,
    )
    by_time = panel_ids(owner)
    components = component_ids(owner)
    cards = events(client.get(reverse("readings"), {"metric": PANEL, **window}).content.decode())
    shown = [
        {label: components[(card_time(card), label)] for label in CELL.findall(card)}
        for card in cards
    ]
    returned = [
        {METRIC_LABELS[component["metric"]]: component["id"] for component in item["components"]}
        for item in api["items"]
    ]

    assert cards, "the readings page rendered no card in the window"
    assert len(cards) == len(api["items"])
    assert [by_time[card_time(card)] for card in cards] == [item["id"] for item in api["items"]]
    assert shown == returned

    assert {len(card) for card in shown} == {2, 3}, (
        "the fixture needs a panel without a pulse next to the complete ones"
    )
    assert [len(CELL.findall(card)) for card in cards] == [len(card) for card in shown], (
        "a card renders the same component row twice"
    )
    assert [list(card) for card in shown] != [list(item) for item in returned], (
        "the fixture needs a panel whose components arrived in separate imports"
    )

    position = {code: index for index, code in enumerate(COMPONENTS)}
    label_code = {label: code for code, label in METRIC_LABELS.items()}
    for card in shown:
        rendered = [position[label_code[label]] for label in card]
        assert rendered == sorted(rendered)
    for item in returned:
        identifiers = list(item.values())
        assert identifiers == sorted(identifiers)

    pulse = measurement_page(owner, metric="pulse", level="component", since=since, until=until)
    carrying = {item["parent_id"] for item in pulse["items"]}
    filtered = events(
        client.get(reverse("readings"), {"metric": "pulse", **window}).content.decode()
    )

    assert carrying
    assert carrying < {item["id"] for item in api["items"]}
    assert carrying == {by_time[card_time(card)] for card in filtered}
