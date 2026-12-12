# API

The API is versioned and owner-scoped, served at `/api/v1/`. It exposes the
same rows the pages render: blood-pressure panels with their systolic, diastolic and pulse
components, the standalone body-composition and temperature readings, per-metric coverage
and the import ledger. Every response carries a contract envelope and every query is scoped
to the token's owner. Reads answer `GET` and `HEAD` only; the one write is
`POST /imports`, which takes an OMRON connect CSV export. The generated OpenAPI
schema at `GET /api/v1/openapi.json` describes the paths, parameters and response shapes,
and a Swagger UI renders it at `GET /api/v1/docs`; this page covers what a schema cannot
express.

## Authentication

`GET /api/v1/healthz` and `GET /api/v1/readyz` are the only data endpoints that need no token.
The two generated reference endpoints, `/api/v1/docs` and `/api/v1/openapi.json`, are also
anonymous, because a browser has to be able to fetch them without a header. Everything else
requires a bearer token:

```sh
curl -H "authorization: Bearer $TOKEN" http://localhost:8000/api/v1/summary
```

- The token resolves to an account, and **every** queryset is filtered by that account. No
  user identifier appears in any URL.
- Only a SHA-256 digest of the secret and its first 8 characters are stored, so a database
  copy does not hand anyone a working token. The 8-character prefix is what the tokens
  page shows beside the name.
- A missing, malformed, unknown, revoked or expired token is a `401` with
  `error.code: "invalid_credentials"` and `WWW-Authenticate: Bearer`. So is a token whose
  account has been deactivated; reactivating the account makes the same token work again.
