from datetime import UTC, datetime
from decimal import Decimal
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext

from parsing.report import Reading, parse_text
from records.importer import (
    CONFLICT,
    MISMATCH,
    UNSTORABLE,
    Rejected,
    import_readings,
    import_report,
    local_zone,
    value_text,
)
from records.management.commands.import_omron import stamp
from records.models import ImportRun, Measurement
from records.tokens import issue

HEADER = "Datum,Tid,Systoliskt tryck (mmHg),Diastoliskt tryck (mmHg),Puls (slag/min),Anmärkningar,Mätläge"
NONE = {"created": 0, "skipped": 0, "conflicts": 0, "overwritten": 0, "panels": 0, "invalid": 0}


def report(*rows: str) -> str:
    return "\n".join([HEADER, *rows, ""])


def window(*rows: str) -> list[Reading]:
    return parse_text(report(*rows))


WEIGHT_HEADER = "Datum,Tid,Vikt (kg)"


def weights(*rows: str) -> str:
    return "\n".join([WEIGHT_HEADER, *rows, ""])


def counts(**overrides: int) -> dict[str, int]:
    return NONE | overrides


REPORT = report("04 juli 2024,10:31,145,81,68,,AFib")


@pytest.fixture
def owner(db):
    return get_user_model().objects.create_user(username="alice")


def test_import_creates_panel_and_components(owner):
    result = import_readings(owner, parse_text(REPORT))

    assert result == counts(created=3, panels=1)
    panel = Measurement.objects.get(owner=owner, metric="blood_pressure")
    assert panel.note == "AFib"
    assert panel.components.count() == 3
    assert set(panel.components.values_list("metric", flat=True)) == {
        "systolic_bp",
        "diastolic_bp",
        "pulse",
    }


def test_import_is_idempotent(owner):
    readings = parse_text(REPORT)
    import_readings(owner, readings)
    result = import_readings(owner, readings)

    assert result == counts(skipped=3)
    assert Measurement.objects.filter(owner=owner).count() == 4


def test_identical_reimport_writes_nothing(owner):
    readings = parse_text(REPORT)
    import_readings(owner, readings)

    with CaptureQueriesContext(connection) as captured:
        import_readings(owner, readings)

    writes = [
        query["sql"]
        for query in captured.captured_queries
        if query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
    ]
    assert writes == []


def test_sliding_window_adds_only_the_new_readings(owner):
    early = window(
        "03 juni 2024,08:00,130,85,70,,",
        "10 juni 2024,08:00,131,86,71,,",
        "20 juni 2024,08:00,132,87,72,,",
        "26 juni 2024,08:00,133,88,73,,",
    )
    late = window(
        "20 juni 2024,08:00,132,87,72,,",
        "25 juni 2024,08:00,134,89,74,,",
        "01 juli 2024,08:00,135,90,75,,",
    )

    first = import_readings(owner, early)
    second = import_readings(owner, late)

    assert first == counts(created=12, panels=4)
    assert second == counts(created=6, skipped=3, panels=2)
    assert Measurement.objects.filter(owner=owner, metric="blood_pressure").count() == 6
    assert Measurement.objects.filter(owner=owner).count() == 24
    assert (
        Measurement.objects.filter(owner=owner, parent__isnull=True)
        .exclude(metric="blood_pressure")
        .count()
        == 0
    )


def test_numerically_equal_value_is_skipped_regardless_of_formatting(owner):
    at = datetime(2024, 6, 10, 8, 0)
    import_readings(owner, [Reading(at, "body_weight", Decimal("131"))])

    result = import_readings(owner, [Reading(at, "body_weight", Decimal("131.0"))])

    assert result == counts(skipped=1)
    assert Measurement.objects.get(owner=owner, metric="body_weight").value == Decimal("131")


def test_conflict_keeps_the_stored_value(owner):
    import_readings(owner, window("10 juni 2024,08:00,130,85,70,,"))

    result = import_readings(owner, window("10 juni 2024,08:00,160,85,70,,"))

    assert result == counts(skipped=2, conflicts=1)
    assert Measurement.objects.get(owner=owner, metric="systolic_bp").value == Decimal("130")


def test_conflict_detail_names_the_moment_metric_and_both_values(owner):
    import_readings(owner, window("10 juni 2024,08:00,130,85,70,,"))
    rejected: list[Rejected] = []

    import_readings(owner, window("10 juni 2024,08:00,160,85,70,,"), rejected=rejected)

    assert rejected == [
        Rejected(
            CONFLICT,
            datetime(2024, 6, 10, 8, 0, tzinfo=local_zone()),
            "systolic_bp",
            Decimal("130"),
            Decimal("160"),
        )
    ]


def test_a_conflicting_note_never_reaches_the_panel(owner):
    import_readings(owner, window("04 juli 2024,10:31,145,81,68,,"))
    panel = Measurement.objects.get(owner=owner, metric="blood_pressure")
    assert panel.note == ""

    result = import_readings(owner, window("04 juli 2024,10:31,160,81,68,,AFib"))

    assert result == counts(skipped=2, conflicts=1)
    panel.refresh_from_db()
    assert panel.note == ""


def test_overwrite_applies_the_conflicting_value(owner):
    import_readings(owner, window("10 juni 2024,08:00,130,85,70,,"))

    result = import_readings(owner, window("10 juni 2024,08:00,160,85,70,,"), overwrite=True)

    assert result == counts(skipped=2, overwritten=1)
    assert Measurement.objects.get(owner=owner, metric="systolic_bp").value == Decimal("160")


