from django.conf import settings

from .contract import API_PREFIX, STATUS_CODES, error_response, is_api_path
from .limits import MAX_REQUEST_BODY_BYTES

CONVERTED_STATUSES = (400, 403, 404, 405, 500)
IMPORT_PATH = f"{API_PREFIX}imports"
JSON_MEDIA_TYPE = "application/json"
MULTIPART_MEDIA_TYPE = "multipart/form-data"


def _expected_media_type(path):
    return MULTIPART_MEDIA_TYPE if path == IMPORT_PATH else JSON_MEDIA_TYPE


def _is_import_post(request):
    return request.path == IMPORT_PATH and request.method == "POST"


def _content_length(request) -> int:
    length = request.META.get("CONTENT_LENGTH", "")
    return int(length) if length.isdigit() else 0


def _converted(response):
    if response.get("Content-Type", "").startswith("application/json"):
        return None
    if response.status_code not in CONVERTED_STATUSES:
        return None
    code, message = STATUS_CODES[response.status_code]
    return error_response(response.status_code, code, message)


class ApiResponseMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not is_api_path(request.path):
            return self.get_response(request)

        response = self._api_response(request)
        response["Cache-Control"] = "no-store"
        response["Content-Language"] = settings.LANGUAGE_CODE
        return response

    def _api_response(self, request):
        if request.method == "HEAD":
            request.method = "GET"
        size = _content_length(request)
        if size > MAX_REQUEST_BODY_BYTES:
            return error_response(
                413,
                "payload_too_large",
                f"Request body exceeds {MAX_REQUEST_BODY_BYTES // (1024 * 1024)} MB",
            )
        if request.method != "GET" and not _is_import_post(request):
            return error_response(
                405, "method_not_allowed", "This endpoint does not accept that method"
            )
        if request.path == API_PREFIX.rstrip("/"):
            return error_response(
                404, "not_found", f"The API lives at {API_PREFIX}, with a trailing slash"
            )
        media_type = _expected_media_type(request.path)
        if size > 0 and not (request.content_type or "").startswith(media_type):
            return error_response(
                415, "unsupported_media_type", f"Request bodies must be {media_type}"
            )
        response = self.get_response(request)
        return _converted(response) or response
