from datetime import timedelta
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.db import OperationalError
from django.test import Client
from django.utils import timezone

from cellar.forms import ImportWineForm, LocationForm, WineForm
from cellar.models import Bottle, InventoryEvent, InventoryOperation, Location, Wine
from cellar.services import add_bottles, append_review, edit_bottle, retire_location
from core.models import LoginAttempt, UserCellarSettings
from core.version import REPOSITORY_URL, app_version
from core.views import username_key

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "url",
    [
        "/",
        "/wines/",
        "/wines/import/",
        "/bottles/add/",
        "/timeline/",
        "/settings/",
        "/accounts/password/",
    ],
)
def test_anonymous_features_require_login(client, url):
    response = client.get(url)
    assert response.status_code == 302
    assert response.url.startswith("/accounts/login/?next=")


def test_the_footer_reports_the_version_and_the_repository(client, actor):
    client.force_login(actor)
    content = client.get("/").content.decode()

    assert f">{app_version()}</a>" in content
    assert f'href="{REPOSITORY_URL}"' in content

    client.logout()
    anonymous = client.get("/accounts/login/").content.decode()

    # The version stays behind the login screen; the repository link does not.
    assert f'href="{REPOSITORY_URL}"' in anonymous
    assert app_version() not in anonymous


def test_health_is_minimal_and_media_is_not_public(client):
    assert client.get("/healthz/").json() == {"status": "ok"}
    assert client.get("/media/private.jpg").status_code == 404


def test_health_reports_an_unreadable_database(client, monkeypatch):
    class Broken:
        def cursor(self):
            raise OperationalError("disk I/O error")

    monkeypatch.setattr("core.views.connection", Broken())

    response = client.get("/healthz/")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


def test_login_rejects_unsafe_redirect(client, actor):
    response = client.post(
        "/accounts/login/?next=https://evil.invalid/",
        {
            "username": actor.username,
            "password": "test-password-for-fixtures",
            "next": "https://evil.invalid/",
        },
    )
    assert response.status_code == 302 and response.url == "/"


def test_login_throttles_and_window_expires(client, settings):
    settings.LOGIN_ATTEMPT_LIMIT = 2
    data = {"username": "missing", "password": "wrong"}
    assert client.post("/accounts/login/", data).status_code == 200
    assert client.post("/accounts/login/", data).status_code == 200
    assert client.post("/accounts/login/", data).status_code == 429
    LoginAttempt.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert client.post("/accounts/login/", data).status_code == 200


def test_throttled_login_never_authenticates_blocked_passwords(client, actor, settings):
    settings.LOGIN_ATTEMPT_LIMIT = 1
    data = {"username": actor.username, "password": "wrong"}
    assert client.post("/accounts/login/", data).status_code == 200
    with patch("django.contrib.auth.forms.authenticate") as authenticate:
        for password in ("wrong", "test-password-for-fixtures"):
            response = client.post("/accounts/login/", {**data, "password": password})
            assert response.status_code == 429
            assert response["Retry-After"] == str(settings.LOGIN_ATTEMPT_WINDOW_SECONDS)
            assert not response.context["form"].is_bound
            assert not response.context["form"].errors
        authenticate.assert_not_called()
    assert "_auth_user_id" not in client.session


def test_the_address_counter_has_its_own_higher_limit(client, settings):
    settings.LOGIN_ATTEMPT_LIMIT = 1
    settings.LOGIN_ATTEMPT_IP_LIMIT = 2
    for username in ("first", "second"):
        data = {"username": username, "password": "wrong"}
        assert client.post("/accounts/login/", data).status_code == 200
    # The second attempt filled the shared address counter, so a fresh account is refused.
    fresh = {"username": "third", "password": "wrong"}
    assert client.post("/accounts/login/", fresh).status_code == 429