def test_duplicate_reading_in_one_call_keeps_the_first(owner):
    at = datetime(2024, 6, 10, 8, 0)

    result = import_readings(
        owner,
        [Reading(at, "pulse", Decimal("70")), Reading(at, "pulse", Decimal("90"))],
    )

    assert result == counts(created=1, skipped=1, panels=1)
    assert Measurement.objects.get(owner=owner, metric="pulse").value == Decimal("70")


def test_partial_reading_completed_later_keeps_one_panel(owner):
    first = import_readings(owner, window("10 juni 2024,08:00,130,85,,,"))
    second = import_readings(owner, window("10 juni 2024,08:00,130,85,70,,"))

    assert first == counts(created=2, panels=1)
    assert second == counts(created=1, skipped=2)
    panel = Measurement.objects.get(owner=owner, metric="blood_pressure")
    assert panel.components.count() == 3
    assert Measurement.objects.filter(owner=owner, parent__isnull=True).count() == 1


def test_panel_note_is_refreshed_when_a_component_carries_it(owner):
    import_readings(owner, window("10 juni 2024,08:00,130,85,70,,"))
    panel = Measurement.objects.get(owner=owner, metric="blood_pressure")
    assert panel.note == ""

    result = import_readings(owner, window("10 juni 2024,08:00,130,85,70,,AFib"))

    assert result == counts(skipped=3)
    panel.refresh_from_db()
    assert panel.note == "AFib"


def test_overwrite_leaves_a_stored_note_alone_when_the_file_carries_none(owner):
    import_readings(owner, window("10 juni 2024,08:00,130,85,70,,AFib"))

    result = import_readings(owner, window("10 juni 2024,08:00,130,85,70,,"), overwrite=True)

    assert result == counts(skipped=3)
    assert Measurement.objects.get(owner=owner, metric="systolic_bp").note == "AFib"
    assert Measurement.objects.get(owner=owner, metric="blood_pressure").note == "AFib"


def test_overwrite_replaces_a_stored_note_the_file_disagrees_with(owner):
    import_readings(owner, window("10 juni 2024,08:00,130,85,70,,AFib"))

    result = import_readings(
        owner, window("10 juni 2024,08:00,130,85,70,,Measure now"), overwrite=True
    )

    assert result == counts(skipped=2, overwritten=1)
    assert Measurement.objects.get(owner=owner, metric="systolic_bp").note == "Measure now"
    assert Measurement.objects.get(owner=owner, metric="blood_pressure").note == "Measure now"


def test_overwrite_applies_a_note_the_stored_row_does_not_carry(owner):
    import_readings(owner, window("10 juni 2024,08:00,130,85,70,,"))

    result = import_readings(owner, window("10 juni 2024,08:00,130,85,70,,AFib"), overwrite=True)

    assert result == counts(skipped=2, overwritten=1)
    assert Measurement.objects.get(owner=owner, metric="systolic_bp").note == "AFib"
    assert Measurement.objects.get(owner=owner, metric="blood_pressure").note == "AFib"


def test_a_plain_import_fills_an_empty_component_note_and_still_counts_it_skipped(owner):
    import_readings(owner, window("10 juni 2024,08:00,130,85,70,,"))

    result = import_readings(owner, window("10 juni 2024,08:00,130,85,70,,AFib"))

    assert result == counts(skipped=3)
    assert Measurement.objects.get(owner=owner, metric="systolic_bp").note == "AFib"
    assert Measurement.objects.get(owner=owner, metric="blood_pressure").note == "AFib"


def test_a_plain_import_never_replaces_a_stored_note(owner):
    import_readings(owner, window("10 juni 2024,08:00,130,85,70,,AFib"))

    result = import_readings(owner, window("10 juni 2024,08:00,130,85,70,,Measure now"))

    assert result == counts(skipped=3)
    assert Measurement.objects.get(owner=owner, metric="systolic_bp").note == "AFib"
    assert Measurement.objects.get(owner=owner, metric="blood_pressure").note == "AFib"


def test_a_plain_import_never_clears_a_stored_note(owner):
    import_readings(owner, window("10 juni 2024,08:00,130,85,70,,AFib"))

    result = import_readings(owner, window("10 juni 2024,08:00,130,85,70,,"))

    assert result == counts(skipped=3)
    assert Measurement.objects.get(owner=owner, metric="systolic_bp").note == "AFib"
    assert Measurement.objects.get(owner=owner, metric="blood_pressure").note == "AFib"


def test_ambiguous_autumn_hour_still_deduplicates(owner):
    autumn = window("26 oktober 2025,02:30,130,85,70,,")

    first = import_readings(owner, autumn)
    second = import_readings(owner, autumn)

    assert first == counts(created=3, panels=1)
    assert second == counts(skipped=3)
    systolic = Measurement.objects.filter(owner=owner, metric="systolic_bp")
    assert systolic.count() == 1
    assert systolic.get().at.astimezone(UTC) == datetime(2025, 10, 26, 0, 30, tzinfo=UTC)
    assert Measurement.objects.filter(owner=owner, metric="blood_pressure").count() == 1


@pytest.mark.parametrize(
    "rows",
    [
        ("29 mars 2026,02:30,130,85,70,,", "29 mars 2026,03:30,131,86,71,,"),
        ("29 mars 2026,03:30,131,86,71,,", "29 mars 2026,02:30,130,85,70,,"),
    ],
)
def test_a_wall_clock_that_never_existed_never_displaces_a_real_reading(owner, rows):
    results = [import_readings(owner, window(row)) for row in rows]

    assert sum(result["invalid"] for result in results) == 1
    systolic = Measurement.objects.filter(owner=owner, metric="systolic_bp")
    assert systolic.count() == 1
    assert systolic.get().value == Decimal("131")
    assert systolic.get().at.astimezone(UTC) == datetime(2026, 3, 29, 1, 30, tzinfo=UTC)
    assert Measurement.objects.filter(owner=owner, metric="blood_pressure").count() == 1


