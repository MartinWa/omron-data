from datetime import datetime
from decimal import Decimal
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from parsing.report import Reading
from records.importer import import_readings, import_report, local_zone
from records.management.commands.import_omron import stamp
from records.models import ImportRun, Measurement
from tests.test_import import report, window


@pytest.fixture
def owner(db):
    return get_user_model().objects.create_user(username="alice")


def write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


def test_successful_run_records_counts_and_span(owner, tmp_path):
    path = write(
        tmp_path / "export.csv",
        report(
            "10 juni 2024,08:00,130,85,70,,",
            "12 juni 2024,09:30,131,86,71,,",
        ),
    )

    result = import_report(owner, path)

    run = ImportRun.objects.get(owner=owner)
    assert result["run"] == run
    assert run.file_name == "export.csv"
    assert len(run.content_sha256) == 64
    assert (run.readings, run.created, run.skipped) == (6, 6, 0)
    assert (run.conflicts, run.overwritten, run.panels) == (0, 0, 2)
    local = local_zone()
    assert run.first_at.astimezone(local) == datetime(2024, 6, 10, 8, 0, tzinfo=local)
    assert run.last_at.astimezone(local) == datetime(2024, 6, 12, 9, 30, tzinfo=local)
    assert Measurement.objects.filter(owner=owner, import_run=run).count() == 8


def test_empty_file_records_a_run_without_a_span(owner, tmp_path):
    path = write(tmp_path / "empty.csv", "")

    result = import_report(owner, path)

    run = result["run"]
    assert (run.readings, run.created) == (0, 0)
    assert (run.first_at, run.last_at) == (None, None)


def test_identical_file_is_short_circuited(owner, tmp_path):
    path = write(tmp_path / "export.csv", report("10 juni 2024,08:00,130,85,70,,"))
    first = import_report(owner, path)

    second = import_report(owner, path)

    assert second["already_imported"] == first["run"].imported_at
    assert second["readings"] == 0
    assert second["run"] is None
    assert second["created"] == second["skipped"] == second["panels"] == 0
    assert ImportRun.objects.filter(owner=owner).count() == 1
    assert Measurement.objects.filter(owner=owner).count() == 4


def test_overwrite_records_a_second_run(owner, tmp_path):
    path = write(tmp_path / "export.csv", report("10 juni 2024,08:00,130,85,70,,"))
    import_report(owner, path)

    result = import_report(owner, path, overwrite=True)

    assert result["already_imported"] is None
    assert result["created"] == 0
    assert result["skipped"] == 3
    assert result["panels"] == 0
    assert ImportRun.objects.filter(owner=owner).count() == 2
    assert Measurement.objects.filter(owner=owner).count() == 4


def test_replay_records_a_second_run_without_overwriting(owner, tmp_path):
    path = write(tmp_path / "export.csv", report("10 juni 2024,08:00,130,85,70,,"))
    import_report(owner, path)

    result = import_report(owner, path, replay=True)

    assert result["already_imported"] is None
    assert (result["created"], result["skipped"], result["panels"]) == (0, 3, 0)
    assert result["run"] == ImportRun.objects.filter(owner=owner).latest("imported_at")
    assert ImportRun.objects.filter(owner=owner).count() == 2
    assert Measurement.objects.filter(owner=owner).count() == 4


@override_settings(OMRON_TIME_ZONE="Europe/Stockholm")
def test_a_run_that_rejected_every_reading_does_not_hide_the_file_from_the_fixed_zone(
    owner, tmp_path
):
    (tmp_path / "export.csv").write_text(report("29 mars 2026,02:30,130,85,70,,"), encoding="utf-8")

    first = StringIO()
    call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=first)

    assert "export.csv: 3 readings, 0 created" in first.getvalue()
    assert "check OMRON_TIME_ZONE if the zone is wrong" in first.getvalue()
    assert "1 invalid" in first.getvalue()
    assert not Measurement.objects.filter(owner=owner).exists()

    fixed = StringIO()
    with override_settings(OMRON_TIME_ZONE="UTC"):
        call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=fixed)

    assert "already imported" not in fixed.getvalue()
    assert "export.csv: 3 readings, 3 created, 0 skipped" in fixed.getvalue()
    assert Measurement.objects.filter(owner=owner, metric="systolic_bp").count() == 1
    assert Measurement.objects.filter(owner=owner, metric="blood_pressure").count() == 1
    assert ImportRun.objects.filter(owner=owner).count() == 2

    again = StringIO()
    with override_settings(OMRON_TIME_ZONE="UTC"):
        call_command("import_omron", str(tmp_path), "--owner", "alice", stdout=again)

    assert "already imported at" in again.getvalue()
    assert ImportRun.objects.filter(owner=owner).count() == 2