def test_a_throttled_wait_reports_the_remaining_window(client, actor, settings):
    settings.LOGIN_ATTEMPT_LIMIT = 1
    data = {"username": actor.username, "password": "wrong"}
    assert client.post("/accounts/login/", data).status_code == 200
    LoginAttempt.objects.update(expires_at=timezone.now() + timedelta(seconds=100))

    response = client.post("/accounts/login/", data)

    assert response.status_code == 429
    assert response["Retry-After"] == "100"


def test_a_verified_account_clears_its_own_counter(client, actor, settings):
    settings.LOGIN_ATTEMPT_LIMIT = 5
    for _ in range(4):
        data = {"username": actor.username, "password": "wrong"}
        assert client.post("/accounts/login/", data).status_code == 200

    signed_in = {"username": actor.username, "password": "test-password-for-fixtures"}
    assert client.post("/accounts/login/", signed_in).status_code == 302

    remaining = list(LoginAttempt.objects.values_list("key", flat=True))
    assert len(remaining) == 1, "the verified account's counter is reset, the address one is not"
    assert remaining[0] != username_key(actor.username)


def test_login_attempts_clears_one_account(client, actor, settings):
    settings.LOGIN_ATTEMPT_LIMIT = 1
    data = {"username": actor.username, "password": "wrong"}
    assert client.post("/accounts/login/", data).status_code == 200
    assert client.post("/accounts/login/", data).status_code == 429

    call_command("login_attempts", "--clear", "--username", actor.username)

    assert client.post("/accounts/login/", data).status_code == 200


def test_login_attempts_lists_and_clears_every_counter(client, settings):
    settings.LOGIN_ATTEMPT_LIMIT = 1
    client.post("/accounts/login/", {"username": "missing", "password": "wrong"})
    listed = StringIO()

    call_command("login_attempts", stdout=listed)
    call_command("login_attempts", "--clear")

    assert "2 sign-in attempt counters recorded" in listed.getvalue()
    assert not LoginAttempt.objects.exists()


def test_logout_is_post_and_csrf_protected(actor):
    client = Client(enforce_csrf_checks=True)
    client.force_login(actor)
    assert client.get("/accounts/logout/").status_code == 405
    assert client.post("/accounts/logout/").status_code == 403
    client.get("/settings/")
    token = client.cookies["csrftoken"].value
    assert client.post("/accounts/logout/", {"csrfmiddlewaretoken": token}).status_code == 302
    assert client.get("/").status_code == 302


def test_expired_post_keeps_input_without_writing(actor, wine):
    client = Client(enforce_csrf_checks=True)
    client.force_login(actor)
    client.get("/bottles/add/")
    csrf = client.cookies["csrftoken"].value
    Session.objects.all().delete()
    response = client.post(
        "/bottles/add/",
        {
            "csrfmiddlewaretoken": csrf,
            "wine": wine.pk,
            "quantity": "2",
            "notes": "Keep this text",
        },
    )
    assert response.status_code == 401
    assert "Keep this text" in response.content.decode()
    assert "Cache-Control" in response and response["Cache-Control"] == "no-store"
    assert Bottle.objects.count() == 0
    hx = client.post("/bottles/add/", {"csrfmiddlewaretoken": csrf}, HTTP_HX_REQUEST="true")
    assert hx.status_code == 401 and hx["HX-Retarget"] == "body"


def test_manual_wine_and_bottle_add_are_separate(client, actor, location):
    client.force_login(actor)
    response = client.post(
        "/wines/add/",
        {
            "name": "Example White",
            "wine_type": "white",
            "volume_ml": 750,
            "grapes_text": "Riesling, Pinot blanc",
        },
    )
    assert response.status_code == 302
    wine = Wine.objects.get()
    assert wine.grapes == ["Riesling", "Pinot blanc"] and wine.article_number is None
    assert wine.bottles.count() == 0
    data = {
        "token": str(uuid4()),
        "wine": wine.pk,
        "location": location.pk,
        "quantity": 2,
        "purchase_price": "0",
    }
    assert client.post("/bottles/add/", data).status_code == 302
    assert client.post("/bottles/add/", data).status_code == 302
    assert wine.bottles.count() == 2


