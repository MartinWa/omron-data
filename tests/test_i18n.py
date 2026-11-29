import re

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse

SWEDISH = "sv"
ENGLISH = "en"
HTML_LANG = re.compile(r'<html\b[^>]*\blang="([^"]+)"')


def with_language(client, language):
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    return client


def html_language(response) -> str:
    return HTML_LANG.search(response.content.decode()).group(1)


@pytest.mark.django_db
def test_a_first_visit_is_english_even_when_the_browser_asks_for_swedish(client):
    response = client.get(reverse("login"), headers={"accept-language": "sv-SE,sv;q=0.9"})

    assert html_language(response) == ENGLISH
    assert response["Content-Language"] == ENGLISH
    assert "Remember me" in response.content.decode()
    assert "Kom ihåg mig" not in response.content.decode()


@pytest.mark.django_db
def test_an_unsupported_cookie_falls_back_to_english(client):
    response = with_language(client, "de").get(reverse("login"))

    assert html_language(response) == ENGLISH
    assert response["Content-Language"] == ENGLISH
    assert "Commons" not in response.content.decode()


@pytest.mark.django_db
def test_a_supported_cookie_renders_swedish(client):
    response = with_language(client, SWEDISH).get(reverse("login"))

    assert html_language(response) == SWEDISH
    assert response["Content-Language"] == SWEDISH
    assert "Kom ihåg mig" in response.content.decode()


@pytest.mark.django_db
def test_a_language_dependent_page_varies_on_the_cookie(client):
    response = client.get(reverse("login"))

    assert "Cookie" in response.headers["Vary"].split(", ")


@pytest.mark.django_db
def test_posting_a_language_sets_a_private_cookie_and_keeps_the_whole_return_url(client):
    visitor = get_user_model().objects.create_user(username="switcher")
    client.force_login(visitor)
    target = f"{reverse('readings')}?metric=bmi&page=2&from=2024-01-01"

    for language, expected in ((SWEDISH, "sv"), (ENGLISH, "en")):
        response = client.post(reverse("set_language"), {"language": language, "next": target})
        cookie = response.cookies[settings.LANGUAGE_COOKIE_NAME]

        assert response.status_code == 302
        assert response["Location"] == target
        assert cookie.value == expected
        assert cookie["httponly"] is True
        assert cookie["samesite"] == "Lax"


@pytest.mark.django_db
def test_a_get_to_the_language_route_changes_nothing(client):
    response = with_language(client, SWEDISH).get(
        reverse("set_language"), {"language": ENGLISH, "next": reverse("readings")}
    )

    assert response.status_code == 302
    assert settings.LANGUAGE_COOKIE_NAME not in response.cookies


@pytest.mark.django_db
def test_a_cookie_for_a_language_the_site_does_not_offer_still_renders_english(client):
    response = client.post(reverse("set_language"), {"language": "de", "next": reverse("login")})

    assert response.status_code == 302
    assert html_language(client.get(reverse("login"))) == ENGLISH


@pytest.mark.django_db
def test_an_external_return_url_is_replaced_by_the_site_root(client):
    response = client.post(
        reverse("set_language"), {"language": SWEDISH, "next": "https://example.invalid/steal"}
    )

    assert response["Location"] == "/"
    assert response.cookies[settings.LANGUAGE_COOKIE_NAME].value == SWEDISH


@pytest.mark.django_db
def test_the_admin_stays_english_behind_a_swedish_cookie(client):
    client.force_login(get_user_model().objects.create_superuser(username="keeper"))
    response = with_language(client, SWEDISH).get(reverse("admin:index"))

    assert html_language(response) == ENGLISH
    assert response["Content-Language"] == ENGLISH


@pytest.mark.django_db
def test_the_json_api_stays_english_and_uncached_behind_a_swedish_cookie(client):
    response = with_language(client, SWEDISH).get("/api/v1/measurements")

    assert response.status_code == 401
    assert response["Content-Language"] == ENGLISH
    assert response["Cache-Control"] == "no-store"
    assert "Cookie" not in response.headers.get("Vary", "")


@pytest.mark.django_db
def test_the_generated_reference_stays_english_and_does_not_vary_by_cookie(client):
    response = with_language(client, SWEDISH).get("/api/v1/docs")

    assert response.status_code == 200
    assert response["Content-Language"] == ENGLISH
    assert "Cookie" not in response.headers.get("Vary", "")


@pytest.mark.django_db
def test_a_swedish_page_translates_the_shell_and_the_page_copy(client, alice):
    client.force_login(alice)
    body = with_language(client, SWEDISH).get(reverse("readings")).content.decode()

    assert "Mätningar" in body
    assert "Instrumentpaneler" in body
    assert "Logga ut" in body
    assert '<span class="visually-hidden">Konto</span>' in body
    assert "Readings" not in body
    assert "Log out" not in body


@pytest.mark.django_db
def test_the_account_menu_offers_each_language_in_its_own_name(client, alice):
    client.force_login(alice)
    body = with_language(client, SWEDISH).get(reverse("readings")).content.decode()
    menu = re.search(r'<div id="account-menu".*?</div>', body, re.S).group(0)

    assert '<option value="en" lang="en">English</option>' in menu
    assert '<option value="sv" lang="sv" selected>Svenska</option>' in menu
    assert 'name="next" value="/readings/"' in menu
    assert menu.count('name="csrfmiddlewaretoken"') == 2


@pytest.mark.django_db
def test_the_one_time_token_secret_omits_the_language_selector_until_the_next_visit(client, alice):
    client.force_login(alice)

    created = with_language(client, SWEDISH).post(reverse("tokens"), {"name": "laptop"})
    revealed = created.content.decode()

    assert "Hemlighet" in revealed
    assert reverse("set_language") not in revealed
    assert "language-select" not in revealed
    assert reverse("set_language") in client.get(reverse("tokens")).content.decode()