@override_settings(OMRON_TIME_ZONE="UTC")
def test_the_configured_zone_decides_which_wall_clocks_exist(owner):
    result = import_readings(owner, window("29 mars 2026,02:30,130,85,70,,"))

    assert result == counts(created=3, panels=1)
    systolic = Measurement.objects.get(owner=owner, metric="systolic_bp")
    assert systolic.at.astimezone(UTC) == datetime(2026, 3, 29, 2, 30, tzinfo=UTC)


def test_command_reports_a_wall_clock_that_never_existed(owner, tmp_path):
    (tmp_path / "export.csv").write_text(report("29 mars 2026,02:30,130,85,70,,"), encoding="utf-8")

    out = StringIO()
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=out)

    text = out.getvalue()
    assert (
        "export.csv: 3 readings, 0 created, 0 skipped, 0 conflicts, 0 overwritten, 0 new panels"
        in text
    )
    assert (
        "  2026-03-29 02:30 does not exist in Europe/Stockholm, so it was not imported; "
        "check OMRON_TIME_ZONE if the zone is wrong\n" in text
    )
    assert "total: 1 files, 3 readings, 0 created, 0 skipped, 0 conflicts, 0 overwritten" in text
    assert "1 invalid" in text
    assert "cannot hold" not in text
    assert not Measurement.objects.filter(owner=owner).exists()


def test_a_value_outside_the_range_is_rejected_and_nothing_is_written(owner, tmp_path):
    (tmp_path / "export.csv").write_text(weights("10 juni 2024,08:00,12345678.9"), encoding="utf-8")

    out = StringIO()
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=out)

    text = out.getvalue()
    assert "export.csv: 1 readings, 0 created" in text
    assert "1 invalid" in text
    assert (
        "  2024-06-10 08:00 body_weight: 12345678.9 is outside the range this app stores, "
        "so it was not imported\n" in text
    )
    assert "OMRON_TIME_ZONE" not in text
    assert "does not exist in" not in text
    assert not Measurement.objects.filter(owner=owner).exists()


@pytest.mark.parametrize("cell", ["NaN", "Infinity"])
def test_the_command_names_the_value_it_could_not_store(owner, tmp_path, cell):
    (tmp_path / "export.csv").write_text(weights(f"10 juni 2024,08:00,{cell}"), encoding="utf-8")

    out = StringIO()
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=out)

    assert f"body_weight: {cell} is outside the range this app stores" in out.getvalue()
    assert "OMRON_TIME_ZONE" not in out.getvalue()


@pytest.mark.parametrize("cell", ["12345678,9", "1e9", "NaN", "Infinity", "999999,9996", "1000000"])
def test_a_cell_the_app_cannot_store_is_counted_invalid(owner, cell):
    rejected: list[Rejected] = []

    result = import_readings(
        owner,
        [Reading(datetime(2024, 6, 10, 8, 0), "body_weight", Decimal(cell.replace(",", ".")))],
        rejected=rejected,
    )

    assert result == counts(invalid=1)
    assert not Measurement.objects.filter(owner=owner).exists()
    assert [item.kind for item in rejected] == [UNSTORABLE]
    assert rejected[0].metric == "body_weight"


def test_one_bad_cell_counts_once_however_many_rows_carry_it(owner):
    at = datetime(2024, 6, 10, 8, 0)
    rejected: list[Rejected] = []

    result = import_readings(
        owner,
        [
            Reading(at, "body_weight", Decimal("12345678.9")),
            Reading(at, "body_weight", Decimal("12345678.9")),
        ],
        rejected=rejected,
    )

    assert result == counts(invalid=1)
    assert len(rejected) == 1


@pytest.mark.parametrize(
    ("metric", "value"),
    [
        ("systolic_bp", "400"),
        ("systolic_bp", "40"),
        ("diastolic_bp", "250"),
        ("pulse", "400"),
        ("body_weight", "900"),
        ("body_temperature", "60"),
    ],
)
def test_a_value_outside_the_plausible_range_of_its_metric_is_rejected(owner, metric, value):
    rejected: list[Rejected] = []

    result = import_readings(
        owner,
        [Reading(datetime(2024, 6, 10, 8, 0), metric, Decimal(value))],
        rejected=rejected,
    )

    assert result == counts(invalid=1)
    assert [item.kind for item in rejected] == [UNSTORABLE]
    assert not Measurement.objects.filter(owner=owner).exists()


def test_a_blood_pressure_inside_the_plausible_range_still_imports(owner):
    result = import_readings(
        owner,
        [
            Reading(datetime(2024, 6, 10, 8, 0), "systolic_bp", Decimal("250")),
            Reading(datetime(2024, 6, 10, 8, 0), "diastolic_bp", Decimal("150")),
        ],
    )

    assert result == counts(created=2, panels=1)


def test_a_diastolic_above_its_own_systolic_rejects_both_rows_of_that_moment(owner):
    at = datetime(2024, 6, 10, 8, 0)
    rejected: list[Rejected] = []

    result = import_readings(
        owner,
        [
            Reading(at, "systolic_bp", Decimal("120")),
            Reading(at, "diastolic_bp", Decimal("150")),
        ],
        rejected=rejected,
    )

    assert result == counts(invalid=2)
    assert [item.metric for item in rejected] == ["systolic_bp", "diastolic_bp"]
    assert [item.kind for item in rejected] == [MISMATCH, MISMATCH]
    assert not Measurement.objects.filter(owner=owner).exists()