def test_a_saved_addition_clears_the_draft_that_submitted_it(client, actor, wine, location):
    client.force_login(actor)
    token = uuid4()
    payload = {
        "token": str(token),
        "wine": wine.pk,
        "location": location.pk,
        "quantity": 1,
    }
    response = client.post("/bottles/add/", payload, follow=True)
    content = response.content.decode()
    # The browser drops a draft whose token the server reports as completed.
    assert content.count("data-completed-operation") == 1
    assert f'data-completed-operation="{token}"' in content
    # An edited retry carrying the same token saves a new operation and still clears that draft.
    retry = client.post("/bottles/add/", {**payload, "quantity": 2}, follow=True)
    retry_content = retry.content.decode()
    assert f'data-completed-operation="{token}"' in retry_content
    assert retry_content.count("data-completed-operation") == 2
    assert wine.bottles.count() == 3


def test_invalid_form_preserves_input(client, actor, wine):
    client.force_login(actor)
    response = client.post(
        "/bottles/add/",
        {
            "token": str(uuid4()),
            "wine": wine.pk,
            "quantity": -1,
            "vintage_year": 2021,
            "purchase_price": "129.50",
        },
    )
    assert response.status_code == 200
    assert response.context["form"].data["purchase_price"] == "129.50"
    assert response.context["form"].errors and wine.bottles.count() == 0


def test_archive_keeps_cellar_stock_and_restore(client, actor, stocked, wine):
    client.force_login(actor)
    url = f"/wines/{wine.pk}/retire/"
    assert client.get(url).context["action"] == "archive"
    for _ in range(2):
        assert client.post(url, {"action": "archive"}).status_code == 302
    wine.refresh_from_db()
    assert wine.archived
    assert wine in client.get("/").context["wines"]
    assert wine not in client.get("/wines/").context["wines"]
    assert wine in client.get("/wines/?archived=1").context["wines"]
    assert client.get(url).context["action"] == "restore"
    for _ in range(2):
        assert client.post(url, {"action": "restore"}).status_code == 302
    wine.refresh_from_db()
    assert not wine.archived


def test_unused_profile_can_be_deleted(client, actor, wine):
    client.force_login(actor)
    url = f"/wines/{wine.pk}/retire/"
    assert client.get(url).context["action"] == "delete"
    assert client.post(url, {"action": "delete"}).status_code == 302
    assert not Wine.objects.exists()


@pytest.mark.parametrize("action", [None, "toggle", "unknown"])
def test_wine_retirement_requires_an_explicit_action(client, actor, stocked, wine, action):
    client.force_login(actor)
    data = {} if action is None else {"action": action}
    assert client.post(f"/wines/{wine.pk}/retire/", data).status_code == 400
    wine.refresh_from_db()
    assert not wine.archived and wine.bottles.count() == 2


@pytest.mark.parametrize("review_before_confirmation", [True, False])
def test_review_history_archives_a_zero_bottle_profile(
    client, actor, wine, review_before_confirmation
):
    client.force_login(actor)
    url = f"/wines/{wine.pk}/retire/"

    def review():
        return append_review(
            token=uuid4(),
            actor=actor,
            wine_id=wine.pk,
            date=timezone.localdate(),
            score=None,
            notes="Keep this tasting history",
        )

    if review_before_confirmation:
        operation = review()
    confirmation = client.get(url)
    assert confirmation.context["used"] == review_before_confirmation
    action = confirmation.context["action"]
    assert action == ("archive" if review_before_confirmation else "delete")
    if not review_before_confirmation:
        operation = review()
    for _ in range(2):
        assert client.post(url, {"action": action}).status_code == 302
    wine.refresh_from_db()
    assert wine.archived and wine.bottles.count() == 0
    assert wine.reviews.get().operation_id == operation.pk
    assert wine.reviews.get().notes == "Keep this tasting history"


def test_profile_edit_preserves_concurrent_archive(wine):
    form = WineForm({"name": "Edited", "wine_type": "red", "volume_ml": 750}, instance=wine)
    assert form.is_valid()
    Wine.objects.filter(pk=wine.pk).update(archived=True)
    form.save()
    wine.refresh_from_db()
    assert wine.archived and wine.name == "Edited"


