import sqlite3
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, OperationalError
from django.test import Client

from records.limits import MAX_REQUEST_BODY_BYTES
from records.models import ImportRun, Measurement
from records.routers import imports as import_router
from tests.test_import import report

BASE = "/api/v1"
NEW_CSV = report("05 augusti 2024,08:00,140,90,75,,")
BOB_CSV = report("06 augusti 2024,08:00,141,91,76,,")


def upload(client, text, name="omron.csv", path=""):
    return client.post(
        BASE + "/imports" + path,
        {"csv_file": SimpleUploadedFile(name, text.encode(), content_type="text/csv")},
    )


def assert_error(response, status, code):
    assert response.status_code == status, response.content[:300]
    body = response.json()
    assert body["error"]["code"] == code
    return body


def test_import_stores_the_file_for_the_token_owner(auth, alice):
    before = Measurement.objects.filter(owner=alice).count()

    response = upload(auth, NEW_CSV)

    assert response.status_code == 200, response.content[:300]
    body = response.json()
    assert body["contract_version"]
    assert body["generated_at"].endswith("Z")
    assert body["file_name"] == "omron.csv"
    assert body["readings"] == 3
    assert body["created"] == 3
    assert body["panels"] == 1
    assert body["skipped"] == 0
    assert body["conflicts"] == 0
    assert body["invalid"] == 0
    assert body["already_imported"] is None
    assert response["Cache-Control"] == "no-store"
    assert Measurement.objects.filter(owner=alice).count() == before + 4
    assert ImportRun.objects.filter(owner=alice, file_name="omron.csv").exists()


def test_import_reports_a_file_it_already_stored(auth, alice):
    upload(auth, NEW_CSV)
    before = Measurement.objects.filter(owner=alice).count()
    runs = ImportRun.objects.filter(owner=alice).count()

    body = upload(auth, NEW_CSV).json()

    assert body["created"] == 0
    assert body["readings"] == 3
    assert body["already_imported"].endswith("Z")
    assert Measurement.objects.filter(owner=alice).count() == before
    assert ImportRun.objects.filter(owner=alice).count() == runs


def test_import_is_scoped_to_the_token_owner(bob_auth, alice, bob):
    assert upload(bob_auth, BOB_CSV).status_code == 200

    assert Measurement.objects.filter(owner=bob, at__month=8).exists()
    assert not Measurement.objects.filter(owner=alice, at__month=8).exists()


def test_import_rejects_unreadable_files(auth, alice):
    before = Measurement.objects.filter(owner=alice).count()

    empty = assert_error(upload(auth, ""), 422, "validation_error")
    assert empty["error"]["message"] == "CSV export contains no importable rows"
    assert_error(upload(auth, "Datum,Nope\n2026-01-05,1\n"), 422, "validation_error")
    long_field = report(f'05 augusti 2024,08:00,140,90,75,"{"x" * 200000}",')
    too_long = assert_error(upload(auth, long_field), 422, "validation_error")
    assert (
        too_long["error"]["message"] == "That file does not look like an OMRON connect CSV export."
    )
    unreadable = auth.post(
        BASE + "/imports",
        {"csv_file": SimpleUploadedFile("omron.csv", b"\xff\xfe\x00bad", content_type="text/csv")},
    )
    body = assert_error(unreadable, 422, "validation_error")
    assert body["error"]["message"] == "The file is not UTF-8 text."
    assert Measurement.objects.filter(owner=alice).count() == before


def test_import_requires_a_token():
    assert_error(upload(Client(), NEW_CSV), 401, "invalid_credentials")

    anonymous = Client().generic(
        "POST", BASE + "/imports", data=b"junk", content_type="multipart/form-data"
    )
    assert_error(anonymous, 401, "invalid_credentials")


def test_import_guards(auth):
    for method in (auth.put, auth.patch, auth.delete):
        assert_error(method(BASE + "/imports"), 405, "method_not_allowed")
    assert_error(auth.post(BASE + "/summary"), 405, "method_not_allowed")

    as_json = auth.generic("POST", BASE + "/imports", data=b"{}", content_type="application/json")
    assert_error(as_json, 415, "unsupported_media_type")

    oversized = auth.generic(
        "POST",
        BASE + "/imports",
        data=b"x",
        content_type="multipart/form-data; boundary=x",
        CONTENT_LENGTH=str(MAX_REQUEST_BODY_BYTES + 1),
    )
    assert_error(oversized, 413, "payload_too_large")


def test_import_appears_in_the_schema(auth):
    paths = auth.get(BASE + "/openapi.json").json()["paths"]

    assert "post" in paths["/api/v1/imports"]
    assert "multipart/form-data" in paths["/api/v1/imports"]["post"]["requestBody"]["content"]


def test_import_works_without_a_csrf_token(alice):
    client = Client(enforce_csrf_checks=True)
    client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {alice.token}"

    assert upload(client, NEW_CSV).status_code == 200


def test_import_rejects_unknown_query_parameters(auth, alice):
    before = Measurement.objects.filter(owner=alice).count()

    assert_error(upload(auth, NEW_CSV, path="?dry_run=true"), 422, "validation_error")
    assert Measurement.objects.filter(owner=alice).count() == before


def test_import_needs_the_file_part(auth):
    assert_error(auth.post(BASE + "/imports", {}), 422, "validation_error")
    assert_error(auth.post(BASE + "/imports", {"csv_file": NEW_CSV}), 422, "validation_error")


def test_import_refuses_a_file_over_the_upload_limit(auth, monkeypatch):
    monkeypatch.setattr(import_router, "MAX_UPLOAD_BYTES", 10)

    body = assert_error(upload(auth, NEW_CSV), 413, "payload_too_large")

    assert body["error"]["message"] == "The file exceeds 10 MB"


def test_import_reports_a_malformed_multipart_body_as_a_bad_request(auth):
    response = auth.generic(
        "POST", BASE + "/imports", data=b"junk", content_type="multipart/form-data"
    )

    assert_error(response, 400, "bad_request")


def test_import_reports_an_oversized_form_field_as_payload_too_large(auth):
    response = auth.post(BASE + "/imports", {"csv_file": "x" * (3 * 1024 * 1024)})

    assert_error(response, 413, "payload_too_large")


def test_import_reports_a_concurrent_import_as_a_conflict(auth):
    with mock.patch(
        "records.routers.imports.import_report",
        side_effect=IntegrityError("UNIQUE constraint failed"),
    ):
        body = assert_error(upload(auth, NEW_CSV), 409, "conflict")

    assert "retry" in body["error"]["message"].lower()


def locked_error(error_code=None):
    cause = sqlite3.OperationalError("database is locked")
    if error_code is not None:
        cause.sqlite_errorcode = error_code
    error = OperationalError("database is locked")
    error.__cause__ = cause
    return error


def test_import_reports_a_lock_wait_as_a_conflict(auth):
    with mock.patch(
        "records.routers.imports.import_report", side_effect=locked_error(sqlite3.SQLITE_BUSY)
    ):
        assert_error(upload(auth, NEW_CSV), 409, "conflict")


def test_import_reports_another_database_error_as_internal(auth):
    with mock.patch("records.routers.imports.import_report", side_effect=locked_error()):
        assert_error(upload(auth, NEW_CSV), 500, "internal_error")


def test_import_leaves_no_staged_file_behind(auth, monkeypatch, tmp_path):
    from records import pending

    monkeypatch.setattr(pending, "pending_base", lambda: tmp_path)
    upload(auth, NEW_CSV)

    assert not list(pending.pending_root().glob("*/omron.csv"))
