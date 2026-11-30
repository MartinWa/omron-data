import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

import pytest
from django.db import connection

from records.db import (
    WRITE_PROOF_SECONDS,
    DatabaseDowngrade,
    apply_pragmas,
    forget_write_proof,
    probe_database,
    probe_writable,
)


@pytest.fixture(autouse=True)
def uncached_write_proof():
    forget_write_proof()
    yield
    forget_write_proof()


@pytest.fixture
def write_checks(monkeypatch):
    checks = []

    def proven(probe):
        checks.append(probe)
        return True

    monkeypatch.setattr("records.db._check_sqlite_write_access", proven)
    return checks


@pytest.fixture
def file_database(transactional_db, tmp_path):
    path = tmp_path / "readiness.sqlite3"
    connection.ensure_connection()
    with closing(sqlite3.connect(path)) as destination:
        connection.connection.backup(destination)
    database = connection.copy()
    database.settings_dict["NAME"] = str(path)
    return database


def probing_names(monkeypatch):
    names = []
    create = tempfile.mkstemp

    def spy(*arguments, **options):
        handle, name = create(*arguments, **options)
        assert Path(name).is_file()
        names.append(Path(name))
        return handle, name

    monkeypatch.setattr("records.db.tempfile.mkstemp", spy)
    return names


def test_a_file_database_switches_to_write_ahead_logging(tmp_path):
    with sqlite3.connect(tmp_path / "synthetic.sqlite3") as raw:
        apply_pragmas(raw.cursor())
        journal = raw.execute("PRAGMA journal_mode").fetchone()[0]
        synchronous = raw.execute("PRAGMA synchronous").fetchone()[0]

    assert journal.lower() == "wal"
    assert synchronous == 1


@pytest.mark.django_db
def test_the_connection_waits_for_a_concurrent_import_instead_of_failing():
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA busy_timeout")
        assert cursor.fetchone()[0] == 20000


@pytest.mark.django_db
def test_an_in_memory_database_is_left_alone():
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA journal_mode")
        assert cursor.fetchone()[0].lower() == "memory"


def test_the_write_probe_creates_a_probe_file_and_removes_it(tmp_path, monkeypatch):
    names = probing_names(monkeypatch)

    probe_writable(tmp_path / "data")

    assert len(names) == 1, "the probe must create a file to prove the directory writable"
    assert not names[0].exists(), "the probe must remove the file it created"


def test_two_write_probes_in_one_directory_use_different_files(tmp_path, monkeypatch):
    directory = tmp_path / "data"
    names = probing_names(monkeypatch)

    probe_writable(directory)
    probe_writable(directory)

    assert len(names) == 2
    assert names[0] != names[1], "two probes must not reuse one name"
    assert list(directory.iterdir()) == []


def test_two_quick_probes_take_the_write_lock_once(file_database, write_checks):
    probe_database(file_database)
    probe_database(file_database)

    assert len(write_checks) == 1


def test_a_stale_write_proof_is_taken_again(file_database, write_checks, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("records.db._clock", lambda: now[0])

    probe_database(file_database)
    probe_database(file_database)
    now[0] += WRITE_PROOF_SECONDS + 1.0
    probe_database(file_database)

    assert len(write_checks) == 2


def test_forgetting_the_write_proof_takes_the_lock_again(file_database, write_checks):
    probe_database(file_database)
    forget_write_proof()
    probe_database(file_database)

    assert len(write_checks) == 2


def test_a_contended_write_check_is_not_remembered_as_a_proof(file_database, monkeypatch):
    checks = []

    def contended(probe):
        checks.append(probe)
        return False

    monkeypatch.setattr("records.db._check_sqlite_write_access", contended)

    probe_database(file_database)
    probe_database(file_database)

    assert len(checks) == 2, "a check that never got the lock proved nothing to remember"


@pytest.fixture
def newer_database(file_database):
    with sqlite3.connect(file_database.settings_dict["NAME"]) as raw:
        raw.execute(
            "INSERT INTO django_migrations (app, name, applied) "
            "VALUES ('records', '9999_later', '2026-01-01 00:00:00')"
        )
    return file_database


def test_a_database_a_newer_release_migrated_is_a_downgrade(newer_database):
    with pytest.raises(DatabaseDowngrade, match="records.9999_later"):
        probe_database(newer_database)


def test_an_ordinary_database_is_not_a_downgrade(file_database):
    assert probe_database(file_database) == []


def test_an_image_ahead_of_the_database_is_not_a_downgrade(transactional_db, tmp_path):
    path = tmp_path / "empty.sqlite3"
    path.touch()
    database = connection.copy()
    database.settings_dict["NAME"] = str(path)

    assert probe_database(database)
