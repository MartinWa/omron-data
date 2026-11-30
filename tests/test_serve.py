import http.client
import importlib
import sqlite3
import threading
from contextlib import closing

import pytest
from django.db import connection
from django.test import RequestFactory, override_settings
from waitress.server import create_server

import omron_data.settings as settings_module
from tools import healthcheck
from tools.check_production import (
    check_allowed_hosts,
    check_trusted_proxy,
    trusted_proxy_missing,
)
from tools.serve import (
    listen_address,
    proxy_options,
    verify_data_directory,
    verify_database_is_not_newer,
    verify_proxy_configuration,
)


def echo_app(environ, start_response):
    body = (
        f"{environ.get('HTTP_X_FORWARDED_PROTO', '')}|{environ.get('HTTP_X_FORWARDED_FOR', '')}"
    ).encode()
    start_response("200 OK", [("Content-Type", "text/plain"), ("Content-Length", str(len(body)))])
    return [body]


class Server:
    def __init__(self, **options):
        self.server = create_server(echo_app, host="127.0.0.1", port=0, **options)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc_info):
        self.server.close()
        self.thread.join(timeout=5)

    def forwarded(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.effective_port, timeout=5)
        try:
            connection.request(
                "GET",
                "/",
                headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.7"},
            )
            return connection.getresponse().read().decode()
        finally:
            connection.close()


def options_for(trusted):
    with override_settings(OMRON_TRUSTED_PROXY=trusted):
        return proxy_options()


def test_no_scheme_header_survives_without_a_trusted_proxy():
    with Server() as server:
        assert server.forwarded() == "|"


def test_a_trusted_proxy_passes_the_scheme_and_forwarding_headers_through():
    with Server(**options_for("*")) as server:
        assert server.forwarded() == "https|203.0.113.7"


def test_the_proxy_options_are_empty_until_a_proxy_is_declared(settings):
    assert settings.OMRON_TRUSTED_PROXY == ""
    assert proxy_options() == {}


def test_a_declared_proxy_trusts_the_scheme_and_forwarding_headers(settings):
    settings.OMRON_TRUSTED_PROXY = "*"

    options = proxy_options()

    assert options["trusted_proxy"] == "*"
    assert options["trusted_proxy_count"] == 1
    assert options["trusted_proxy_headers"] == {"x-forwarded-proto", "x-forwarded-for"}
    assert options["clear_untrusted_proxy_headers"] is True


def test_the_forwarded_scheme_is_ignored_without_a_trusted_proxy():
    request = RequestFactory().get("/accounts/login/", headers={"x-forwarded-proto": "https"})

    assert request.is_secure() is False


def test_a_declared_proxy_makes_django_take_the_forwarded_scheme(monkeypatch):
    with monkeypatch.context() as declared:
        declared.setenv("OMRON_TRUSTED_PROXY", "*")
        header = importlib.reload(settings_module).SECURE_PROXY_SSL_HEADER
    importlib.reload(settings_module)

    assert header == ("HTTP_X_FORWARDED_PROTO", "https")
    with override_settings(SECURE_PROXY_SSL_HEADER=header):
        request = RequestFactory().get("/accounts/login/", headers={"x-forwarded-proto": "https"})

        assert request.is_secure() is True


def test_production_refuses_to_start_without_a_trusted_proxy(settings):
    settings.DEBUG = False
    settings.OMRON_TRUSTED_PROXY = ""

    with pytest.raises(SystemExit, match="OMRON_TRUSTED_PROXY is empty"):
        verify_proxy_configuration()


def test_production_starts_with_a_declared_trusted_proxy(settings):
    settings.DEBUG = False
    settings.OMRON_TRUSTED_PROXY = "*"

    verify_proxy_configuration()


def test_debug_starts_without_a_trusted_proxy(settings):
    settings.DEBUG = True
    settings.OMRON_TRUSTED_PROXY = ""

    verify_proxy_configuration()


def test_debug_binds_the_server_to_loopback_only(settings):
    settings.DEBUG = True

    assert listen_address(8000) == "127.0.0.1:8000"


def test_production_binds_all_interfaces(settings):
    settings.DEBUG = False

    assert listen_address(8000) == "*:8000"


def test_the_health_check_asks_for_the_first_declared_hostname(monkeypatch):
    monkeypatch.setenv("OMRON_ALLOWED_HOSTS", "omron.example.com, 192.0.2.10")

    assert healthcheck.probe_host() == "omron.example.com"