def test_the_profile_form_edits_the_provider_tasting_data(wine):
    form = WineForm(
        {
            "name": "Example Red",
            "wine_type": wine.Type.RED,
            "volume_ml": 750,
            "taste_group": "Mjukt & Bärigt",
            "packaging": "Flaska",
            "colour": "Röd färg.",
            "aroma": "Bärig doft.",
            "taste": "Bärig smak.",
            "serving": "Serveras vid cirka 16°C.",
            "alcohol_percentage": "13.5",
            "sugar_g_per_100ml": "0.7",
            "taste_clock_body": 5,
            "taste_clock_roughness": 5,
            "taste_clock_fruitacid": "",
        },
        instance=wine,
    )
    assert form.is_valid(), form.errors
    form.save()
    wine.refresh_from_db()
    assert wine.aroma == "Bärig doft." and wine.taste_group == "Mjukt & Bärigt"
    assert wine.colour == "Röd färg." and wine.packaging == "Flaska"
    assert str(wine.alcohol_percentage) == "13.5" and str(wine.sugar_g_per_100ml) == "0.7"
    # A blank scale was never recorded, so it is absent rather than zero.
    assert wine.taste_clocks == {"body": 5, "roughness": 5}


@pytest.mark.parametrize("value", [13, -1])
def test_a_taste_scale_outside_its_range_is_rejected(wine, value):
    form = WineForm(
        {
            "name": "Example Red",
            "wine_type": wine.Type.RED,
            "volume_ml": 750,
            "taste_clock_body": value,
        },
        instance=wine,
    )
    assert not form.is_valid() and "taste_clock_body" in form.errors


def test_the_import_form_leaves_the_tasting_profile_to_the_provider():
    form = ImportWineForm()
    assert "aroma" not in form.fields and form.taste_clock_fields() == []


@pytest.mark.parametrize("archived", [True, False])
def test_location_rename_preserves_concurrent_archive_or_restore(actor, location, archived):
    location.archived = not archived
    location.save(update_fields=["archived"])
    form = LocationForm({"name": "Renamed rack"}, instance=location)
    assert form.is_valid()
    retire_location(
        token=uuid4(),
        actor=actor,
        location_id=location.pk,
        action="archive" if archived else "restore",
    )
    form.save()
    location.refresh_from_db()
    assert location.archived == archived and location.name == "Renamed rack"


def test_stale_bottle_edit_offers_discard_and_reload(client, actor, stocked, wine, location):
    client.force_login(actor)
    bottle = wine.bottles.first()
    url = f"/bottles/{bottle.pk}/edit/?location={location.pk}"
    data = {
        "token": str(uuid4()),
        "version": 0,
        "location": location.pk,
        "vintage_year": 2021,
        "purchase_price": "0",
    }
    edit_bottle(
        token=uuid4(),
        actor=actor,
        bottle_id=bottle.pk,
        version=0,
        location_id=location.pk,
        vintage_year=2023,
        purchase_price=None,
    )
    response = client.post(url, data)
    assert response.status_code == 200 and response.context["stale_draft"]
    assert response.context["form"].data["purchase_price"] == "0"
    assert f'href="{url}" data-discard-draft' in response.content.decode()
    assert not InventoryOperation.objects.filter(token=data["token"]).exists()
    bottle.refresh_from_db()
    assert bottle.version == 1 and bottle.vintage_year == 2023 and bottle.purchase_price is None
    reloaded = client.get(url)
    assert reloaded.context["form"].initial["version"] == 1
    assert not reloaded.context["stale_draft"]
    assert client.post(url, {**data, "version": 1, "token": str(uuid4())}).status_code == 302
    bottle.refresh_from_db()
    assert bottle.version == 2 and bottle.purchase_price == 0


