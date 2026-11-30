import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

PASSWORD = "correct-horse-0001"  # noqa: S105


@pytest.fixture
def account(db):
    return get_user_model().objects.create_user(username="alice", password=PASSWORD)


def test_a_fresh_login_lands_on_the_report_overview(client, account):
    response = client.post(
        reverse("login"),
        {"username": account.username, "password": PASSWORD},
    )

    assert response.status_code == 302
    assert response.url == reverse("reports")


def test_a_login_lands_on_the_page_asked_for_before_signing_in(client, account):
    wanted = reverse("readings")
    gate = client.get(wanted)
    form = client.get(gate.url).content.decode()
    response = client.post(
        reverse("login"),
        {"username": account.username, "password": PASSWORD, "next": wanted},
    )

    assert gate.status_code == 302
    assert f'<input type="hidden" name="next" value="{wanted}">' in form
    assert response.status_code == 302
    assert response.url == wanted


def test_an_unticked_remember_me_ends_the_session_with_the_browser(client, account):
    client.post(reverse("login"), {"username": account.username, "password": PASSWORD})
    remembered = Client()
    remembered.post(
        reverse("login"),
        {"username": account.username, "password": PASSWORD, "remember_me": "on"},
    )

    assert client.session.get_expire_at_browser_close() is True
    assert remembered.session.get_expire_at_browser_close() is False