def test_the_health_check_asks_for_localhost_when_no_hostname_is_declared(monkeypatch):
    monkeypatch.delenv("OMRON_ALLOWED_HOSTS", raising=False)

    assert healthcheck.probe_host() == "localhost"


def test_the_health_check_asks_for_the_domain_behind_a_wildcard_entry(monkeypatch):
    monkeypatch.setenv("OMRON_ALLOWED_HOSTS", ".example.com")

    assert healthcheck.probe_host() == "example.com"


def test_the_health_check_passes_only_on_a_200(monkeypatch):
    monkeypatch.setattr(healthcheck, "probe", lambda: 200)

    assert healthcheck.main() == 0


def test_the_health_check_fails_when_the_readiness_probe_answers_with_an_error(monkeypatch, capsys):
    monkeypatch.setattr(healthcheck, "probe", lambda: 503)

    assert healthcheck.main() == 1
    assert "answered 503" in capsys.readouterr().err


def test_the_health_check_fails_when_the_port_refuses_the_connection(monkeypatch, capsys):
    def refuse():
        raise ConnectionRefusedError("no listener")

    monkeypatch.setattr(healthcheck, "probe", refuse)

    assert healthcheck.main() == 1
    assert "failed" in capsys.readouterr().err


def test_the_server_refuses_to_start_when_the_database_directory_is_unusable(
    settings, monkeypatch, tmp_path
):
    blocker = tmp_path / "data"
    blocker.write_text("", encoding="utf-8")
    monkeypatch.setitem(settings.DATABASES["default"], "NAME", str(blocker / "omron.sqlite3"))

    with pytest.raises(SystemExit, match="Cannot write to"):
        verify_data_directory()


@pytest.mark.parametrize("hosts", (["127.0.0.1", "localhost"], ["localhost", "127.0.0.1"]))
def test_the_production_gate_reports_the_default_hostnames_in_either_order(settings, hosts):
    settings.DEBUG = False
    settings.ALLOWED_HOSTS = hosts

    assert check_allowed_hosts(settings)


def test_the_production_gate_accepts_a_named_hostname(settings):
    settings.DEBUG = False
    settings.ALLOWED_HOSTS = ["omron.example.com"]

    assert check_allowed_hosts(settings) == []


def test_debug_mode_is_never_a_hostname_problem(settings):
    settings.DEBUG = True
    settings.ALLOWED_HOSTS = ["127.0.0.1", "localhost"]

    assert check_allowed_hosts(settings) == []


def test_the_production_gate_reports_a_missing_trusted_proxy(settings):
    settings.DEBUG = False
    settings.OMRON_TRUSTED_PROXY = ""

    assert check_trusted_proxy(settings)
    assert trusted_proxy_missing(settings) is True


def test_the_production_gate_accepts_a_declared_trusted_proxy(settings):
    settings.DEBUG = False
    settings.OMRON_TRUSTED_PROXY = "*"

    assert check_trusted_proxy(settings) == []
    assert trusted_proxy_missing(settings) is False


def test_debug_mode_is_never_a_trusted_proxy_problem(settings):
    settings.DEBUG = True
    settings.OMRON_TRUSTED_PROXY = ""

    assert check_trusted_proxy(settings) == []
    assert trusted_proxy_missing(settings) is False


@pytest.fixture
def database_file(transactional_db, tmp_path):
    path = tmp_path / "current.sqlite3"
    connection.ensure_connection()
    with closing(sqlite3.connect(path)) as destination:
        connection.connection.backup(destination)
    return path


@pytest.fixture
def newer_database_file(database_file):
    with sqlite3.connect(database_file) as raw:
        raw.execute(
            "INSERT INTO django_migrations (app, name, applied) "
            "VALUES ('records', '9999_later', '2026-01-01 00:00:00')"
        )
    return database_file


def point_the_server_at(settings, monkeypatch, path):
    database = connection.copy()
    database.settings_dict["NAME"] = str(path)
    monkeypatch.setattr("tools.serve.connection", database)
    monkeypatch.setitem(settings.DATABASES["default"], "NAME", str(path))


def test_the_server_refuses_to_start_from_a_database_a_newer_release_migrated(
    settings, monkeypatch, newer_database_file
):
    point_the_server_at(settings, monkeypatch, newer_database_file)

    with pytest.raises(SystemExit) as exit_info:
        verify_database_is_not_newer()

    assert "records.9999_later" in str(exit_info.value)
    assert "run a newer image" in str(exit_info.value)


def test_the_server_starts_from_a_database_of_its_own_version(settings, monkeypatch, database_file):
    point_the_server_at(settings, monkeypatch, database_file)

    verify_database_is_not_newer()
