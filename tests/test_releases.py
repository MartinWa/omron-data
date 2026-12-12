import json
import subprocess
from io import BytesIO

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.urls import reverse

from omron_data import releases
from omron_data.version import app_version, checkout_version

PASSWORD = "correct-horse-0002"  # noqa: S105


@pytest.fixture(autouse=True)
def release_cache(settings):
    settings.UPDATE_CHECK_ENABLED = True
    cache.delete(releases.CACHE_KEY)
    yield
    cache.delete(releases.CACHE_KEY)


@pytest.fixture
def release_version(settings):
    settings.OMRON_VERSION = "1.0.5"
    app_version.cache_clear()
    yield "1.0.5"
    app_version.cache_clear()


@pytest.fixture
def development_version(settings):
    settings.OMRON_VERSION = "1.2.3-4-gabc1234"
    app_version.cache_clear()
    yield "1.2.3-4-gabc1234"
    app_version.cache_clear()


class FakeResponse(BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()
        return False


def release_payload(tag, *, draft=False, prerelease=False):
    return json.dumps({"tag_name": tag, "draft": draft, "prerelease": prerelease}).encode()


def github_answer(monkeypatch, payload):
    asked = []

    def fake_urlopen(request, timeout):
        asked.append((request, timeout))
        return FakeResponse(payload)

    monkeypatch.setattr(releases, "urlopen", fake_urlopen)
    return asked


def recorded_intervals(monkeypatch):
    intervals = []
    save = cache.set

    def record(key, value, timeout=None):
        intervals.append(timeout)
        return save(key, value, timeout)

    monkeypatch.setattr(releases.cache, "set", record)
    return intervals


def sign_in(client):
    account = get_user_model().objects.create_user(username="alice", password=PASSWORD)
    client.force_login(account)
    return account


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1.2.3", (1, 2, 3)),
        ("v1.2.3", (1, 2, 3)),
        ("0.1.0", (0, 1, 0)),
        ("1.2", None),
        ("1.2.3-rc1", None),
        ("1.2.3-4-gabc1234", None),
        ("01.2.3", None),
        ("", None),
        (None, None),
        (123, None),
        ("1.2.3" + "0" * 40, None),
    ],
)
def test_version_number_accepts_only_a_stable_tag(value, expected):
    assert releases.version_number(value) == expected


def test_latest_version_reads_and_caches_the_github_release(monkeypatch):
    asked = github_answer(monkeypatch, release_payload("0.2.0"))

    assert releases.latest_version() == (0, 2, 0)
    assert releases.latest_version() == (0, 2, 0)
    assert [request.full_url for request, _ in asked] == [releases.LATEST_RELEASE_API]


def test_a_page_load_that_finds_the_check_running_answers_without_asking_github(monkeypatch):
    """A burst of page loads must cost one GitHub call, not one per request."""
    asked = github_answer(monkeypatch, release_payload("0.2.0"))
    releases._check_lock.acquire()
    try:
        assert releases.latest_version() is None
    finally:
        releases._check_lock.release()

    assert asked == []


def test_the_github_check_identifies_itself_and_gives_up_after_three_seconds(monkeypatch):
    asked = github_answer(monkeypatch, release_payload("0.2.0"))

    releases.latest_version()

    request, timeout = asked[0]
    assert request.get_header("User-agent") == "omron-data-update-check"
    assert not request.has_header("Authorization")
    assert timeout == 3


def test_a_stable_release_is_cached_for_six_hours(monkeypatch):
    github_answer(monkeypatch, release_payload("0.2.0"))
    intervals = recorded_intervals(monkeypatch)

    assert releases.latest_version() == (0, 2, 0)
    assert intervals == [releases.CHECK_INTERVAL]
    assert releases.CHECK_INTERVAL > releases.FAILURE_INTERVAL


def test_a_failed_check_is_retried_after_an_hour(monkeypatch):
    github_answer(monkeypatch, b"not json")
    intervals = recorded_intervals(monkeypatch)

    assert releases.latest_version() is None
    assert intervals == [releases.FAILURE_INTERVAL]

    cache.delete(releases.CACHE_KEY)
    github_answer(monkeypatch, release_payload("0.2.0"))

    assert releases.latest_version() == (0, 2, 0), "a cached failure must not outlive its hour"


@pytest.mark.parametrize(
    "payload",
    [
        release_payload("0.2.0", draft=True),
        release_payload("0.2.0", prerelease=True),
        release_payload("not-a-version"),
        b"not json",
        b"x" * (releases.MAX_RESPONSE_BYTES + 1),
    ],
)
def test_latest_version_ignores_unusable_releases(monkeypatch, payload):
    github_answer(monkeypatch, payload)

    assert releases.latest_version() is None


@pytest.mark.parametrize("error", [OSError("network unreachable"), TimeoutError("timed out")])
def test_latest_version_survives_a_network_that_never_answers(monkeypatch, error):
    def offline(request, timeout):
        raise error

    monkeypatch.setattr(releases, "urlopen", offline)

    assert releases.latest_version() is None


def test_update_available_is_none_when_the_check_is_disabled(settings, monkeypatch):
    settings.UPDATE_CHECK_ENABLED = False
    monkeypatch.setattr(releases, "latest_version", lambda: (9, 9, 9))

    assert releases.update_available() is None


@pytest.mark.parametrize(
    ("current", "latest", "expected"),
    [
        ("1.0.4", (1, 0, 5), True),
        ("1.0.5", (1, 0, 5), False),
        ("1.0.5", (1, 0, 4), False),
        ("1.0.5", None, None),
    ],
)
def test_update_available_compares_against_the_latest_release(
    settings, monkeypatch, current, latest, expected
):
    settings.UPDATE_CHECK_ENABLED = True
    monkeypatch.setattr(releases, "app_version", lambda: current)
    monkeypatch.setattr(releases, "latest_version", lambda: latest)

    assert releases.update_available() is expected


