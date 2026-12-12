from django.conf import settings

from records.contract import API_PREFIX

from .releases import RELEASES_URL, REPOSITORY_URL, version_number
from .version import app_version


def app_info(request):
    version = app_version()
    return {
        "app_version": version,
        "app_repository_url": REPOSITORY_URL,
        "app_releases_url": RELEASES_URL,
        "app_check_updates": settings.UPDATE_CHECK_ENABLED,
        "app_is_release": version_number(version) is not None,
        "api_docs_url": f"{API_PREFIX.rstrip('/')}/docs",
    }