def test_a_diastolic_equal_to_its_own_systolic_rejects_both_rows_of_that_moment(owner):
    at = datetime(2024, 6, 10, 8, 0)
    rejected: list[Rejected] = []

    result = import_readings(
        owner,
        [
            Reading(at, "systolic_bp", Decimal("120")),
            Reading(at, "diastolic_bp", Decimal("120")),
        ],
        rejected=rejected,
    )

    assert result == counts(invalid=2)
    assert [item.kind for item in rejected] == [MISMATCH, MISMATCH]
    assert not Measurement.objects.filter(owner=owner).exists()


def test_the_rejected_pairs_keep_the_order_the_file_carries_them_in(owner):
    rejected: list[Rejected] = []
    moments = [datetime(2024, 6, day, 8, 0) for day in (12, 10, 11)]

    result = import_readings(
        owner,
        [
            Reading(at, metric, value)
            for at in moments
            for metric, value in (
                ("systolic_bp", Decimal("120")),
                ("diastolic_bp", Decimal("150")),
            )
        ],
        rejected=rejected,
    )

    assert result == counts(invalid=6)
    assert [(item.at.date(), item.metric) for item in rejected] == [
        (at.date(), metric) for at in moments for metric in ("systolic_bp", "diastolic_bp")
    ]


@pytest.mark.parametrize(
    ("metric", "value"),
    [
        ("average_weight_reported", "0.4"),
        ("average_weight_reported", "-0.4"),
        ("average_fat_mass", "1.2"),
    ],
)
def test_the_bookkeeping_columns_still_hold_the_change_they_report(owner, metric, value):
    result = import_readings(owner, [Reading(datetime(2024, 6, 10, 8, 0), metric, Decimal(value))])

    assert result == counts(created=1)
    assert Measurement.objects.get(owner=owner, metric=metric).value == Decimal(value)


def test_the_largest_plausible_value_still_imports(owner):
    result = import_readings(
        owner, [Reading(datetime(2024, 6, 10, 8, 0), "body_weight", Decimal("500"))]
    )

    assert result == counts(created=1)
    stored = Measurement.objects.get(owner=owner, metric="body_weight")
    assert stored.value == Decimal("500")


def test_a_value_that_rounds_inside_the_range_is_stored_as_the_rounded_value(owner):
    result = import_readings(
        owner, [Reading(datetime(2024, 6, 10, 8, 0), "body_weight", Decimal("499.9996"))]
    )

    assert result == counts(created=1)
    stored = Measurement.objects.get(owner=owner, metric="body_weight")
    assert stored.value == Decimal("500.000")


@pytest.mark.parametrize("cell", ["999999.9996", "999999.9995", "1000000"])
def test_a_value_that_rounds_to_ten_digits_never_reaches_the_column(owner, cell):
    rejected: list[Rejected] = []

    result = import_readings(
        owner,
        [Reading(datetime(2024, 6, 10, 8, 0), "body_weight", Decimal(cell))],
        rejected=rejected,
    )

    assert result == counts(invalid=1)
    assert not Measurement.objects.filter(owner=owner).exists()
    assert [item.kind for item in rejected] == [UNSTORABLE]


def test_a_row_holding_a_rejected_value_still_imports_its_other_metrics(owner, tmp_path):
    (tmp_path / "export.csv").write_text(
        report("10 juni 2024,08:00,12345678.9,85,70,,"), encoding="utf-8"
    )

    out = StringIO()
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=out)

    text = out.getvalue()
    assert "3 readings, 2 created, 0 skipped, 0 conflicts, 0 overwritten, 1 new panels" in text
    assert "1 invalid" in text
    assert "stopped at" not in text
    kept = {row.metric: row.value for row in Measurement.objects.filter(owner=owner)}
    assert kept == {"diastolic_bp": Decimal("85"), "pulse": Decimal("70"), "blood_pressure": None}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ""),
        (Decimal("NaN"), "NaN"),
        (Decimal("sNaN"), "sNaN"),
        (Decimal("Infinity"), "Infinity"),
        (Decimal("-Infinity"), "-Infinity"),
        (Decimal("1E+999999"), "1.000000E+999999"),
        (Decimal("999999.999"), "999999.999"),
        (Decimal("72.4"), "72.4"),
        (Decimal("0"), "0"),
    ],
)
def test_value_text_is_bounded_and_never_raises(value, expected):
    assert value_text(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        Decimal("1E+999999"),
        Decimal("-1E+999999"),
        Decimal("4.5359237E+999998"),
        Decimal("999999999.999999"),
        Decimal("1E-500"),
        Decimal("0.0004"),
        Decimal("12345678.9"),
        Decimal("NaN"),
        Decimal("sNaN"),
        Decimal("Infinity"),
    ],
)
def test_value_text_never_expands_a_value(value):
    assert len(value_text(value)) <= 17


@pytest.mark.parametrize("cell", ["Infinity", "NaN", "sNaN", "1E+999999"])
def test_a_pounds_export_that_cannot_convert_reports_the_row_and_keeps_the_rest(
    owner, tmp_path, cell
):
    (tmp_path / "export.csv").write_text(
        f"Datum,Tid,Vikt (lbs)\r\n04 juli 2024,10:31,{cell}\r\n"
        'Datum,Tid,Vikt (kg)\r\n05 juli 2024,10:31,"82,4"\r\n',
        encoding="utf-8",
    )

    out = StringIO()
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=out)

    text = out.getvalue()
    assert "stopped at" not in text
    assert "2 readings, 1 created" in text
    assert "1 invalid" in text
    rejected = [line for line in text.splitlines() if "outside the range" in line]
    assert len(rejected) == 1
    assert "body_weight" in rejected[0]
    assert len(rejected[0]) < 120
    assert Measurement.objects.get(owner=owner, metric="body_weight").value == Decimal("82.4")