@override_settings(OMRON_TIME_ZONE="Europe/Stockholm")
def test_a_partially_imported_file_is_not_imported_again_after_a_zone_correction(owner, tmp_path):
    path = write(
        tmp_path / "export.csv",
        report("10 juni 2024,08:00,130,85,70,,", "29 mars 2026,02:30,131,86,71,,"),
    )

    first = import_report(owner, path)

    assert (first["created"], first["invalid"], first["panels"]) == (3, 1, 1)
    assert Measurement.objects.filter(owner=owner, metric="systolic_bp").count() == 1

    with override_settings(OMRON_TIME_ZONE="UTC"):
        second = import_report(owner, path)

    assert second["already_imported"] == first["run"].imported_at
    assert second["run"] is None
    assert Measurement.objects.filter(owner=owner, metric="systolic_bp").count() == 1
    assert Measurement.objects.filter(owner=owner).count() == 4
    assert ImportRun.objects.filter(owner=owner).count() == 1


@override_settings(OMRON_TIME_ZONE="Europe/Stockholm")
def test_purging_a_partial_run_and_importing_again_recovers_the_whole_file(owner, tmp_path):
    path = write(
        tmp_path / "export.csv",
        report("10 juni 2024,08:00,130,85,70,,", "29 mars 2026,02:30,131,86,71,,"),
    )
    first = import_report(owner, path)

    call_command(
        "purge_import", "--id", str(first["run"].pk), "--owner", "alice", stdout=StringIO()
    )
    assert not Measurement.objects.filter(owner=owner).exists()

    with override_settings(OMRON_TIME_ZONE="UTC"):
        second = import_report(owner, path)

    assert second["already_imported"] is None
    assert (second["created"], second["invalid"]) == (6, 0)
    assert Measurement.objects.filter(owner=owner, metric="systolic_bp").count() == 2
    assert Measurement.objects.filter(owner=owner, metric="blood_pressure").count() == 2


@override_settings(OMRON_TIME_ZONE="Europe/Stockholm")
def test_purging_the_creating_run_leaves_the_file_closed_until_it_is_replayed(owner, tmp_path):
    path = write(
        tmp_path / "export.csv",
        report("10 juni 2024,08:00,130,85,70,,", "29 mars 2026,02:30,131,86,71,,"),
    )
    first = import_report(owner, path)
    assert (first["created"], first["invalid"]) == (3, 1)
    replayed = import_report(owner, path, replay=True)
    assert (replayed["created"], replayed["panels"], replayed["skipped"]) == (0, 0, 3)

    call_command(
        "purge_import", "--id", str(first["run"].pk), "--owner", "alice", stdout=StringIO()
    )
    assert not Measurement.objects.filter(owner=owner).exists()

    with override_settings(OMRON_TIME_ZONE="UTC"):
        refused = import_report(owner, path)

    assert refused["already_imported"] == replayed["run"].imported_at
    assert refused["run"] is None
    assert not Measurement.objects.filter(owner=owner).exists()

    with override_settings(OMRON_TIME_ZONE="UTC"):
        recovered = import_report(owner, path, replay=True)

    assert recovered["already_imported"] is None
    assert (recovered["created"], recovered["invalid"], recovered["panels"]) == (6, 0, 2)
    assert Measurement.objects.filter(owner=owner).count() == 8
    assert Measurement.objects.filter(owner=owner, metric="systolic_bp").count() == 2
    assert Measurement.objects.filter(owner=owner, metric="blood_pressure").count() == 2


