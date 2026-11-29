import secrets

from django.conf import settings
from django.middleware.locale import LocaleMiddleware
from django.utils.cache import patch_vary_headers
from django.utils.translation import activate

from records.contract import API_PREFIX

DEFAULT_LANGUAGE = "en"
ENGLISH_ONLY_PREFIXES = ("/admin/", API_PREFIX)

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'nonce-{nonce}'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'"
)


def add_cache_control(request, response) -> None:
    if response.has_header("Cache-Control"):
        return
    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", False):
        return
    if response.get("Content-Type", "").startswith("text/html"):
        response["Cache-Control"] = "no-store"


class ContentSecurityPolicyMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.csp_nonce = secrets.token_urlsafe(16)
        response = self.get_response(request)
        response["Content-Security-Policy"] = CONTENT_SECURITY_POLICY.format(
            nonce=request.csp_nonce
        )
        add_cache_control(request, response)
        return response


def is_english_only(path: str) -> bool:
    return any(
        path == prefix.rstrip("/") or path.startswith(prefix) for prefix in ENGLISH_ONLY_PREFIXES
    )


def supported_language(code: str | None) -> str:
    offered = {language for language, _ in settings.LANGUAGES}
    return code if code in offered else DEFAULT_LANGUAGE


class UiLocaleMiddleware(LocaleMiddleware):
    """Serve the language the cookie names, and English for everything else.

    The browser's Accept-Language header is ignored on purpose: a first visit is
    English, and only the selector changes the language. The Django admin and the
    JSON API stay English whatever the cookie says.
    """

    def process_request(self, request):
        if is_english_only(request.path):
            language = DEFAULT_LANGUAGE
        else:
            language = supported_language(request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME))
        activate(language)
        request.LANGUAGE_CODE = language

    def process_response(self, request, response):
        language = getattr(request, "LANGUAGE_CODE", DEFAULT_LANGUAGE)
        response.headers.setdefault("Content-Language", language)
        if not is_english_only(request.path):
            patch_vary_headers(response, ("Cookie",))
        return response
