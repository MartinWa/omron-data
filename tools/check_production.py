"""Fail unless this installation is configured and migrated for production."""

import os
import sys
from pathlib import Path

DEFAULT_ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
DEFAULT_SETTINGS_MODULE = "omron_data.settings"


def add_repository_root_to_path() -> None:
    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)


def trusted_proxy_missing(settings) -> bool:
    return not settings.DEBUG and not settings.OMRON_TRUSTED_PROXY


def check_debug(settings) -> list[str]:
    if settings.DEBUG:
        return ["OMRON_DEBUG is on; production must serve with DEBUG off."]
    return []


def check_trusted_proxy(settings) -> list[str]:
    if not trusted_proxy_missing(settings):
        return []
    return [
        "OMRON_TRUSTED_PROXY is empty while OMRON_DEBUG is false; the Secure session and "
        "CSRF cookies then require a TLS proxy, and without a declared peer every browser "
        "login fails the CSRF origin check."
    ]


def check_allowed_hosts(settings) -> list[str]:
    if settings.DEBUG or sorted(settings.ALLOWED_HOSTS) != sorted(DEFAULT_ALLOWED_HOSTS):
        return []
    return [
        "OMRON_ALLOWED_HOSTS is still 127.0.0.1,localhost while OMRON_DEBUG is false; the "
        "reverse proxy forwards another hostname, so every browser request is answered 400 "
        "and the container health check cannot see it."
    ]


def check_database(settings) -> list[str]:
    from django.db import connections

    from records.db import forget_write_proof, probe_database, probe_writable

    path = Path(settings.DATABASES["default"]["NAME"])
    try:
        probe_writable(path.parent)
    except OSError as error:
        return [f"{path.parent} is not writable: {error}"]
    try:
        forget_write_proof()
        pending = probe_database(connections["default"])
    except Exception as error:
        return [f"Database check failed for {path}: {error}"]
    if pending:
        listed = ", ".join(pending[:5])
        return [f"{len(pending)} migration(s) pending ({listed}). Run manage.py migrate."]
    return []


def collect() -> list[str]:
    from django.conf import settings

    return (
        check_debug(settings)
        + check_trusted_proxy(settings)
        + check_allowed_hosts(settings)
        + check_database(settings)
    )


def main() -> int:
    add_repository_root_to_path()
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", DEFAULT_SETTINGS_MODULE)
    import django
    from django.core.exceptions import ImproperlyConfigured

    try:
        django.setup()
        problems = collect()
    except ImproperlyConfigured as error:
        print(f"Production check failed: {error}", file=sys.stderr)
        return 1
    if problems:
        print("Production check failed:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    print(
        "Production check passed: DEBUG off, a declared trusted proxy, hostnames named for "
        "the proxy, a writable database and a complete, consistent migration history."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