@override_settings(OMRON_TIME_ZONE="Europe/Stockholm")
def test_a_replay_in_the_wrong_zone_cannot_reopen_a_half_imported_file(owner, tmp_path):
    path = write(
        tmp_path / "export.csv",
        report("10 juni 2024,08:00,130,85,70,,", "29 mars 2026,02:30,131,86,71,,"),
    )
    first = import_report(owner, path)
    assert (first["created"], first["invalid"]) == (3, 1)

    replayed = import_report(owner, path, replay=True)
    assert (replayed["created"], replayed["panels"], replayed["skipped"]) == (0, 0, 3)
    assert replayed["invalid"] == 1
    assert Measurement.objects.filter(owner=owner).count() == 4

    with override_settings(OMRON_TIME_ZONE="UTC"):
        second = import_report(owner, path)

    assert second["already_imported"] == replayed["run"].imported_at
    assert second["run"] is None
    assert Measurement.objects.filter(owner=owner, metric="systolic_bp").count() == 1
    assert Measurement.objects.filter(owner=owner).count() == 4
    assert ImportRun.objects.filter(owner=owner).count() == 2


@override_settings(OMRON_TIME_ZONE="Europe/Stockholm")
def test_an_all_rejected_file_is_retried_on_every_attempt(owner, tmp_path):
    path = write(tmp_path / "export.csv", report("29 mars 2026,02:30,130,85,70,,"))

    for _ in range(2):
        result = import_report(owner, path)

        assert result["already_imported"] is None
        assert (result["created"], result["invalid"]) == (0, 1)
        assert result["run"] is not None

    assert ImportRun.objects.filter(owner=owner).count() == 2
    assert not Measurement.objects.filter(owner=owner).exists()


def test_a_file_with_one_permanently_bad_row_is_not_parsed_again(owner, tmp_path):
    path = write(
        tmp_path / "export.csv",
        report("10 juni 2024,08:00,130,85,70,,", "10 juni 2024,09:00,12345678.9,85,70,,"),
    )
    first = import_report(owner, path)
    assert (first["created"], first["panels"], first["invalid"]) == (5, 2, 1)

    second = import_report(owner, path)

    assert second["already_imported"] == first["run"].imported_at
    assert second["run"] is None
    assert ImportRun.objects.filter(owner=owner).count() == 1
    assert Measurement.objects.filter(owner=owner).count() == 7


def test_import_readings_stamps_only_the_rows_it_creates(owner):
    import_readings(owner, window("10 juni 2024,08:00,130,85,70,,"))
    run = ImportRun.objects.create(owner=owner, file_name="later.csv", content_sha256="0" * 64)

    import_readings(
        owner, window("10 juni 2024,08:00,130,85,70,,", "11 juni 2024,08:00,130,85,70,,"), run=run
    )

    assert Measurement.objects.filter(owner=owner, import_run__isnull=True).count() == 4
    assert set(Measurement.objects.filter(import_run=run).values_list("metric", flat=True)) == {
        "systolic_bp",
        "diastolic_bp",
        "pulse",
        "blood_pressure",
    }


def test_purge_removes_only_that_runs_rows(owner):
    early = window(
        "03 juni 2024,08:00,130,85,70,,",
        "20 juni 2024,08:00,132,87,72,,",
    )
    late = window(
        "20 juni 2024,08:00,132,87,72,,",
        "25 juni 2024,08:00,134,89,74,,",
    )
    first = ImportRun.objects.create(owner=owner, file_name="early.csv", content_sha256="1" * 64)
    second = ImportRun.objects.create(owner=owner, file_name="late.csv", content_sha256="2" * 64)
    import_readings(owner, early, run=first)
    import_readings(owner, late, run=second)
    kept = set(Measurement.objects.filter(import_run=second).values_list("pk", flat=True))
    assert len(kept) == 4

    out = StringIO()
    call_command("purge_import", "--id", str(first.pk), "--owner", "alice", stdout=out)

    assert f"run {first.pk} (early.csv): deleted 8 measurements" in out.getvalue()
    assert not ImportRun.objects.filter(pk=first.pk).exists()
    assert set(Measurement.objects.filter(owner=owner).values_list("pk", flat=True)) == kept
    assert Measurement.objects.filter(owner=owner, metric="blood_pressure").count() == 1