@pytest.mark.parametrize("action", ["consume", "move"])
def test_empty_archived_location_remains_valid_after_write_and_retry(
    client, actor, addition, wine, location, action
):
    client.force_login(actor)
    add_bottles(**{**addition, "quantity": 1})
    bottle = wine.bottles.get()
    retire_location(token=uuid4(), actor=actor, location_id=location.pk, action="archive")
    if action == "consume":
        url = f"/wines/{wine.pk}/consume/?location={location.pk}"
        data = {"token": str(uuid4()), "bottle_id": bottle.pk}
    else:
        target = Location.objects.create(name="Basement")
        url = f"/bottles/{bottle.pk}/edit/?location={location.pk}"
        data = {
            "token": str(uuid4()),
            "version": 0,
            "location": target.pk,
            "vintage_year": 2021,
            "purchase_price": "129.50",
        }
    for _ in range(2):
        response = client.post(url, data, follow=True)
        assert response.status_code == 200
        assert response.context["scope"] == str(location.pk)
        assert response.redirect_chain
    assert InventoryOperation.objects.filter(token=data["token"]).get().events.count() == 1
    empty = client.get(f"/?location={location.pk}")
    assert empty.status_code == 200 and empty.context["bottle_count"] == 0
    assert location in empty.context["locations"]
    assert location not in client.get("/").context["locations"]
    assert client.get(f"/?location={location.pk + 1000}").status_code == 404


@pytest.mark.parametrize("archived_records", [("wine",), ("location",), ("wine", "location")])
def test_committed_addition_replays_after_archiving_choices(
    client, actor, wine, location, archived_records
):
    client.force_login(actor)
    data = {
        "token": str(uuid4()),
        "wine": wine.pk,
        "location": location.pk,
        "quantity": 2,
        "purchase_price": "0",
    }
    assert client.post("/bottles/add/", data).status_code == 302
    if "wine" in archived_records:
        assert client.post(f"/wines/{wine.pk}/retire/", {"action": "archive"}).status_code == 302
    if "location" in archived_records:
        retire_location(token=uuid4(), actor=actor, location_id=location.pk, action="archive")
    assert client.post("/bottles/add/", data).status_code == 302
    new_addition = client.post("/bottles/add/", {**data, "token": str(uuid4())})
    assert new_addition.status_code == 200 and new_addition.context["form"].errors
    altered_replay = client.post("/bottles/add/", {**data, "quantity": 3})
    assert altered_replay.status_code == 200 and altered_replay.context["form"].non_field_errors()
    assert InventoryOperation.objects.filter(kind="add").count() == 1
    assert InventoryEvent.objects.filter(reason="add").count() == wine.bottles.count() == 2
    fresh_form = client.get("/bottles/add/").context["form"]
    if "wine" in archived_records:
        assert wine not in fresh_form.fields["wine"].queryset
    if "location" in archived_records:
        assert location not in fresh_form.fields["location"].queryset


def test_default_interface_is_swedish(client, actor):
    client.force_login(actor)
    page = client.get("/", HTTP_ACCEPT_LANGUAGE="en-US,en;q=0.9").content.decode()
    assert "Källare" in page and "Lägg till flaskor" in page


def test_expired_consumption_returns_to_a_get_page(client, actor, wine):
    client.force_login(actor)
    Session.objects.all().delete()
    response = client.post(f"/wines/{wine.pk}/consume/?location=all", {"token": str(uuid4())})
    assert response.status_code == 401
    assert response.context["login_url"] == "/accounts/login/?next=%2F%3Flocation%3Dall"


def test_expired_default_location_returns_to_settings(client, actor, location):
    client.force_login(actor)
    Session.objects.all().delete()

    response = client.post("/settings/default-location/", {"default_location": location.pk})

    assert response.status_code == 401
    assert response.context["login_url"] == "/accounts/login/?next=%2Fsettings%2F"
    assert not UserCellarSettings.objects.filter(user=actor).exists()
    login = client.post(
        response.context["login_url"],
        {"username": actor.username, "password": "test-password-for-fixtures"},
    )
    assert login.status_code == 302 and login.url == "/settings/"
    assert client.get(login.url).status_code == 200