def test_the_command_prints_an_impossible_value_without_expanding_it(owner, tmp_path):
    (tmp_path / "export.csv").write_text(weights("10 juni 2024,08:00,1E+999999"), encoding="utf-8")

    out = StringIO()
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=out)

    rejected = [line for line in out.getvalue().splitlines() if "outside the range" in line]
    assert len(rejected) == 1
    assert "1.000000E+999999" in rejected[0]
    assert len(rejected[0]) < 120
    assert not Measurement.objects.filter(owner=owner).exists()


@pytest.mark.parametrize(
    ("cell", "expected"),
    [("1E+1000000", "1.000000E+1000000"), ("-1E+1000000", "-1.000000E+1000000")],
)
def test_value_text_needs_no_arithmetic_context_for_an_extreme_value(cell, expected):
    assert value_text(Decimal(cell)) == expected


@pytest.mark.parametrize("cell", ["1E+1000000", "-1E+1000000"])
def test_a_finite_value_beyond_the_context_exponent_range_is_rejected(owner, cell):
    rejected: list[Rejected] = []

    result = import_readings(
        owner,
        [Reading(datetime(2024, 6, 10, 8, 0), "body_weight", Decimal(cell))],
        rejected=rejected,
    )

    assert result == counts(invalid=1)
    assert not Measurement.objects.filter(owner=owner).exists()
    assert [item.kind for item in rejected] == [UNSTORABLE]


def test_a_nan_payload_is_replaced_by_the_canonical_text():
    payload = "NaN" + "1" * 40

    assert value_text(Decimal(payload)) == "NaN"
    assert value_text(Decimal("-NaN7")) == "NaN"
    assert value_text(Decimal("sNaN42")) == "sNaN"
    assert value_text(Decimal("-Infinity")) == "-Infinity"


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("1E+1000000", "1.000000E+1000000"),
        ("-1E+1000000", "-1.000000E+1000000"),
        ("NaN" + "7" * 40, "NaN"),
        ("-NaN7", "NaN"),
        ("sNaN" + "7" * 40, "sNaN"),
    ],
)
def test_the_command_prints_an_extreme_cell_without_raising(owner, tmp_path, cell, expected):
    (tmp_path / "export.csv").write_text(weights(f"10 juni 2024,08:00,{cell}"), encoding="utf-8")

    out = StringIO()
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=out)

    rejected = [line for line in out.getvalue().splitlines() if "outside the range" in line]
    assert len(rejected) == 1
    assert f"body_weight: {expected} is outside the range this app stores" in rejected[0]
    assert len(rejected[0]) < 120
    assert "777777" not in rejected[0]


def test_overwrite_with_a_value_the_column_cannot_hold_keeps_the_stored_one(owner, tmp_path):
    path = tmp_path / "export.csv"
    path.write_text(weights("10 juni 2024,08:00,82.4"), encoding="utf-8")
    call_command("import_omron", str(path), "--owner", "alice", stdout=StringIO())

    path.write_text(weights("10 juni 2024,08:00,12345678.9"), encoding="utf-8")
    out = StringIO()
    call_command("import_omron", str(path), "--owner", "alice", "--overwrite", stdout=out)

    assert Measurement.objects.get(owner=owner, metric="body_weight").value == Decimal("82.4")
    assert "0 overwritten" in out.getvalue()
    assert "1 invalid" in out.getvalue()


def test_a_report_with_a_space_after_every_comma_still_parses(owner):
    text = "\n".join(
        [
            "Datum, Tid, Systoliskt tryck (mmHg), Diastoliskt tryck (mmHg), Puls (slag/min),"
            " Anmärkningar, Mätläge",
            "04 juli 2024, 10:31, 145, 81, 68, , AFib",
            "",
        ]
    )

    result = import_readings(owner, parse_text(text))

    assert result == counts(created=3, panels=1)
    assert Measurement.objects.get(owner=owner, metric="systolic_bp").value == Decimal("145")
    assert Measurement.objects.get(owner=owner, metric="blood_pressure").note == "AFib"


def test_command_imports_every_csv_in_a_directory(owner, tmp_path):
    (tmp_path / "a.csv").write_text(report("10 juni 2024,08:00,130,85,70,,"), encoding="utf-8")
    (tmp_path / "b.csv").write_text(report("11 juni 2024,08:00,131,86,71,,"), encoding="utf-8")
    (tmp_path / "notes.txt").write_text("ignored", encoding="utf-8")

    out = StringIO()
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=out)

    assert Measurement.objects.filter(owner=owner, metric="systolic_bp").count() == 2
    assert Measurement.objects.filter(owner=owner, metric="blood_pressure").count() == 2
    text = out.getvalue()
    assert (
        "a.csv: 3 readings, 3 created, 0 skipped, 0 conflicts, 0 overwritten, 1 new panels" in text
    )
    assert (
        "b.csv: 3 readings, 3 created, 0 skipped, 0 conflicts, 0 overwritten, 1 new panels" in text
    )
    assert "total: 2 files, 6 readings, 6 created" in text


def test_command_accepts_a_glob(owner, tmp_path):
    (tmp_path / "a.csv").write_text(report("10 juni 2024,08:00,130,85,70,,"), encoding="utf-8")
    (tmp_path / "b.csv").write_text(report("11 juni 2024,08:00,131,86,71,,"), encoding="utf-8")

    call_command("import_omron", str(tmp_path / "*.csv"), "--owner", "alice", stdout=StringIO())

    assert Measurement.objects.filter(owner=owner, metric="systolic_bp").count() == 2