def test_purge_keeps_a_later_runs_component_of_an_earlier_panel(owner):
    first = ImportRun.objects.create(owner=owner, file_name="partial.csv", content_sha256="1" * 64)
    second = ImportRun.objects.create(
        owner=owner, file_name="complete.csv", content_sha256="2" * 64
    )
    import_readings(owner, window("10 juni 2024,08:00,130,85,,,"), run=first)
    import_readings(owner, window("10 juni 2024,08:00,130,85,70,,"), run=second)

    call_command("purge_import", "--id", str(first.pk), "--owner", "alice", stdout=StringIO())

    pulse = Measurement.objects.get(import_run=second, metric="pulse")
    assert pulse.parent_id is None
    assert Measurement.objects.filter(owner=owner).count() == 1


def test_purge_dry_run_removes_nothing(owner):
    run = ImportRun.objects.create(owner=owner, file_name="early.csv", content_sha256="1" * 64)
    import_readings(owner, window("03 juni 2024,08:00,130,85,70,,"), run=run)
    out = StringIO()

    call_command("purge_import", "--id", str(run.pk), "--owner", "alice", "--dry-run", stdout=out)

    assert "would delete 4 measurements" in out.getvalue()
    assert Measurement.objects.filter(owner=owner).count() == 4
    assert ImportRun.objects.filter(pk=run.pk).exists()


def test_purge_refuses_an_unknown_run(owner):
    with pytest.raises(CommandError, match="unknown import run: 999"):
        call_command("purge_import", "--id", "999", "--owner", "alice", stdout=StringIO())


def test_purge_refuses_another_owners_run(owner):
    get_user_model().objects.create_user(username="bob")
    run = ImportRun.objects.create(owner=owner, file_name="early.csv", content_sha256="1" * 64)

    with pytest.raises(CommandError, match="belongs to alice, not bob"):
        call_command("purge_import", "--id", str(run.pk), "--owner", "bob", stdout=StringIO())

    assert ImportRun.objects.filter(pk=run.pk).exists()


def test_coverage_reports_a_gap_longer_than_a_week(owner):
    import_readings(
        owner,
        [
            Reading(datetime(2024, 6, 10, 8, 0), "body_weight", Decimal("137.25")),
            Reading(datetime(2024, 6, 11, 8, 0), "body_weight", Decimal("138.5")),
            Reading(datetime(2024, 6, 30, 8, 0), "body_weight", Decimal("139.75")),
        ],
    )
    out = StringIO()

    call_command("coverage", "--owner", "alice", stdout=out)

    text = out.getvalue()
    assert "body_weight" in text
    assert "2024-06-10 08:00  2024-06-30 08:00" in text
    assert "gap 2024-06-11 08:00 -> 2024-06-30 08:00 (19d 0h)" in text
    assert text.count("  gap ") == 1
    assert "137" not in text
    assert "139" not in text


def test_coverage_finds_no_gap_between_consecutive_days(owner):
    import_readings(
        owner,
        [
            Reading(datetime(2024, 6, 10, 8, 0), "body_weight", Decimal("70")),
            Reading(datetime(2024, 6, 11, 8, 0), "body_weight", Decimal("71")),
        ],
    )
    out = StringIO()

    call_command("coverage", "--owner", "alice", stdout=out)

    text = out.getvalue()
    assert "  gap " not in text
    assert "body_weight" in text
    assert "2024-06-10 08:00" in text
    assert "2024-06-11 08:00" in text


def test_coverage_refuses_an_unknown_owner(db):
    with pytest.raises(CommandError, match="unknown owner: nobody"):
        call_command("coverage", "--owner", "nobody", stdout=StringIO())


def test_stamp_shows_local_time():
    assert stamp(datetime(2024, 6, 10, 8, 0, tzinfo=local_zone())) == "2024-06-10 08:00"