def test_a_checkout_of_an_untagged_commit_never_asks_github(settings, monkeypatch):
    settings.UPDATE_CHECK_ENABLED = True
    monkeypatch.setattr(releases, "app_version", lambda: "1.2.3-4-gabc1234")

    def refuse():
        raise AssertionError("a build that is not a release has nothing to compare")

    monkeypatch.setattr(releases, "latest_version", refuse)

    assert releases.update_available() is None


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("1.0.5\n", "1.0.5"),
        ("1.0.5-dirty\n", "1.0.5-dirty"),
        ("v1.0.5-2-gabcdef0-dirty\n", "v1.0.5-2-gabcdef0-dirty"),
        ("abcdef0\n", "dev-abcdef0"),
        ("abcdef0-dirty\n", "dev-abcdef0-dirty"),
        ("1.0.5-rc.1\n", "development"),
        ("unexpected\n", "development"),
    ],
)
def test_checkout_version_preserves_source_identity_without_claiming_a_release(
    monkeypatch, description, expected
):
    asked = []

    def describe(*arguments, **options):
        asked.append((arguments, options))
        return subprocess.CompletedProcess([], 0, stdout=description)

    monkeypatch.setattr("omron_data.version.subprocess.run", describe)

    assert checkout_version("a-directory") == expected
    assert asked[0][1]["cwd"] == "a-directory"
    assert asked[0][1]["timeout"] == 2


@pytest.mark.parametrize("error", [FileNotFoundError(), subprocess.TimeoutExpired("git", 2)])
def test_a_checkout_without_usable_git_metadata_reports_development(monkeypatch, error):
    def fail(*arguments, **options):
        raise error

    monkeypatch.setattr("omron_data.version.subprocess.run", fail)

    assert checkout_version("a-directory") == "development"


def test_the_configured_version_wins_and_git_is_never_run(settings, monkeypatch):
    settings.OMRON_VERSION = "9.9.9"

    def refuse(directory):
        raise AssertionError("a configured version must not consult git")

    monkeypatch.setattr("omron_data.version.checkout_version", refuse)
    app_version.cache_clear()

    try:
        version = app_version()
    finally:
        app_version.cache_clear()

    assert version == "9.9.9"


def test_without_a_configured_version_the_checkout_names_the_build(settings, monkeypatch):
    settings.OMRON_VERSION = ""
    asked = []

    def describe(directory):
        asked.append(directory)
        return "dev-abcdef0"

    monkeypatch.setattr("omron_data.version.checkout_version", describe)
    app_version.cache_clear()

    try:
        version = app_version()
    finally:
        app_version.cache_clear()

    assert version == "dev-abcdef0"
    assert asked == [settings.BASE_DIR]


@pytest.mark.django_db
def test_release_status_answers_the_check_for_a_signed_in_user(client, monkeypatch):
    sign_in(client)
    monkeypatch.setattr("omron_data.views.update_available", lambda: True)

    response = client.get(reverse("release_status"))

    assert response.status_code == 200
    assert response.json() == {"update_available": True}
    assert "no-store" in response.headers["Cache-Control"]


@pytest.mark.django_db
def test_release_status_reports_that_it_cannot_tell(client, monkeypatch):
    sign_in(client)
    monkeypatch.setattr("omron_data.views.update_available", lambda: None)

    assert client.get(reverse("release_status")).json() == {"update_available": None}


@pytest.mark.django_db
def test_release_status_asks_again_on_every_request(client, monkeypatch):
    sign_in(client)
    answers = [True, False]
    monkeypatch.setattr("omron_data.views.update_available", lambda: answers.pop(0))

    first = client.get(reverse("release_status"))

    assert first.json() == {"update_available": True}
    assert client.get(reverse("release_status")).json() == {"update_available": False}


@pytest.mark.django_db
def test_release_status_sends_an_anonymous_visitor_to_log_in(client):
    response = client.get(reverse("release_status"))

    assert response.status_code == 302
    assert response.headers["Location"].startswith(reverse("login"))


@pytest.mark.django_db
def test_release_status_rejects_a_write(client):
    sign_in(client)

    assert client.post(reverse("release_status")).status_code == 405


@pytest.mark.django_db
def test_the_footer_links_the_release_page_and_offers_the_update_label(client):
    body = client.get(reverse("login")).content.decode()

    assert releases.RELEASES_URL in body
    assert releases.REPOSITORY_URL in body
    assert "Update available" in body
    assert "data-update-indicator" in body


@pytest.mark.django_db
def test_a_release_build_lets_the_footer_ask_for_the_release_status(client, release_version):
    sign_in(client)
    body = client.get(reverse("readings")).content.decode()

    assert f'data-release-status-url="{reverse("release_status")}"' in body
    assert release_version in body


@pytest.mark.django_db
def test_an_anonymous_visitor_is_never_asked_for_the_release_status(client, release_version):
    """The route needs a session, so a page without one must not ask it and be redirected."""
    body = client.get(reverse("login")).content.decode()

    assert "data-release-status-url" not in body
    assert release_version in body


@pytest.mark.django_db
def test_a_checkout_that_is_not_a_release_never_asks_github(client, development_version):
    sign_in(client)
    body = client.get(reverse("readings")).content.decode()

    assert "data-release-status-url" not in body
    assert development_version in body


@pytest.mark.django_db
def test_the_update_check_is_left_out_when_the_setting_is_off(client, release_version, settings):
    settings.UPDATE_CHECK_ENABLED = False
    sign_in(client)

    body = client.get(reverse("readings")).content.decode()

    assert "data-release-status-url" not in body