def test_command_dry_run_writes_nothing(owner, tmp_path):
    (tmp_path / "export.csv").write_text(report("10 juni 2024,08:00,130,85,70,,"), encoding="utf-8")

    out = StringIO()
    call_command("import_omron", str(tmp_path), "--owner", "alice", "--dry-run", stdout=out)

    assert Measurement.objects.filter(owner=owner).count() == 0
    assert ImportRun.objects.filter(owner=owner).count() == 0
    assert (
        "export.csv: 3 readings, 3 created, 0 skipped, 0 conflicts, 0 overwritten, 1 new panels"
        in out.getvalue()
    )


def test_directory_dry_run_previews_exactly_what_the_import_then_does(owner, tmp_path):
    (tmp_path / "a.csv").write_text(
        report("03 juni 2024,08:00,130,85,70,,", "20 juni 2024,08:00,132,87,72,,"),
        encoding="utf-8",
    )
    (tmp_path / "b.csv").write_text(
        report("20 juni 2024,08:00,132,87,72,,", "25 juni 2024,08:00,134,89,74,,"),
        encoding="utf-8",
    )

    preview = StringIO()
    call_command("import_omron", str(tmp_path), "--owner", "alice", "--dry-run", stdout=preview)
    real = StringIO()
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=real)

    assert preview.getvalue().splitlines() == real.getvalue().splitlines()
    assert (
        "b.csv: 6 readings, 3 created, 3 skipped, 0 conflicts, 0 overwritten, 1 new panels"
        in real.getvalue()
    )
    assert "total: 2 files, 12 readings, 9 created, 3 skipped, 0 conflicts, 0 overwritten" in (
        real.getvalue()
    )
    assert Measurement.objects.filter(owner=owner).count() == 12


def test_directory_dry_run_rolls_back_the_owner_and_every_file(owner, tmp_path):
    (tmp_path / "a.csv").write_text(report("10 juni 2024,08:00,130,85,70,,"), encoding="utf-8")
    (tmp_path / "b.csv").write_text(report("11 juni 2024,08:00,131,86,71,,"), encoding="utf-8")

    call_command(
        "import_omron",
        str(tmp_path),
        "--owner",
        "carol",
        "--create-user",
        "--dry-run",
        stdout=StringIO(),
    )

    assert not get_user_model().objects.filter(username="carol").exists()
    assert not ImportRun.objects.exists()
    assert not Measurement.objects.exists()


def test_owners_are_separate(owner):
    other = get_user_model().objects.create_user(username="bob")
    import_readings(owner, parse_text(REPORT))
    import_readings(other, parse_text(REPORT))

    assert Measurement.objects.filter(owner=owner).count() == 4
    assert Measurement.objects.filter(owner=other).count() == 4


def test_api_requires_a_token(db):
    response = Client().get("/api/v1/measurements")
    assert response.status_code == 401


def test_api_returns_only_owned_rows(owner):
    other = get_user_model().objects.create_user(username="bob")
    import_readings(owner, parse_text(REPORT))
    import_readings(other, parse_text(REPORT))
    token = issue(owner, "test")

    response = Client().get(
        "/api/v1/measurements?level=all", headers={"authorization": f"Bearer {token}"}
    )

    assert response.status_code == 200
    rows = response.json()
    assert rows["count"] == 4
    assert {row["metric"] for row in rows["items"]} == {
        "blood_pressure",
        "systolic_bp",
        "diastolic_bp",
        "pulse",
    }


def test_command_names_the_earlier_import_and_points_at_replay(owner, tmp_path):
    (tmp_path / "export.csv").write_text(report("10 juni 2024,08:00,130,85,70,,"), encoding="utf-8")
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=StringIO())
    run = ImportRun.objects.get(owner=owner)

    out = StringIO()
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=out)

    text = out.getvalue()
    assert f"export.csv: already imported at {stamp(run.imported_at)}" in text
    assert "pass --replay to import it again without overwriting" in text
    assert "0 readings, 0 created, 0 skipped, 0 conflicts, 0 overwritten, 0 new panels" in text
    assert "total: 1 files, 0 readings, 0 created" in text
    assert ImportRun.objects.filter(owner=owner).count() == 1
    assert Measurement.objects.filter(owner=owner).count() == 4


def test_replay_imports_a_known_file_and_records_a_new_run(owner, tmp_path):
    (tmp_path / "export.csv").write_text(report("10 juni 2024,08:00,130,85,70,,"), encoding="utf-8")
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=StringIO())

    out = StringIO()
    call_command("import_omron", str(tmp_path), "--owner", "alice", "--replay", stdout=out)

    text = out.getvalue()
    assert "already imported" not in text
    assert (
        "export.csv: 3 readings, 0 created, 3 skipped, 0 conflicts, 0 overwritten, 0 new panels"
        in text
    )
    assert ImportRun.objects.filter(owner=owner).count() == 2
    assert Measurement.objects.filter(owner=owner).count() == 4