- Secrets are created on `/tokens/` in the UI or with `manage.py make_token`, and are shown
  once. A token may carry an expiry date and stops working when it passes. See
  [usage](usage.md#the-tokens-page).

## Envelope

Every response, errors included, carries `contract_version` (the string `"2.0"`) and
`generated_at`, the UTC instant the response was produced. Additive fields keep this
version; a breaking shape change needs a new one. A client can therefore tell a contract
change from a data change.

`2.0` renamed three body-composition metric codes, because the export's own labels were
wrong about what the columns carry: `fat_free_mass` became `fat_mass`,
`average_fat_free_mass` became `average_fat_mass`, and `average_weight` became
`average_weight_reported`. A request that filters on an old code is a `422`; the payloads
carry the new codes. For how to interpret `fat_mass` and `average_weight_reported`, see
[Body-composition fields](usage.md#body-composition-fields).

Collections add `items`, the complete filtered `count`, the `next` and `previous`
continuation paths and `has_more`. Those paths keep every other query parameter, so
paging never loses a filter.

Errors add an `error` object with `code`, `message` and `details`; `details` is `null` when
there is nothing more to say, a list of offending parameter names when there is:

```json
{
  "contract_version": "2.0",
  "generated_at": "2026-11-26T16:25:21Z",
  "error": {
    "code": "validation_error",
    "message": "Unknown query parameter: foo",
    "details": ["foo"]
  }
}
```

| Status | `error.code` |
| --- | --- |
| 400 | `bad_request` |
| 401 | `invalid_credentials` |
| 403 | `permission_denied` |
| 404 | `not_found` |
| 405 | `method_not_allowed` |
| 409 | `conflict` |
| 413 | `payload_too_large` |
| 415 | `unsupported_media_type` |
| 422 | `validation_error` |
| 500 | `internal_error` |
| 503 | `service_unavailable` |

`500` is what an unexpected failure returns, with the traceback in the server log and not
in the body. `403` is defined for a permission check. `GET /api/v1/readyz` returns `503`
when the database is unavailable for writes, its migration history is incomplete or
inconsistent, or it records migrations this image does not have. The server logs the specific
reason.

Every response, including every refusal, sets `Cache-Control: no-store`.

## Timestamps

Timestamps are ISO 8601 in UTC with a trailing `Z` and whole seconds, for example
`2024-06-20T06:00:00Z`. Query parameters need an offset (`+02:00` or `Z`) and are
converted; a bare date or a datetime without an offset is rejected.

The export records wall-clock times with no offset, so they are absolute only relative to
the installation's `OMRON_TIME_ZONE`, which is read at import time. A client should not
assume the `Z` value equals the clock in the export. Values are JSON numbers, truncated to
the stored three decimals; a missing value is `null`, never `0`. A blood-pressure panel
has no value of its own, so its `value` is `null` and its numbers are on its components.

## Endpoints

| Path | Parameters | Returns |
| --- | --- | --- |
| `GET /api/v1/` | none | the contract version, the service name and the endpoint list |
| `GET /api/v1/healthz` | none | `status: "ok"`; liveness only, no token needed |
| `GET /api/v1/readyz` | none | `status: "ok"` when SQLite is writable and its migration history is complete and consistent, or `503` with the standard error body. Anonymous and used by the container health check |
| `GET /api/v1/metrics` | none | the metric registry: `code`, `unit` and `kind` for all 16 codes |
| `GET /api/v1/measurements` | `metric`, `since`, `until`, `level`, `include`, `sort`, `limit`, `offset` | a page of readings, `level=panel` by default |
| `GET /api/v1/measurements/{id}` | none | one row plus its components |
| `GET /api/v1/summary` | none | per metric: `count`, `first`, `last` |
| `GET /api/v1/imports` | `limit`, `offset` | the import ledger, newest first, plus the stored span |
| `POST /api/v1/imports` | none | imports an OMRON connect CSV export, see [Import](#import) |
| `GET /api/v1/docs`, `GET /api/v1/openapi.json` | none | the generated reference and its OpenAPI 3.1 schema |

`kind` in the registry is `panel` for `blood_pressure`, `component` for `systolic_bp`,
`diastolic_bp` and `pulse`, and `reading` for the other thirteen codes.

`summary` returns one row per metric that has data, sorted by metric code, so a code with
no readings is absent rather than zero. `imports` returns one row per import run with the
file name, the checksum, the counts, the span that file covered and when it was imported;
the page itself also carries `first_at` and `last_at`, the bounds of everything stored for
the owner.

`/api/v1/measurements/{id}` returns the row plus a `components` list: three rows for a
blood-pressure panel, an empty list for anything else. A component's `parent_id` points at
its panel. Another owner's id is a `404`, not a `403`.

## Parameters

| Parameter | Default | Accepted |
| --- | --- | --- |
| `metric` | none | A code from the registry. Empty is the same as omitting it |
| `since` / `until` | none | An ISO 8601 datetime with a UTC offset, inclusive at both ends |
| `level` | `panel` | `panel`, `component` or `all` |
| `include` | none | `components` or `true` to inline a panel's components; `false` is the default behaviour |
| `sort` | `-at` | `at`, `metric`, `value` or `id`, optionally prefixed with `-` for descending |
| `limit` | `100` | 1 to 1000 |
| `offset` | `0` | 0 to 2147483647 |

`imports` accepts `limit` and `offset` only. The routes with no parameters listed above
(`/`, `/healthz`, `/readyz`, `/metrics`, `/summary`, `/measurements/{id}`) reject **any**
query parameter with a 422 rather than ignoring it.

`healthz` is the liveness probe and answers independently of the database. `readyz` opens
the existing SQLite file, checks its migration history with Django and checks write access
with a transaction it rolls back. A concurrent writer can hold the write lock while the
read and migration checks pass.

### `level` and `include`

- `level=panel` returns top-level rows: blood-pressure panels and standalone body
  readings. This is the default and what a reader of the history usually wants.
- `level=component` returns only the systolic, diastolic and pulse rows that belong to a
  panel.
- `level=all` returns both, so a page of it mixes panels with their own components.
- `include=components` adds each panel's components to the item itself, saving a request
  per panel; a component item never carries components of its own.

A component metric is only meaningful at component or all level, and the panel metric only
at panel or all level; asking the other way round is a 422 with the reason, not an empty
page.

### `sort` and paging

Ties are always broken by `id` ascending, so a page boundary cannot move between requests.
With a descending sort, null values sort last; with an ascending sort they sort first.
`limit` and `offset` page the result and the envelope's `next`/`previous` carry the
continuation, keeping the other parameters in place.

### The time window

`since` and `until` are both optional, and when only one is given it is the only bound.
When both are given, `since` must be less than or equal to `until` and the span may not
exceed **1830 days**, about five years. A client that wants more has to page through
windows.

## What is a 422

Filtering is strict: no value is coerced, clamped or silently dropped. These are the
conditions and the message each produces. All of them are `422` with
`error.code: "validation_error"`.

| Condition | `error.message` |
| --- | --- |
| A parameter the endpoint does not accept | `Unknown query parameter: foo` |
| The same parameter twice | `Repeated query parameter: metric` |
| A metric code that is not in the registry | `Unsupported metric: systolic` |
| A component metric at panel level | `systolic_bp is a component; use level=component or level=all` |
| The panel metric at component level | `blood_pressure is a panel; use level=panel or level=all` |
| A level other than the three | `Unsupported level: event` |
| A sort key other than the four | `Unsupported sort key: note` |
| `limit` below 1 or above 1000 | `limit must be between 1 and 1000` |
| A negative `offset` | `offset must be non-negative` |
| An `offset` above 2147483647 | `offset must be at most 2147483647` |
| `since` later than `until` | `since must be less than or equal to until` |
| A window wider than 1830 days | `range may not exceed 1830 days` |
| A date or a datetime without an offset | `Validation failed`, with the reason in `details` |
| A non-integer `limit` or `offset` | `Validation failed`, with the reason in `details` |
| An `include` value other than the three | `Validation failed`, with the reason in `details` |

The first twelve name the offending value or parameter in `message`; the rest come from
the parameter parser and carry a per-field explanation in `details`.

## Import

`POST /imports` is the one write in the API and the only endpoint that accepts a
request body. It takes an OMRON connect CSV export as `multipart/form-data`, in the field
`csv_file`, and stores it for the token's owner with the same rules as the web UI: nothing
is deleted or overwritten, a reading that is already stored is skipped, and a value that
disagrees with one already stored is counted as a conflict where the stored value wins.
There is no preview step — a token-authenticated caller imports directly — and a file with
a checksum already in the ledger changes nothing, so a Shortcut can be run as often as you
like.

```sh
curl -fsS -X POST -H "Authorization: Bearer <secret>" \
  -F "csv_file=@omron_export.csv" \
  https://omron.example.com/api/v1/imports
```

```json
{
  "contract_version": "2.0",
  "generated_at": "2026-05-01T09:12:44Z",
  "file_name": "omron_export.csv",
  "readings": 42,
  "created": 38,
  "skipped": 4,
  "conflicts": 0,
  "overwritten": 0,
  "panels": 12,
  "invalid": 0,
  "already_imported": null
}
```

The response counts what happened, using the same numbers as the import message in the web
UI: `readings` is how many readings the file held, `created` the new rows, `skipped` the
ones already stored or repeated inside the file, `conflicts` the readings the file changes
but the stored value wins, `invalid` the readings that cannot be stored, and `panels` the
blood-pressure panels the file contributes. `already_imported` is the UTC instant of the
run that first stored this exact file, or `null` when this request did the work. The bearer
token is the whole authentication: no session cookie and no CSRF token is involved, so any
HTTP client can post.

The file is capped at 10 MB, and the whole body is capped at 11 MB, so the multipart
envelope is not free: a file that just fits the web UI's 10 MB limit may be rejected here.
A non-empty body that is not `multipart/form-data` is `415 unsupported_media_type`; a
malformed multipart body, such as a `Content-Type` without a boundary, is `400
bad_request`; a form field too large to hold in memory is `413 payload_too_large`, so send
`csv_file` as a file part and not as a text field.

A file that is not UTF-8 text is `422 validation_error` with the message `The file is not
UTF-8 text.`; one whose headers are all unrecognised is `422` with `That file does not look
like an OMRON connect CSV export.`; one with no importable rows is `422` with `CSV export
contains no importable rows`. A missing `csv_file`, or one posted as text instead of a
file, is `422 validation_error` with the validator's `details`. Two imports that reach the
database at the same instant can still collide: that is `409 conflict`, and re-posting the
same file merges the rest. The route reads no query parameters, so any `?` parameter is
`422 validation_error` — a `?dry_run` or `?preview` is refused rather than ignored.

## Refusals

- Any method other than `GET` or `HEAD` on an API path other than `POST /api/v1/imports` is
  a `405` with `error.message: "This endpoint does not accept that method"`. `HEAD` is
  answered like `GET`, including the envelope and `Cache-Control: no-store`.
- A request body on a read path, or on `POST /imports` as anything but
  `multipart/form-data`, is a `415`. A body over 11 MB is a `413`.
- An unknown path under `/api/v1/` is a `404` with the same envelope, not an HTML error
  page.
- A `404` is also what another owner's measurement id returns, so the API never confirms
  that a row exists for somebody else.