def test_two_accounts_share_inventory(client, django_user_model, stocked):
    other = django_user_model.objects.create_user("second-account")
    client.force_login(other)
    assert client.get("/").context["bottle_count"] == 2


def test_account_bootstrap_and_password_recovery(django_user_model):
    with patch(
        "core.management.commands.setup_account.getpass", return_value="valid-test-secret-91827"
    ):
        call_command("setup_account", "new-account")
    user = django_user_model.objects.get(username="new-account")
    assert user.check_password("valid-test-secret-91827") and not user.is_staff
    with patch(
        "core.management.commands.setup_account.getpass", return_value="recovery-secret-91827"
    ):
        call_command("setup_account", "new-account", reset=True)
    user.refresh_from_db()
    assert user.check_password("recovery-secret-91827")


def test_password_change_keeps_authenticated_session(client, actor):
    client.force_login(actor)
    response = client.post(
        "/accounts/password/",
        {
            "old_password": "test-password-for-fixtures",
            "new_password1": "replacement-secret-1928",
            "new_password2": "replacement-secret-1928",
        },
    )
    assert response.status_code == 302
    actor.refresh_from_db()
    assert actor.check_password("replacement-secret-1928")
    assert client.get("/").status_code == 200


def test_settings_separates_active_and_archived_locations(client, actor):
    active = Location.objects.create(name="Active Shelf")
    archived = Location.objects.create(name="Old Shelf", archived=True)
    client.force_login(actor)
    response = client.get("/settings/")
    assert list(response.context["active_locations"]) == [active]
    assert list(response.context["archived_locations"]) == [archived]
    html = response.content.decode()
    assert "Arkiverade platser (1)" in html


def test_store_search_returns_htmx_partial_and_handles_provider_errors(client, actor):
    from integrations.systembolaget.client import ProviderError, Store

    client.force_login(actor)
    with patch(
        "cellar.views.systembolaget.search_stores",
        return_value=(Store(site_id="0102", name="Central", city="Stockholm"),),
    ):
        hx = client.get("/settings/store/search/?store_q=Central", HTTP_HX_REQUEST="true")
        assert hx.status_code == 200
        body = hx.content.decode()
        assert "0102" in body and "Central" in body and "<html" not in body
        full = client.get("/settings/store/search/?store_q=Central")
        assert full.status_code == 200 and "<html" in full.content.decode()

    with patch(
        "cellar.views.systembolaget.search_stores", side_effect=ProviderError("unavailable")
    ):
        err = client.get("/settings/store/search/?store_q=Central", HTTP_HX_REQUEST="true")
        assert err.status_code == 200
        err_html = err.content.decode()
        assert "notice error" in err_html
        assert "butiken manuellt" in err_html and "vinet manuellt" not in err_html


def test_timeline_shows_concise_diffs_without_collapsibles(client, actor, stocked, wine):
    bottle = wine.bottles.first()
    new_location = Location.objects.create(name="Upper rack")
    edit_bottle(
        token=uuid4(),
        actor=actor,
        bottle_id=bottle.pk,
        version=bottle.version,
        location_id=new_location.pk,
        vintage_year=2022,
        purchase_price=321,
    )
    client.force_login(actor)
    response = client.get("/timeline/?action=correct")
    assert response.status_code == 200
    html = response.content.decode()
    assert "<details" not in html
    assert "2×" not in html
    assert f"#{bottle.pk}" in html
    entry = response.context["entries"][0]
    assert entry["count"] == 1 and entry["bottle_id"] == bottle.pk
    diff_labels = {label for label, _before, _after in entry["diffs"]}
    assert len(diff_labels) == 3
    assert "2022" in html and "Upper rack" in html and "321" in html


def test_timeline_renders_legacy_non_vintage_payloads(client, actor, stocked):
    for event in stocked.events.all():
        event.current = {**event.current, "vintage_kind": "non_vintage", "vintage_year": None}
        event.save(update_fields=["current"])
    client.force_login(actor)
    response = client.get("/timeline/")
    assert response.status_code == 200
    assert "Utan årgång" in response.content.decode()


