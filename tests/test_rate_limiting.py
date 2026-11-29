import pytest
from axes.models import AccessAttempt
from axes.utils import reset
from django.conf import settings
from django.test import override_settings
from django.urls import reverse

PASSWORD = "correct-horse-0001"  # noqa: S105
WRONG_PASSWORD = "wrong-horse-0001"  # noqa: S105
CLIENT_ADDRESS = "203.0.113.7"
FAILURES_TO_LOCK = 3


@pytest.fixture(autouse=True)
def cleared_attempts(db):
    reset()
    yield
    reset()


@pytest.fixture
def account(alice):
    alice.set_password(PASSWORD)
    alice.is_staff = True
    alice.save()
    return alice


@pytest.fixture
def other_account(bob):
    bob.set_password(PASSWORD)
    bob.save()
    return bob


def sign_in(client, route, username, password, address=CLIENT_ADDRESS):
    return client.post(
        reverse(route),
        {"username": username, "password": password},
        REMOTE_ADDR=address,
    )


def fail_until_locked(client, route, account):
    for _ in range(FAILURES_TO_LOCK):
        sign_in(client, route, account.username, WRONG_PASSWORD)


def with_language(client, language):
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    return client


@pytest.mark.django_db
@override_settings(AXES_ENABLED=True, AXES_FAILURE_LIMIT=FAILURES_TO_LOCK)
def test_repeated_wrong_passwords_lock_the_login_route(client, account):
    assert sign_in(client, "login", account.username, PASSWORD).status_code == 302
    client.logout()

    fail_until_locked(client, "login", account)

    assert sign_in(client, "login", account.username, PASSWORD).status_code == 429


@pytest.mark.django_db
@override_settings(AXES_ENABLED=True, AXES_FAILURE_LIMIT=FAILURES_TO_LOCK)
def test_repeated_wrong_passwords_lock_the_admin_login_route(client, account):
    assert sign_in(client, "admin:login", account.username, PASSWORD).status_code == 302
    client.logout()

    fail_until_locked(client, "admin:login", account)

    assert sign_in(client, "admin:login", account.username, PASSWORD).status_code == 429


@pytest.mark.django_db
@override_settings(AXES_ENABLED=True, AXES_FAILURE_LIMIT=FAILURES_TO_LOCK)
def test_a_lockout_leaves_another_account_at_the_same_address_signed_in(
    client, account, other_account
):
    assert sign_in(client, "login", account.username, PASSWORD).status_code == 302
    client.logout()

    fail_until_locked(client, "login", account)

    assert sign_in(client, "login", account.username, PASSWORD).status_code == 429
    assert sign_in(client, "login", other_account.username, PASSWORD).status_code == 302


@pytest.mark.django_db
@override_settings(AXES_ENABLED=True, AXES_FAILURE_LIMIT=FAILURES_TO_LOCK)
def test_a_lockout_is_confined_to_the_address_it_came_from(client, account):
    assert sign_in(client, "login", account.username, PASSWORD).status_code == 302
    client.logout()

    fail_until_locked(client, "login", account)

    assert sign_in(client, "login", account.username, PASSWORD).status_code == 429
    assert sign_in(client, "login", account.username, PASSWORD, "198.51.100.9").status_code == 302


@pytest.mark.django_db
@override_settings(AXES_ENABLED=True, AXES_FAILURE_LIMIT=FAILURES_TO_LOCK)
def test_a_blocked_retry_does_not_move_the_lockout_expiry(client, account):
    fail_until_locked(client, "login", account)
    locked = AccessAttempt.objects.get(username=account.username)

    assert sign_in(client, "login", account.username, PASSWORD).status_code == 429

    retried = AccessAttempt.objects.get(username=account.username)
    assert retried.attempt_time == locked.attempt_time
    assert retried.failures_since_start == locked.failures_since_start


@pytest.mark.django_db
@override_settings(AXES_ENABLED=True, AXES_FAILURE_LIMIT=FAILURES_TO_LOCK)
def test_a_lockout_renders_the_app_shell_around_the_pause_message(client, account):
    fail_until_locked(client, "login", account)

    response = sign_in(client, "login", account.username, PASSWORD)

    body = response.content.decode()
    assert response.status_code == 429
    assert '<header class="site-header">' in body
    assert "Too many sign-in attempts" in body
    assert "Signing in from this address is paused after 3 failed attempts." in body
    assert f'href="{reverse("login")}"' in body


@pytest.mark.django_db
@override_settings(AXES_ENABLED=True, AXES_FAILURE_LIMIT=FAILURES_TO_LOCK)
def test_a_lockout_follows_the_language_the_browser_chose(client, account):
    fail_until_locked(client, "login", account)

    response = with_language(client, "sv").post(
        reverse("login"),
        {"username": account.username, "password": PASSWORD},
        REMOTE_ADDR=CLIENT_ADDRESS,
    )

    body = response.content.decode()
    assert response.status_code == 429
    assert response["Content-Language"] == "sv"
    assert "För många inloggningsförsök" in body
    assert "Inloggning från den här adressen är pausad efter 3 misslyckade försök." in body
    assert "Too many sign-in attempts" not in body


@pytest.mark.django_db
@override_settings(AXES_ENABLED=True, AXES_FAILURE_LIMIT=FAILURES_TO_LOCK)
def test_a_lockout_links_back_to_the_sign_in_form_it_interrupted(client, account):
    fail_until_locked(client, "login", account)

    body = sign_in(client, "login", account.username, PASSWORD).content.decode()

    assert f'href="{reverse("login")}"' in body


@pytest.mark.django_db
@override_settings(AXES_ENABLED=True, AXES_FAILURE_LIMIT=FAILURES_TO_LOCK)
def test_a_lockout_keeps_the_page_the_reader_was_sent_from(client, account):
    fail_until_locked(client, "login", account)
    target = reverse("readings")

    body = client.post(
        f"{reverse('login')}?next={target}",
        {"username": account.username, "password": PASSWORD},
        REMOTE_ADDR=CLIENT_ADDRESS,
    ).content.decode()

    assert f'href="{reverse("login")}?next={target}"' in body


@pytest.mark.django_db
@override_settings(AXES_ENABLED=True, AXES_FAILURE_LIMIT=FAILURES_TO_LOCK)
def test_an_admin_lockout_returns_staff_to_the_admin_sign_in(client, account):
    fail_until_locked(client, "admin:login", account)

    body = sign_in(client, "admin:login", account.username, PASSWORD).content.decode()

    assert f'href="{reverse("admin:login")}"' in body
    assert f'href="{reverse("login")}"' not in body


@pytest.mark.django_db
@override_settings(AXES_ENABLED=True, AXES_FAILURE_LIMIT=FAILURES_TO_LOCK)
def test_a_lockout_escapes_what_the_sign_in_url_carried(client, account):
    fail_until_locked(client, "login", account)

    body = client.post(
        f'{reverse("login")}?next=/"onmouseover="x',
        {"username": account.username, "password": PASSWORD},
        REMOTE_ADDR=CLIENT_ADDRESS,
    ).content.decode()

    assert 'onmouseover="x' not in body