def test_replay_restores_readings_a_purge_removed_from_an_overlapping_window(owner, tmp_path):
    (tmp_path / "early.csv").write_text(
        report("03 juni 2024,08:00,130,85,70,,", "20 juni 2024,08:00,132,87,72,,"),
        encoding="utf-8",
    )
    (tmp_path / "late.csv").write_text(
        report("20 juni 2024,08:00,132,87,72,,", "25 juni 2024,08:00,134,89,74,,"),
        encoding="utf-8",
    )
    call_command("import_omron", str(tmp_path / "early.csv"), "--owner", "alice", stdout=StringIO())
    call_command("import_omron", str(tmp_path / "late.csv"), "--owner", "alice", stdout=StringIO())
    early = ImportRun.objects.get(file_name="early.csv")

    call_command("purge_import", "--id", str(early.pk), "--owner", "alice", stdout=StringIO())
    assert Measurement.objects.filter(owner=owner, metric="systolic_bp").count() == 1

    out = StringIO()
    call_command(
        "import_omron", str(tmp_path / "late.csv"), "--owner", "alice", "--replay", stdout=out
    )

    assert "already imported" not in out.getvalue()
    assert Measurement.objects.filter(owner=owner, metric="systolic_bp").count() == 2
    assert Measurement.objects.filter(owner=owner, metric="blood_pressure").count() == 2
    assert (
        Measurement.objects.filter(owner=owner, parent__isnull=True)
        .exclude(metric="blood_pressure")
        .count()
        == 0
    )
    assert ImportRun.objects.filter(file_name="late.csv").count() == 2


def test_replay_never_overwrites_a_stored_value(owner, tmp_path):
    (tmp_path / "original.csv").write_text(
        report("04 juli 2024,10:31,145,81,68,,"), encoding="utf-8"
    )
    (tmp_path / "later.csv").write_text(report("04 juli 2024,10:31,160,81,68,,"), encoding="utf-8")
    call_command(
        "import_omron", str(tmp_path / "original.csv"), "--owner", "alice", stdout=StringIO()
    )
    call_command(
        "import_omron",
        str(tmp_path / "later.csv"),
        "--owner",
        "alice",
        "--overwrite",
        stdout=StringIO(),
    )

    out = StringIO()
    call_command(
        "import_omron", str(tmp_path / "original.csv"), "--owner", "alice", "--replay", stdout=out
    )

    assert Measurement.objects.get(owner=owner, metric="systolic_bp").value == Decimal("160")
    assert (
        "original.csv: 3 readings, 0 created, 2 skipped, 1 conflicts, 0 overwritten, 0 new panels"
        in (out.getvalue())
    )
    assert "  2024-07-04 10:31 systolic_bp: stored 160, file 145\n" in out.getvalue()
    assert ImportRun.objects.filter(owner=owner).count() == 3


def test_command_prints_one_indented_line_per_conflict(owner, tmp_path):
    (tmp_path / "first.csv").write_text(report("04 juli 2024,10:31,145,81,68,,"), encoding="utf-8")
    (tmp_path / "second.csv").write_text(report("04 juli 2024,10:31,160,81,68,,"), encoding="utf-8")
    call_command("import_omron", str(tmp_path / "first.csv"), "--owner", "alice", stdout=StringIO())

    out = StringIO()
    call_command("import_omron", str(tmp_path / "second.csv"), "--owner", "alice", stdout=out)

    text = out.getvalue()
    assert "  2024-07-04 10:31 systolic_bp: stored 145, file 160\n" in text
    assert (
        "second.csv: 3 readings, 0 created, 2 skipped, 1 conflicts, 0 overwritten, 0 new panels"
        in text
    )
    assert "total: 1 files, 3 readings, 0 created, 2 skipped, 1 conflicts, 0 overwritten" in text
    assert Measurement.objects.get(owner=owner, metric="systolic_bp").value == Decimal("145")


def test_command_prints_a_line_for_each_row_of_a_rejected_pair(owner, tmp_path):
    (tmp_path / "export.csv").write_text(
        report("10 juni 2024,08:00,120,150,70,,"), encoding="utf-8"
    )

    out = StringIO()
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=out)

    text = out.getvalue()
    for metric, value in (("systolic_bp", "120"), ("diastolic_bp", "150")):
        assert (
            f"  2024-06-10 08:00 {metric}: {value} does not form a blood pressure reading "
            "together with the other row of that moment, so it was not imported\n"
        ) in text
    assert "3 readings, 1 created" in text
    assert "2 invalid" in text


def test_command_overwrite_reimports_a_checksum_duplicate(owner, tmp_path):
    (tmp_path / "export.csv").write_text(report("10 juni 2024,08:00,130,85,70,,"), encoding="utf-8")
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=StringIO())

    out = StringIO()
    call_command("import_omron", str(tmp_path), "--owner", "alice", "--overwrite", stdout=out)

    text = out.getvalue()
    assert "already imported" not in text
    assert "export.csv: 3 readings, 0 created, 3 skipped" in text
    assert ImportRun.objects.filter(owner=owner).count() == 2
    assert Measurement.objects.filter(owner=owner).count() == 4


def test_command_overwrite_keeps_a_panel_note_the_file_does_not_mention(owner, tmp_path):
    (tmp_path / "export.csv").write_text(
        report("04 juli 2024,10:31,145,81,68,,AFib"), encoding="utf-8"
    )
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=StringIO())

    (tmp_path / "export.csv").write_text(report("04 juli 2024,10:31,145,81,68,,"), encoding="utf-8")
    out = StringIO()
    call_command("import_omron", str(tmp_path), "--owner", "alice", "--overwrite", stdout=out)

    assert "0 overwritten" in out.getvalue()
    assert Measurement.objects.get(owner=owner, metric="blood_pressure").note == "AFib"
    assert Measurement.objects.get(owner=owner, metric="systolic_bp").note == "AFib"


def test_command_parse_failure_leaves_no_run_and_no_readings(owner, tmp_path):
    (tmp_path / "export.csv").write_bytes("not a report \u00e9".encode("latin-1"))

    with pytest.raises(UnicodeDecodeError):
        call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=StringIO())

    assert ImportRun.objects.filter(owner=owner).count() == 0
    assert Measurement.objects.filter(owner=owner).count() == 0