def test_quick_review_from_detail_and_wines_return_to_origin(
    client, actor, wine, django_user_model
):
    client.force_login(actor)
    detail_html = client.get(f"/wines/{wine.pk}/").content.decode()
    assert 'name="return_to" value="detail"' in detail_html
    # A wine with no provider data keeps the page free of an empty tasting section.
    assert "Från Systembolaget" not in detail_html
    from_detail = client.post(
        f"/wines/{wine.pk}/reviews/add/",
        {
            "token": str(uuid4()),
            "date": "2026-12-14",
            "score": "3.0",
            "notes": "",
            "return_to": "detail",
        },
    )
    assert from_detail.status_code == 302
    assert from_detail.url.startswith(f"/wines/{wine.pk}/")

    other = django_user_model.objects.create_user("other-reviewer")
    other_client = Client()
    other_client.force_login(other)
    from_wines = other_client.post(
        f"/wines/{wine.pk}/reviews/add/?q=Example",
        {
            "token": str(uuid4()),
            "date": "2026-12-14",
            "score": "3.5",
            "notes": "",
            "return_to": "wines",
        },
    )
    assert from_wines.status_code == 302
    assert from_wines.url == "/wines/?q=Example"
    assert wine.reviews.count() == 2

    viewer = django_user_model.objects.create_user("review-viewer")
    client.force_login(viewer)
    wines_html = client.get("/wines/").content.decode()
    assert 'data-current-score="3.5"' in wines_html
    assert 'style="--rating:' not in wines_html
    assert wines_html.count('class="star is-full"') == 3


def test_noop_bottle_edit_still_shows_snapshot_in_timeline(client, actor, stocked, wine):
    bottle = wine.bottles.first()
    edit_bottle(
        token=uuid4(),
        actor=actor,
        bottle_id=bottle.pk,
        version=bottle.version,
        location_id=bottle.location_id,
        vintage_year=bottle.vintage_year,
        purchase_price=bottle.purchase_price,
    )
    client.force_login(actor)
    response = client.get("/timeline/?action=correct")
    entry = response.context["entries"][0]
    assert entry["diffs"] == []
    assert entry["snapshot"] != ""


def test_add_bottle_from_wines_preselects_wine_and_returns_to_wines(client, actor, wine):
    client.force_login(actor)
    page = client.get(f"/bottles/add/?wine={wine.pk}&from=wines&q=Example")
    assert page.status_code == 200
    assert page.context["form"].initial["wine"] == wine.pk
    assert page.context["back_url"] == "/wines/?q=Example"


def test_the_detail_page_shows_the_provider_tasting_profile(client, actor, wine):
    from decimal import Decimal

    wine.alcohol_percentage = Decimal("12.5")
    wine.sugar_g_per_100ml = Decimal("0.7")
    wine.taste_group = "Mjukt & Bärigt"
    wine.packaging = "Lättare glasflaska"
    wine.colour = "Röd färg."
    wine.aroma = "Bärig doft med inslag av fat."
    wine.taste = "Bärig smak med inslag av fat."
    wine.serving = "Serveras vid cirka 16 grader."
    wine.taste_clocks = {"body": 5, "roughness": 5, "fruitacid": 9}
    wine.is_organic = True
    wine.save()
    client.force_login(actor)
    content = client.get(f"/wines/{wine.pk}/").content.decode()
    assert "Från Systembolaget" in content
    assert "Smakgrupp" in content and "Mjukt &amp; Bärigt" in content
    assert "12,5" in content and "0,7" in content
    assert "Lättare glasflaska" in content
    assert "Röd färg." in content and "Bärig doft med inslag av fat." in content
    assert "Ekologiskt" in content
    # The taste scales are labelled and scaled, so 9 of 12 renders as a meter.
    assert "Fyllighet" in content and "Strävhet" in content and "Fruktsyra" in content
    assert 'max="12"' in content and 'value="9"' in content
