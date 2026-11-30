import logging
import os
import sqlite3
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path

from django.db import OperationalError, connections
from django.db.backends.signals import connection_created
from django.db.migrations.executor import MigrationExecutor

logger = logging.getLogger("django")

_PROBE_ALIAS = "_omron_probe"
_PROBE_TIMEOUT_SECONDS = 1.0
WRITE_PROOF_SECONDS = 20.0

_clock = time.monotonic
_write_proof_lock = threading.Lock()
_write_proof_checks: dict[str, float] = {}


def apply_pragmas(cursor):
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")


def configure_sqlite(sender, connection, **kwargs):
    if connection.vendor != "sqlite" or connection.alias == _PROBE_ALIAS:
        return
    if connection.settings_dict.get("NAME") in (None, "", ":memory:"):
        return
    with connection.cursor() as cursor:
        apply_pragmas(cursor)


def connect(dispatch_uid="records.configure_sqlite"):
    connection_created.connect(configure_sqlite, dispatch_uid=dispatch_uid)


def probe_writable(directory) -> None:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=".write-probe-", dir=directory)
    os.close(handle)
    Path(name).unlink()


def _sqlite_probe_uri(database) -> str | None:
    if database.is_in_memory_db():
        return None
    return Path(database.settings_dict["NAME"]).absolute().as_uri() + "?mode=rw"


@contextmanager
def _probe_connection(database):
    uri = _sqlite_probe_uri(database) if database.vendor == "sqlite" else None
    if uri is None:
        yield database
        return
    with closing(database.copy(alias=_PROBE_ALIAS)) as probe:
        probe.settings_dict["NAME"] = uri
        probe.settings_dict["OPTIONS"]["timeout"] = _PROBE_TIMEOUT_SECONDS
        connections[probe.alias] = probe
        try:
            yield probe
        finally:
            del connections[probe.alias]


def _is_lock_contention(error) -> bool:
    code = getattr(error.__cause__, "sqlite_errorcode", 0)
    return code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


class DatabaseDowngrade(Exception):
    pass


def _unknown_applied_migrations(executor) -> list[str]:
    known = set(executor.loader.disk_migrations)
    return sorted(
        f"{app_label}.{name}"
        for app_label, name in executor.loader.applied_migrations
        if (app_label, name) not in known
    )


def _check_sqlite_write_access(probe) -> bool:
    with probe.cursor() as cursor:
        try:
            cursor.execute("BEGIN IMMEDIATE")
        except OperationalError as error:
            if not _is_lock_contention(error):
                raise
            logger.info("The SQLite write lock is held elsewhere; write access was not checked.")
            return False
        try:
            cursor.execute("PRAGMA user_version")
            version = cursor.fetchone()[0]
            cursor.execute(f"PRAGMA user_version={version}")
        finally:
            cursor.execute("ROLLBACK")
    return True


def _write_proof_key(database) -> str:
    return f"{database.alias}:{database.settings_dict.get('NAME')}"


def _write_proof_is_fresh(key: str) -> bool:
    with _write_proof_lock:
        checked = _write_proof_checks.get(key)
    return checked is not None and _clock() - checked < WRITE_PROOF_SECONDS


def _remember_write_proof(key: str) -> None:
    with _write_proof_lock:
        _write_proof_checks[key] = _clock()


def forget_write_proof() -> None:
    with _write_proof_lock:
        _write_proof_checks.clear()


def probe_database(database) -> list[str]:
    with _probe_connection(database) as probe:
        with probe.cursor() as cursor:
            cursor.execute("SELECT 1")
        executor = MigrationExecutor(probe)
        unknown = _unknown_applied_migrations(executor)
        if unknown:
            raise DatabaseDowngrade(
                "the database records migration(s) this image does not have "
                f"({', '.join(unknown[:5])}); run a newer image"
            )
        executor.loader.check_consistent_history(probe)
        pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
        if probe.alias == _PROBE_ALIAS and not pending:
            key = _write_proof_key(database)
            if not _write_proof_is_fresh(key) and _check_sqlite_write_access(probe):
                _remember_write_proof(key)
        return [f"{migration.app_label}.{migration.name}" for migration, _ in pending]