def test_a_decode_failure_later_in_a_batch_still_reports_earlier_files(owner, tmp_path):
    (tmp_path / "a.csv").write_text(report("03 juni 2024,08:00,130,85,70,,"), encoding="utf-8")
    (tmp_path / "b.csv").write_bytes("not a report é".encode("latin-1"))
    out = StringIO()

    with pytest.raises(UnicodeDecodeError):
        call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=out)

    assert "a.csv: 3 readings, 3 created" in out.getvalue()
    assert "stopped at b.csv" in out.getvalue()
    assert (
        "1 file imported before the error; 0 files already imported; 0 files not attempted"
        in out.getvalue()
    )
    assert Measurement.objects.filter(owner=owner).count() == 4


def test_a_failed_dry_run_says_nothing_was_written(owner, tmp_path):
    (tmp_path / "a.csv").write_text(report("03 juni 2024,08:00,130,85,70,,"), encoding="utf-8")
    (tmp_path / "b.csv").write_bytes("not a report é".encode("latin-1"))
    out = StringIO()

    with pytest.raises(UnicodeDecodeError) as raised:
        call_command("import_omron", str(tmp_path), "--owner", "alice", "--dry-run", stdout=out)

    assert "nothing was written" in out.getvalue()
    assert "was kept" not in str(raised.value)
    assert "was kept" not in out.getvalue()
    assert Measurement.objects.count() == 0
    assert ImportRun.objects.count() == 0


def test_a_checksum_skipped_file_is_not_counted_as_imported(owner, tmp_path):
    (tmp_path / "a.csv").write_text(report("03 juni 2024,08:00,130,85,70,,"), encoding="utf-8")
    (tmp_path / "b.csv").write_text(report("04 juni 2024,08:00,131,86,71,,"), encoding="utf-8")
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=StringIO())

    out = StringIO()

    (tmp_path / "c.csv").write_bytes("not a report é".encode("latin-1"))
    with pytest.raises(UnicodeDecodeError):
        call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=out)

    assert "0 files imported before the error; 2 files already imported; 0 files not attempted" in (
        out.getvalue()
    )
    assert "imported before the error was kept" not in out.getvalue()


def test_a_programmatic_call_cannot_combine_replay_and_overwrite(owner, tmp_path):
    (tmp_path / "a.csv").write_text(report("03 juni 2024,08:00,130,85,70,,"), encoding="utf-8")
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=StringIO())
    (tmp_path / "a.csv").write_text(report("03 juni 2024,08:00,160,85,70,,"), encoding="utf-8")
    before = Measurement.objects.get(owner=owner, metric="systolic_bp").value

    with pytest.raises(CommandError):
        call_command("import_omron", str(tmp_path), "--owner", "alice", replay=True, overwrite=True)

    assert Measurement.objects.get(owner=owner, metric="systolic_bp").value == before
    assert ImportRun.objects.filter(owner=owner).count() == 1


def test_command_reports_an_unrecognised_export(owner, tmp_path):
    header = "Datum,Tid,Ok\u00e4nd kolumn"
    (tmp_path / "export.csv").write_text(f"{header}\r\n04 juli 2024,10:31,7\r\n", encoding="utf-8")

    with pytest.raises(CommandError, match="export.csv: report has header rows"):
        call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=StringIO())

    assert Measurement.objects.filter(owner=owner).count() == 0


def test_a_failed_file_keeps_the_files_already_imported(owner, tmp_path):
    (tmp_path / "first.csv").write_text(report("10 juni 2024,08:00,130,85,70,,"), encoding="utf-8")
    header = "Datum,Tid,Ok\u00e4nd kolumn"
    (tmp_path / "second.csv").write_text(f"{header}\r\n04 juli 2024,10:31,7\r\n", encoding="utf-8")

    out = StringIO()
    with pytest.raises(CommandError) as failure:
        call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=out)

    text = out.getvalue()
    assert (
        "first.csv: 3 readings, 3 created, 0 skipped, 0 conflicts, 0 overwritten, 1 new panels"
        in text
    )
    assert "stopped at second.csv: report has header rows" in text
    assert (
        "1 file imported before the error; 0 files already imported; 0 files not attempted" in text
    )
    assert "second.csv: report has header rows" in str(failure.value)
    assert "1 file imported before the error was kept" in str(failure.value)
    assert Measurement.objects.filter(owner=owner, metric="systolic_bp").count() == 1


def test_replay_and_overwrite_are_refused_together(owner, tmp_path):
    (tmp_path / "export.csv").write_text(report("10 juni 2024,08:00,130,85,70,,"), encoding="utf-8")

    with pytest.raises(CommandError, match="--overwrite"):
        call_command(
            "import_omron",
            str(tmp_path),
            "--owner",
            "alice",
            "--replay",
            "--overwrite",
            stdout=StringIO(),
        )

    assert not Measurement.objects.filter(owner=owner).exists()
    assert not ImportRun.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_an_import_takes_the_write_lock_before_it_reads_the_ledger_checksum(tmp_path):
    owner = get_user_model().objects.create_user(username="alice")
    path = tmp_path / "export.csv"
    path.write_text(report("10 juni 2024,08:00,130,85,70,,"), encoding="utf-8")

    with CaptureQueriesContext(connection) as captured:
        import_report(owner, path)

    statements = [query["sql"].lstrip().upper() for query in captured.captured_queries]
    checksum_read = next(
        index for index, sql in enumerate(statements) if "CONTENT_SHA256" in sql and "SELECT" in sql
    )
    assert statements[0] == "BEGIN IMMEDIATE"
    assert checksum_read > 0
    assert not any(sql == "BEGIN" for sql in statements)
