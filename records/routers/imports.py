from django.db import IntegrityError, OperationalError
from ninja import File, Router, UploadedFile

from parsing.report import UnknownReportError, parse_text

from .. import pending
from ..contract import ApiError, envelope
from ..db import is_lock_contention
from ..importer import REPORTED, import_report
from ..limits import MAX_UPLOAD_BYTES, MAX_UPLOAD_MEGABYTES
from ..params import LIMIT_QUERY, NO_VALUE, OFFSET_QUERY, IntParam, NoQuery, validate_pagination
from ..queries import imports_data, optional_timestamp
from ..schemas import ImportResultOut, ImportsOut

CONFLICT_MESSAGE = "Another import landed at the same time; retry to merge the file."
UNREADABLE_MESSAGE = "That file does not look like an OMRON connect CSV export."
NO_ROWS_MESSAGE = "CSV export contains no importable rows"
STORE_FAILED_MESSAGE = "The upload could not be stored. Try again."

router = Router()


@router.get("/imports", response=ImportsOut, tags=["imports"], summary="Import run history")
def imports(
    request,
    limit: IntParam = LIMIT_QUERY,
    offset: IntParam = OFFSET_QUERY,
):
    validate_pagination(limit, offset)
    page = imports_data(request.auth, limit=limit, offset=offset, request=request)
    return {**envelope(), **page}


@router.post(
    "/imports",
    response=ImportResultOut,
    tags=["imports"],
    summary="Import an OMRON connect CSV export",
)
def import_csv(
    request,
    csv_file: UploadedFile = File(...),
    query: NoQuery = NO_VALUE,
):
    if csv_file.size > MAX_UPLOAD_BYTES:
        raise ApiError(413, "payload_too_large", f"The file exceeds {MAX_UPLOAD_MEGABYTES} MB")

    content = csv_file.read()
    try:
        readings = parse_text(content.decode("utf-8-sig"))
    except UnicodeDecodeError:
        raise ApiError(422, "validation_error", "The file is not UTF-8 text.") from None
    except UnknownReportError as exc:
        raise ApiError(422, "validation_error", UNREADABLE_MESSAGE) from exc
    if not readings:
        raise ApiError(422, "validation_error", NO_ROWS_MESSAGE)

    import_id = pending.new_import_id()
    try:
        staged = pending.save(import_id, csv_file.name, content)
        report = import_report(request.auth, staged)
    except UnknownReportError as exc:
        raise ApiError(422, "validation_error", UNREADABLE_MESSAGE) from exc
    except OperationalError as exc:
        if not is_lock_contention(exc):
            raise
        raise ApiError(409, "conflict", CONFLICT_MESSAGE) from exc
    except (OSError, ValueError) as exc:
        raise ApiError(500, "internal_error", STORE_FAILED_MESSAGE) from exc
    except IntegrityError as exc:
        raise ApiError(409, "conflict", CONFLICT_MESSAGE) from exc
    finally:
        pending.discard(import_id)

    return {
        **envelope(),
        "file_name": report["file_name"],
        "readings": len(readings),
        **{field: report[field] for field in REPORTED},
        "already_imported": optional_timestamp(report["already_imported"]),
    }
