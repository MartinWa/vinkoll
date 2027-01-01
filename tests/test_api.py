"""The HTTP API: bearer auth, the JSON envelope, every endpoint and its errors."""

import io
import json
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from django.contrib.staticfiles.finders import find as find_static
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.utils import timezone
from PIL import Image

from api.routers.wines import EMBEDDED_LIST_LIMIT
from cellar.forms import WineForm
from cellar.images import save_wine_form
from cellar.models import Bottle, InventoryOperation, Location, Review, Wine
from cellar.services import add_bottles
from core.tokens import issue
from integrations.systembolaget import client as systembolaget
from integrations.systembolaget.client import Product, ProviderError

pytestmark = pytest.mark.django_db


def post_json(client, url, body, **extra):
    return client.post(url, data=json.dumps(body), content_type="application/json", **extra)


def patch_json(client, url, body, **extra):
    return client.patch(url, data=json.dumps(body), content_type="application/json", **extra)


def assert_envelope(body):
    assert set(body) >= {"contract_version", "generated_at"}
    assert body["contract_version"] == "1.0"


def assert_error(response, status, code):
    assert response.status_code == status
    assert response["Content-Type"].startswith("application/json")
    body = response.json()
    assert set(body) == {"contract_version", "generated_at", "error"}
    assert set(body["error"]) == {"code", "message", "details"}
    assert body["error"]["code"] == code
    return body


@pytest.fixture
def api_token(actor):
    return issue(actor, "test script")


@pytest.fixture
def api_client(client, api_token):
    _, secret = api_token
    client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {secret}"
    return client


def make_product(**overrides):
    values = {
        "product_id": "p1",
        "article_number": "1234567",
        "short_number": "1234",
        "name": "Provider Red",
        "producer": "Provider Estate",
        "category": "Vin",
        "type": "Rött vin",
        "volume_ml": 750,
        "vintage": 2019,
        "grapes": ("Syrah",),
        "price": Decimal("149.00"),
        "image_url": "",
        "country": "Frankrike",
        "origin": "Rhône",
        "taste_group": "Fruktigt",
        "packaging": "Flaska",
        "colour": "Röd",
        "taste": "Smak",
        "serving": "Servering",
        "alcohol": Decimal("13.5"),
        "sugar_g_per_100ml": Decimal("0.3"),
        "taste_clocks": (("body", 7),),
        "is_organic": True,
        "is_discontinued": False,
    }
    values.update(overrides)
    return Product(**values)


# --- Authentication --------------------------------------------------------


def test_a_missing_token_gets_the_json_401_envelope(client):
    response = client.get("/api/v1/me")
    body = assert_error(response, 401, "invalid_credentials")
    assert response["WWW-Authenticate"] == "Bearer"
    assert b"<html" not in response.content.lower()
    assert body["error"]["message"]


@pytest.mark.parametrize(
    "header",
    ["", "Bearer", "Token abc123", "Bearer not-a-real-secret", "bearer wrong"],
)
def test_a_malformed_or_wrong_token_gets_401(client, header):
    response = client.get("/api/v1/me", HTTP_AUTHORIZATION=header)
    assert_error(response, 401, "invalid_credentials")


def test_a_revoked_token_gets_401(api_client, api_token):
    token, _ = api_token
    token.revoked_at = timezone.now()
    token.save()
    assert_error(api_client.get("/api/v1/me"), 401, "invalid_credentials")


def test_an_expired_token_gets_401(api_client, api_token):
    token, _ = api_token
    token.expires_at = timezone.now() - timedelta(seconds=1)
    token.save()
    assert_error(api_client.get("/api/v1/me"), 401, "invalid_credentials")


def test_an_inactive_owner_gets_401(api_client, actor):
    actor.is_active = False
    actor.save()
    assert_error(api_client.get("/api/v1/me"), 401, "invalid_credentials")


def test_the_login_middleware_leaves_api_paths_to_the_bearer_auth(client):
    # An unauthenticated API request gets the JSON 401, not the login redirect,
    # while the UI still redirects to the login page.
    response = client.get("/api/v1/me")
    assert response.status_code == 401
    assert response["Content-Type"].startswith("application/json")

    response = client.post("/api/v1/wines", data="{}", content_type="application/json")
    assert response.status_code == 401
    assert response["Content-Type"].startswith("application/json")
    assert b"<html" not in response.content.lower()

    ui = client.get("/")
    assert ui.status_code == 302
    assert ui.url.startswith("/accounts/login/?next=")


# --- Envelope and meta -----------------------------------------------------


def test_me_reports_the_token_owner_and_its_name(api_client, actor, api_token):
    token, secret = api_token
    response = api_client.get("/api/v1/me")
    assert response.status_code == 200
    body = response.json()
    assert_envelope(body)
    assert body["username"] == actor.username
    assert body["token_name"] == "test script"
    assert body["token_prefix"] == secret[:8]


def test_responses_carry_no_store(api_client):
    response = api_client.get("/api/v1/wines")
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]


def test_the_docs_accept_a_bearer_token_or_a_session_but_not_anonymous(api_client, actor):
    anonymous = Client()
    assert_error(anonymous.get("/api/v1/docs"), 401, "invalid_credentials")
    assert_error(anonymous.get("/api/v1/openapi.json"), 401, "invalid_credentials")

    assert api_client.get("/api/v1/docs").status_code == 200
    assert api_client.get("/api/v1/openapi.json").status_code == 200

    anonymous.force_login(actor)
    assert anonymous.get("/api/v1/docs").status_code == 200
    assert anonymous.get("/api/v1/openapi.json").status_code == 200


def test_the_api_root_and_unknown_paths_answer_with_the_envelope(api_client):
    root = api_client.get("/api/v1/")
    assert root.status_code == 200
    assert_envelope(root.json())

    not_found = api_client.get("/api/v1/nope")
    assert_error(not_found, 404, "not_found")
    assert not_found.json()["error"]["message"] == "Resource not found"

    not_allowed = api_client.delete("/api/v1/wines")
    assert_error(not_allowed, 405, "method_not_allowed")
    assert not_allowed.json()["error"]["message"] == "Method not allowed"


# --- Reads -------------------------------------------------------------------


def test_wines_list_filters_and_counts(api_client, wine, location, actor):
    archived = Wine.objects.create(name="Old Wine", archived=True)
    add_bottles(
        token=uuid4(),
        actor=actor,
        wine_id=wine.pk,
        location_id=location.pk,
        quantity=3,
        vintage_year=2020,
        purchase_price=None,
    )

    body = api_client.get("/api/v1/wines").json()
    assert_envelope(body)
    assert body["count"] == 1
    assert body["items"][0]["id"] == wine.pk
    assert body["items"][0]["available_bottles"] == 3

    body = api_client.get("/api/v1/wines?archived=true").json()
    assert [item["id"] for item in body["items"]] == [archived.pk]

    body = api_client.get("/api/v1/wines?q=example").json()
    assert body["count"] == 1
    assert api_client.get("/api/v1/wines?q=nosuchthing").json()["count"] == 0


def test_wine_detail_includes_bottles_and_reviews(api_client, stocked, addition):
    wine = Wine.objects.get(pk=addition["wine_id"])
    post_json(
        api_client,
        f"/api/v1/wines/{wine.pk}/reviews",
        {"date": "2026-01-15", "score": 4.0, "notes": "Tasty"},
    )

    response = api_client.get(f"/api/v1/wines/{wine.pk}")
    assert response.status_code == 200
    body = response.json()
    assert_envelope(body)
    assert body["wine"]["id"] == wine.pk
    assert body["wine"]["available_bottles"] == 2
    assert len(body["bottles"]) == 2
    bottle = body["bottles"][0]
    assert set(bottle) >= {
        "id",
        "state",
        "version",
        "vintage_year",
        "location_id",
        "location_name",
        "purchase_price",
    }
    assert bottle["state"] == "available"
    assert bottle["purchase_price"] == "129.50"
    assert len(body["reviews"]) == 1
    assert body["reviews"][0]["score"] == "4.0"


def test_bottle_list_filters(api_client, stocked, addition, location):
    wine_id = addition["wine_id"]
    other = Wine.objects.create(name="Other")
    add_bottles(
        token=uuid4(),
        actor=addition["actor"],
        wine_id=other.pk,
        location_id=None,
        quantity=1,
        vintage_year=None,
        purchase_price=None,
    )

    body = api_client.get(f"/api/v1/bottles?wine_id={wine_id}").json()
    assert body["count"] == 2
    assert {item["wine_id"] for item in body["items"]} == {wine_id}

    body = api_client.get("/api/v1/bottles?state=available").json()
    assert body["count"] == 3
    assert api_client.get("/api/v1/bottles?state=consumed").json()["count"] == 0
    assert_error(api_client.get("/api/v1/bottles?state=bogus"), 422, "validation_error")

    body = api_client.get(f"/api/v1/bottles?location_id={location.pk}").json()
    assert body["count"] == 2


def test_locations_list_includes_the_archived_flag(api_client, location):
    Location.objects.create(name="Cellar", archived=True)
    body = api_client.get("/api/v1/locations").json()
    assert_envelope(body)
    assert body["count"] == 2
    by_name = {item["name"]: item for item in body["items"]}
    assert by_name["Wine rack"]["archived"] is False
    assert by_name["Cellar"]["archived"] is True


def test_reviews_list_is_newest_first_and_filters_by_wine(
    api_client, wine, actor, django_user_model
):
    other = Wine.objects.create(name="Other")
    other_actor = django_user_model.objects.create_user("other-reviewer")
    _, secret = issue(other_actor, "other reviewer")
    other_client = Client()
    other_client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {secret}"
    for client, target, notes in (
        (api_client, wine, "first"),
        (api_client, other, "second"),
        (other_client, wine, "third"),
    ):
        response = post_json(
            client,
            f"/api/v1/wines/{target.pk}/reviews",
            {"date": "2026-01-15", "score": None, "notes": notes},
        )
        assert response.status_code == 200

    body = api_client.get("/api/v1/reviews").json()
    assert [item["notes"] for item in body["items"]] == ["third", "second", "first"]
    assert body["items"][0]["author"] == other_actor.username

    body = api_client.get(f"/api/v1/reviews?wine_id={wine.pk}").json()
    assert [item["notes"] for item in body["items"]] == ["third", "first"]


def test_a_second_review_by_the_same_api_user_is_rejected(api_client, wine):
    url = f"/api/v1/wines/{wine.pk}/reviews"
    payload = {"date": "2026-01-15", "score": 4.0, "notes": "First"}
    assert post_json(api_client, url, payload).status_code == 200

    assert_error(
        post_json(api_client, url, {**payload, "notes": "Second"}),
        422,
        "validation_error",
    )
    assert Review.objects.filter(wine=wine).count() == 1
    assert Review.objects.get(wine=wine).notes == "First"


def test_timeline_is_newest_first_with_operation_details(api_client, stocked, addition, actor):
    body = api_client.get("/api/v1/timeline").json()
    assert_envelope(body)
    assert body["count"] == 2
    event = body["items"][0]
    assert event["kind"] == "add"
    assert event["actor"] == actor.username
    assert event["reason"] == "add"
    assert event["wine_id"] == addition["wine_id"]
    assert event["current"]["state"] == "available"
    assert event["previous"] == {}
    assert body["items"][0]["id"] > body["items"][1]["id"]


def test_pagination_bounds_are_validated(api_client, wine):
    assert_error(api_client.get("/api/v1/wines?limit=0"), 422, "validation_error")
    assert_error(api_client.get("/api/v1/wines?limit=101"), 422, "validation_error")
    assert_error(api_client.get("/api/v1/wines?offset=-1"), 422, "validation_error")

    for _ in range(3):
        Wine.objects.create(name=f"Bulk {_}")
    body = api_client.get("/api/v1/wines?limit=2&offset=1").json()
    assert body["count"] == 4
    assert len(body["items"]) == 2
    assert body["limit"] == 2
    assert body["offset"] == 1


# --- Writes ------------------------------------------------------------------


def test_create_wine_maps_the_payload_and_saves(api_client):
    response = post_json(
        api_client,
        "/api/v1/wines",
        {
            "name": "Created Red",
            "producer": "Estate",
            "wine_type": "red",
            "grapes": ["Syrah", "Grenache"],
            "volume_ml": 750,
            "vintage_year": 2020,
            "article_number": "1234",
            "alcohol_percentage": 13.5,
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert_envelope(body)
    assert body["wine"]["grapes"] == ["Syrah", "Grenache"]
    assert body["wine"]["vintage_year"] == 2020
    assert body["bottles"] == [] and body["reviews"] == []

    wine = Wine.objects.get(name="Created Red")
    assert wine.grapes == ["Syrah", "Grenache"]
    assert wine.vintage_year == 2020
    assert wine.article_number == "1234"
    assert wine.alcohol_percentage == Decimal("13.5")
    assert wine.search_text


def test_create_wine_validation_returns_422_with_field_errors(api_client):
    body = assert_error(
        post_json(api_client, "/api/v1/wines", {"producer": "No name"}),
        422,
        "validation_error",
    )
    assert any("name" in str(error["loc"]) for error in body["error"]["details"])

    # Unknown keys are rejected, not ignored.
    assert_error(
        post_json(api_client, "/api/v1/wines", {"name": "X", "bogus": 1}),
        422,
        "validation_error",
    )

    # Form-level errors come back per field.
    body = assert_error(
        post_json(api_client, "/api/v1/wines", {"name": "X", "article_number": "abc"}),
        422,
        "validation_error",
    )
    assert "article_number" in body["error"]["details"]


def test_import_wine_saves_the_provider_profile(api_client, monkeypatch):
    monkeypatch.setattr(systembolaget, "product", lambda article: make_product())
    monkeypatch.setattr(systembolaget, "product_aroma", lambda article: "Doft")

    response = post_json(api_client, "/api/v1/wines/import", {"article_number": "1234567"})
    assert response.status_code == 201
    body = response.json()
    assert body["wine"]["name"] == "Provider Red"
    assert body["wine"]["retail_price"] == "149.00"
    assert body["wine"]["vintage_year"] == 2019

    wine = Wine.objects.get(article_number="1234567")
    assert wine.producer == "Provider Estate"
    assert wine.retail_price == Decimal("149.00")
    assert wine.vintage_year == 2019
    assert wine.retail_price_source == "Systembolaget"
    assert wine.aroma == "Doft"
    assert wine.taste_clocks == {"body": 7}
    assert wine.is_organic is True


def test_import_wine_refuses_a_duplicate_article(api_client, monkeypatch):
    monkeypatch.setattr(systembolaget, "product", lambda article: make_product())
    monkeypatch.setattr(systembolaget, "product_aroma", lambda article: "")
    post_json(api_client, "/api/v1/wines/import", {"article_number": "1234567"})

    body = assert_error(
        post_json(api_client, "/api/v1/wines/import", {"article_number": "1234567"}),
        409,
        "already_imported",
    )
    assert body["error"]["details"]["wine_id"]


def test_import_wine_reports_an_unknown_article(api_client, monkeypatch):
    monkeypatch.setattr(systembolaget, "product", lambda article: None)
    assert_error(
        post_json(api_client, "/api/v1/wines/import", {"article_number": "9999999"}),
        404,
        "not_found",
    )


def test_import_wine_reports_a_provider_outage(api_client, monkeypatch):
    def unavailable(article):
        raise ProviderError("unavailable")

    monkeypatch.setattr(systembolaget, "product", unavailable)
    body = assert_error(
        post_json(api_client, "/api/v1/wines/import", {"article_number": "9999999"}),
        502,
        "provider_error",
    )
    assert body["error"]["details"] == {"reason": "unavailable"}


def test_import_wine_reports_rate_limiting(api_client, monkeypatch):
    def limited(article):
        raise ProviderError("rate_limited")

    monkeypatch.setattr(systembolaget, "product", limited)
    assert_error(
        post_json(api_client, "/api/v1/wines/import", {"article_number": "9999999"}),
        429,
        "provider_error",
    )


def test_import_wine_rejects_a_non_numeric_article(api_client):
    assert_error(
        post_json(api_client, "/api/v1/wines/import", {"article_number": "abc"}),
        422,
        "invalid_article",
    )


def test_add_bottles_writes_a_service_receipt_for_the_actor(api_client, wine, location, actor):
    response = post_json(
        api_client,
        f"/api/v1/wines/{wine.pk}/bottles",
        {
            "location_id": location.pk,
            "quantity": 2,
            "vintage_year": 2021,
            "purchase_price": "129.50",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert_envelope(body)
    assert body["operation"]["kind"] == "add"
    assert len(body["bottle_ids"]) == 2

    # The web UI and the API share one receipt log.
    operation = InventoryOperation.objects.get(token=body["operation"]["token"])
    assert operation.actor == actor
    assert operation.kind == "add"
    assert Bottle.objects.filter(wine=wine, state="available").count() == 2


def test_an_idempotency_key_replay_changes_nothing(api_client, wine, location):
    key = "11111111-1111-4111-8111-111111111111"
    payload = {"location_id": location.pk, "quantity": 2}

    first = post_json(
        api_client, f"/api/v1/wines/{wine.pk}/bottles", payload, HTTP_IDEMPOTENCY_KEY=key
    )
    second = post_json(
        api_client, f"/api/v1/wines/{wine.pk}/bottles", payload, HTTP_IDEMPOTENCY_KEY=key
    )

    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["operation"]["token"] == second.json()["operation"]["token"]
    assert Bottle.objects.count() == 2
    assert InventoryOperation.objects.count() == 1


def test_an_invalid_idempotency_key_is_rejected(api_client, wine):
    assert_error(
        post_json(
            api_client,
            f"/api/v1/wines/{wine.pk}/bottles",
            {"quantity": 1},
            HTTP_IDEMPOTENCY_KEY="not-a-uuid",
        ),
        400,
        "invalid_idempotency_key",
    )


def test_consume_bottle(api_client, stocked, addition):
    response = post_json(api_client, f"/api/v1/wines/{addition['wine_id']}/consume", {})
    assert response.status_code == 200
    body = response.json()
    assert body["operation"]["kind"] == "consume"
    assert len(body["bottle_ids"]) == 1
    assert Bottle.objects.filter(state="consumed").count() == 1
    assert Bottle.objects.filter(state="available").count() == 1


def test_consume_with_several_groups_asks_which_one(api_client, stocked, addition, actor, location):
    add_bottles(
        token=uuid4(),
        actor=actor,
        wine_id=addition["wine_id"],
        location_id=location.pk,
        quantity=1,
        vintage_year=2023,
        purchase_price=None,
    )
    body = assert_error(
        post_json(api_client, f"/api/v1/wines/{addition['wine_id']}/consume", {}),
        409,
        "choose_bottle_group",
    )
    groups = body["error"]["details"]
    assert {group["vintage_year"] for group in groups} == {2021, 2023}
    assert all(group["bottle_ids"] for group in groups)


def test_consume_without_available_bottles_is_a_domain_error(api_client, wine):
    assert_error(
        post_json(api_client, f"/api/v1/wines/{wine.pk}/consume", {}), 422, "validation_error"
    )


def test_edit_bottle_and_the_stale_version_conflict(api_client, stocked, addition, location):
    bottle = Bottle.objects.filter(state="available").first()

    response = patch_json(
        api_client,
        f"/api/v1/bottles/{bottle.pk}",
        {
            "version": bottle.version,
            "location_id": location.pk,
            "vintage_year": None,
            "purchase_price": "99.90",
        },
    )
    assert response.status_code == 200
    assert response.json()["operation"]["kind"] == "edit"
    bottle.refresh_from_db()
    assert bottle.version == 1
    assert bottle.vintage_year is None
    assert str(bottle.purchase_price) == "99.90"

    # Replaying the old version is a conflict, not a silent overwrite.
    body = assert_error(
        patch_json(
            api_client,
            f"/api/v1/bottles/{bottle.pk}",
            {
                "version": 0,
                "location_id": location.pk,
                "vintage_year": None,
                "purchase_price": "99.90",
            },
        ),
        409,
        "stale_bottle",
    )
    assert body["error"]["message"]


def test_remove_bottle(api_client, stocked):
    bottle = Bottle.objects.filter(state="available").first()
    response = post_json(
        api_client,
        f"/api/v1/bottles/{bottle.pk}/remove",
        {"version": bottle.version, "reason": "gift"},
    )
    assert response.status_code == 200
    assert response.json()["operation"]["kind"] == "remove"
    bottle.refresh_from_db()
    assert bottle.state == "removed"

    # Re-removing with a valid payload reaches the service's domain error:
    # the bottle is no longer available, so the version check fails.
    bottle.refresh_from_db()
    assert_error(
        post_json(
            api_client,
            f"/api/v1/bottles/{bottle.pk}/remove",
            {"version": bottle.version, "reason": "loss"},
        ),
        409,
        "stale_bottle",
    )

    # An unknown reason is still rejected by the input schema.
    assert_error(
        post_json(
            api_client,
            f"/api/v1/bottles/{bottle.pk}/remove",
            {"version": bottle.version, "reason": "drunk"},
        ),
        422,
        "validation_error",
    )


def test_append_review_validates_the_score(api_client, wine, actor):
    response = post_json(
        api_client,
        f"/api/v1/wines/{wine.pk}/reviews",
        {"date": "2026-01-15", "score": 4.5, "notes": "Nice"},
    )
    assert response.status_code == 200
    assert response.json()["operation"]["kind"] == "review"
    review = Review.objects.get(wine=wine)
    assert review.author == actor
    assert review.score == Decimal("4.5")

    # Half-step bound is enforced before the database constraint sees it.
    assert_error(
        post_json(
            api_client, f"/api/v1/wines/{wine.pk}/reviews", {"date": "2026-01-15", "score": 3.7}
        ),
        422,
        "validation_error",
    )
    assert_error(
        post_json(
            api_client, f"/api/v1/wines/{wine.pk}/reviews", {"date": "2026-01-15", "score": 6}
        ),
        422,
        "validation_error",
    )
    # A score or a note is required.
    assert_error(
        post_json(
            api_client,
            f"/api/v1/wines/{wine.pk}/reviews",
            {"date": "2026-01-15", "score": None, "notes": ""},
        ),
        422,
        "validation_error",
    )


def test_unknown_ids_get_404(api_client, wine, location):
    assert_error(api_client.get("/api/v1/wines/999"), 404, "not_found")
    assert_error(
        post_json(api_client, "/api/v1/wines/999/bottles", {"quantity": 1}), 404, "not_found"
    )
    assert_error(post_json(api_client, "/api/v1/wines/999/consume", {}), 404, "not_found")
    assert_error(
        post_json(api_client, "/api/v1/wines/999/reviews", {"date": "2026-01-15", "notes": "x"}),
        404,
        "not_found",
    )
    assert_error(
        patch_json(
            api_client,
            "/api/v1/bottles/999",
            {
                "version": 0,
                "location_id": location.pk,
                "vintage_year": None,
                "purchase_price": None,
            },
        ),
        404,
        "not_found",
    )
    assert_error(
        post_json(api_client, "/api/v1/bottles/999/remove", {"version": 0, "reason": "gift"}),
        404,
        "not_found",
    )


def test_decimals_serialize_as_strings(api_client, stocked):
    content = api_client.get("/api/v1/bottles").content.decode()
    assert '"purchase_price": "129.50"' in content


# --- CSRF --------------------------------------------------------------------


def test_posts_are_csrf_exempt_because_the_bearer_header_replaces_the_cookie(api_client, wine):
    client = Client(enforce_csrf_checks=True)
    client.defaults["HTTP_AUTHORIZATION"] = api_client.defaults["HTTP_AUTHORIZATION"]

    response = post_json(client, f"/api/v1/wines/{wine.pk}/bottles", {"quantity": 1})
    assert response.status_code == 200

    # Without the bearer header the same client still gets the JSON 401, not a CSRF page.
    anonymous = Client(enforce_csrf_checks=True)
    response = post_json(anonymous, f"/api/v1/wines/{wine.pk}/bottles", {"quantity": 1})
    assert_error(response, 401, "invalid_credentials")


# --- Review findings: replace semantics, fingerprints, gaps ------------------


def test_edit_bottle_requires_every_editable_field(api_client, stocked):
    bottle = Bottle.objects.filter(state="available").first()
    url = f"/api/v1/bottles/{bottle.pk}"

    # Only the version: the omitted fields would be silently reset, so the
    # request is rejected instead of partially applied.
    assert_error(patch_json(api_client, url, {"version": bottle.version}), 422, "validation_error")
    assert_error(
        patch_json(
            api_client,
            url,
            {
                "version": bottle.version,
                "location_id": None,
                "vintage_year": None,
            },
        ),
        422,
        "validation_error",
    )

    bottle.refresh_from_db()
    assert bottle.version == 0
    assert bottle.vintage_year == 2021


@pytest.mark.parametrize("omitted", ["version", "location_id", "vintage_year", "purchase_price"])
def test_edit_bottle_rejects_a_payload_missing_one_field(api_client, stocked, location, omitted):
    bottle = Bottle.objects.filter(state="available").first()
    payload = {
        "version": bottle.version,
        "location_id": location.pk,
        "vintage_year": 2021,
        "purchase_price": "129.50",
    }
    del payload[omitted]
    assert_error(
        patch_json(api_client, f"/api/v1/bottles/{bottle.pk}", payload),
        422,
        "validation_error",
    )
    bottle.refresh_from_db()
    assert bottle.version == 0
    assert bottle.vintage_year == 2021


def test_edit_bottle_accepts_an_explicit_null_vintage_year(api_client, stocked, location):
    # vintage_year is required but nullable: an explicit null means unknown.
    bottle = Bottle.objects.filter(state="available").first()
    response = patch_json(
        api_client,
        f"/api/v1/bottles/{bottle.pk}",
        {
            "version": bottle.version,
            "location_id": location.pk,
            "vintage_year": None,
            "purchase_price": None,
        },
    )
    assert response.status_code == 200
    bottle.refresh_from_db()
    assert bottle.vintage_year is None


def test_the_removed_vintage_kind_key_is_rejected_on_bottle_writes(
    api_client, stocked, wine, location
):
    # Unknown keys are rejected, not ignored — vintage_kind was dropped in favor
    # of the single optional vintage_year.
    assert_error(
        post_json(
            api_client,
            f"/api/v1/wines/{wine.pk}/bottles",
            {"location_id": location.pk, "quantity": 1, "vintage_kind": "non_vintage"},
        ),
        422,
        "validation_error",
    )
    bottle = Bottle.objects.filter(state="available").first()
    assert_error(
        patch_json(
            api_client,
            f"/api/v1/bottles/{bottle.pk}",
            {
                "version": bottle.version,
                "location_id": location.pk,
                "vintage_year": None,
                "purchase_price": None,
                "vintage_kind": "non_vintage",
            },
        ),
        422,
        "validation_error",
    )
    assert Bottle.objects.count() == 2
    assert InventoryOperation.objects.count() == 1


def test_decimal_formatting_does_not_defeat_the_idempotency_key(api_client, wine, location):
    key = "55555555-5555-4555-8555-555555555555"
    url = f"/api/v1/wines/{wine.pk}/bottles"
    as_string = post_json(
        api_client,
        url,
        {"location_id": location.pk, "quantity": 1, "purchase_price": "129.50"},
        HTTP_IDEMPOTENCY_KEY=key,
    )
    as_number = post_json(
        api_client,
        url,
        {"location_id": location.pk, "quantity": 1, "purchase_price": 129.5},
        HTTP_IDEMPOTENCY_KEY=key,
    )

    assert as_string.status_code == as_number.status_code == 200
    assert as_string.json()["operation"]["token"] == as_number.json()["operation"]["token"]
    assert Bottle.objects.count() == 1
    assert InventoryOperation.objects.count() == 1


def test_the_same_key_with_a_different_body_is_a_conflict(api_client, wine, location):
    key = "44444444-4444-4444-8444-444444444444"
    url = f"/api/v1/wines/{wine.pk}/bottles"
    first = post_json(
        api_client, url, {"location_id": location.pk, "quantity": 2}, HTTP_IDEMPOTENCY_KEY=key
    )
    assert first.status_code == 200
    first_token = first.json()["operation"]["token"]

    # Same key, changed body: 409 and nothing is written.
    body = assert_error(
        post_json(
            api_client, url, {"location_id": location.pk, "quantity": 3}, HTTP_IDEMPOTENCY_KEY=key
        ),
        409,
        "idempotency_key_reused",
    )
    assert (
        body["error"]["message"]
        == "Idempotency-Key was already used with a different request body."
    )
    assert Bottle.objects.count() == 2
    assert InventoryOperation.objects.count() == 1

    # The original body still replays cleanly afterwards.
    replayed = post_json(
        api_client, url, {"location_id": location.pk, "quantity": 2}, HTTP_IDEMPOTENCY_KEY=key
    )
    assert replayed.status_code == 200
    assert replayed.json()["operation"]["token"] == first_token
    assert Bottle.objects.count() == 2
    assert InventoryOperation.objects.count() == 1


def test_an_idempotency_key_is_bound_to_its_actor(api_client, wine, location, django_user_model):
    key = "22222222-2222-4222-8222-222222222222"
    url = f"/api/v1/wines/{wine.pk}/bottles"
    payload = {"location_id": location.pk, "quantity": 1}
    assert post_json(api_client, url, payload, HTTP_IDEMPOTENCY_KEY=key).status_code == 200

    other = django_user_model.objects.create_user("other-user", password="x")
    _, other_secret = issue(other, "other script")
    other_client = Client()
    other_client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {other_secret}"
    assert_error(
        post_json(other_client, url, payload, HTTP_IDEMPOTENCY_KEY=key),
        409,
        "idempotency_key_reused",
    )
    assert Bottle.objects.count() == 1
    assert InventoryOperation.objects.count() == 1


def test_an_idempotency_key_is_bound_to_its_operation_kind(api_client, wine, location):
    key = "33333333-3333-4333-8333-333333333333"
    added = post_json(
        api_client,
        f"/api/v1/wines/{wine.pk}/bottles",
        {"location_id": location.pk, "quantity": 1},
        HTTP_IDEMPOTENCY_KEY=key,
    )
    assert added.status_code == 200
    # The same key on a different operation kind (add -> review) is a conflict.
    assert_error(
        post_json(
            api_client,
            f"/api/v1/wines/{wine.pk}/reviews",
            {"date": "2026-01-15", "notes": "x"},
            HTTP_IDEMPOTENCY_KEY=key,
        ),
        409,
        "idempotency_key_reused",
    )
    assert Bottle.objects.filter(state="available").count() == 1
    assert Review.objects.count() == 0
    assert InventoryOperation.objects.count() == 1


def test_an_idempotency_key_replays_on_the_review_endpoint(api_client, wine):
    key = "66666666-6666-4666-8666-666666666666"
    url = f"/api/v1/wines/{wine.pk}/reviews"
    payload = {"date": "2026-01-15", "score": 4.0, "notes": "Replay me"}
    first = post_json(api_client, url, payload, HTTP_IDEMPOTENCY_KEY=key)
    second = post_json(api_client, url, payload, HTTP_IDEMPOTENCY_KEY=key)

    assert first.status_code == second.status_code == 200
    assert first.json()["operation"]["token"] == second.json()["operation"]["token"]
    assert first.json()["operation"]["kind"] == "review"
    assert Review.objects.count() == 1
    assert InventoryOperation.objects.count() == 1


def test_a_changed_review_body_with_the_same_key_is_a_conflict(api_client, wine):
    key = "77777777-7777-4777-8777-777777777777"
    url = f"/api/v1/wines/{wine.pk}/reviews"
    payload = {"date": "2026-01-15", "score": 4.0, "notes": "Original"}
    first = post_json(api_client, url, payload, HTTP_IDEMPOTENCY_KEY=key)
    assert first.status_code == 200

    assert_error(
        post_json(
            api_client,
            url,
            {**payload, "notes": "Changed"},
            HTTP_IDEMPOTENCY_KEY=key,
        ),
        409,
        "idempotency_key_reused",
    )
    assert Review.objects.get().notes == "Original"
    assert InventoryOperation.objects.count() == 1

    replayed = post_json(api_client, url, payload, HTTP_IDEMPOTENCY_KEY=key)
    assert replayed.status_code == 200
    assert replayed.json()["operation"]["token"] == first.json()["operation"]["token"]
    assert Review.objects.count() == 1
    assert InventoryOperation.objects.count() == 1


def test_an_oversized_body_gets_a_413_envelope(api_client):
    body = json.dumps({"name": "Huge", "notes": "a" * (2 * 1024 * 1024)})
    response = api_client.post("/api/v1/wines", data=body, content_type="application/json")
    assert_error(response, 413, "payload_too_large")


def test_a_malformed_json_body_gets_a_400_envelope(api_client):
    response = api_client.post("/api/v1/wines", data="{not json", content_type="application/json")
    assert_error(response, 400, "bad_request")
    assert b"<html" not in response.content.lower()


def test_the_bare_api_path_answers_with_the_json_envelope(client):
    assert_error(client.get("/api"), 404, "not_found")


def test_the_ui_token_page_keeps_its_csrf_protection(actor):
    # Unlike the bearer-authenticated API, the browser UI still enforces CSRF.
    client = Client(enforce_csrf_checks=True)
    client.force_login(actor)
    assert client.get("/settings/tokens/").status_code == 200
    csrf_token = client.cookies["csrftoken"].value

    assert client.post("/settings/tokens/", {"name": "script"}).status_code == 403

    accepted = client.post(
        "/settings/tokens/", {"name": "script", "csrfmiddlewaretoken": csrf_token}
    )
    assert accepted.status_code == 200
    assert actor.api_tokens.filter(name="script").exists()


def test_wine_serializers_carry_the_full_profile(api_client, wine):
    wine.short_article_number = "1234"
    wine.vintage_year = 2021
    wine.sugar_g_per_100ml = Decimal("0.3")
    wine.packaging = "Flaska"
    wine.colour = "Ruby"
    wine.aroma = "Doft"
    wine.taste = "Smak"
    wine.serving = "Servering"
    wine.taste_clocks = {"body": 7}
    wine.is_organic = True
    wine.is_discontinued = True
    wine.notes = "Cellar note"
    wine.save()

    detail = api_client.get(f"/api/v1/wines/{wine.pk}").json()["wine"]
    listed = api_client.get("/api/v1/wines").json()["items"][0]
    for body in (detail, listed):
        assert body["notes"] == "Cellar note"
        assert body["vintage_year"] == 2021
        assert body["colour"] == "Ruby"
        assert body["aroma"] == "Doft"
        assert body["taste"] == "Smak"
        assert body["serving"] == "Servering"
        assert body["sugar_g_per_100ml"] == "0.3"
        assert body["packaging"] == "Flaska"
        assert body["taste_clocks"] == {"body": 7}
        assert body["is_organic"] is True
        assert body["is_discontinued"] is True
        assert body["short_article_number"] == "1234"


# --- Photos -------------------------------------------------------------------


@pytest.fixture
def private_media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"
    return settings.MEDIA_ROOT


def create_photo_wine():
    output = io.BytesIO()
    Image.new("RGB", (120, 80), (130, 70, 80)).save(output, format="JPEG")
    form = WineForm(
        {"name": "Photo wine", "wine_type": "red", "volume_ml": 750},
        {"photo": SimpleUploadedFile("photo.jpg", output.getvalue())},
    )
    assert form.is_valid(), form.errors
    return save_wine_form(form)


def test_the_image_endpoint_serves_derivatives_only(api_client, private_media):
    wine = create_photo_wine()
    for variant in ("display", "thumbnail"):
        response = api_client.get(f"/api/v1/wines/{wine.pk}/image/{variant}")
        assert response.status_code == 200
        assert response["Content-Type"] == "image/webp"
        with Image.open(io.BytesIO(b"".join(response.streaming_content))) as decoded:
            assert decoded.format == "WEBP"

    # The original file is never served; unknown variants are 404.
    assert_error(api_client.get(f"/api/v1/wines/{wine.pk}/image/original"), 404, "not_found")


def test_the_image_endpoint_404s_without_a_photo(api_client, wine, private_media):
    assert_error(api_client.get(f"/api/v1/wines/{wine.pk}/image/display"), 404, "not_found")
    assert_error(api_client.get("/api/v1/wines/999/image/display"), 404, "not_found")


def test_the_image_endpoint_requires_the_bearer_token(client, private_media):
    wine = create_photo_wine()
    assert_error(client.get(f"/api/v1/wines/{wine.pk}/image/display"), 401, "invalid_credentials")


# --- Error message language ---------------------------------------------------


def test_api_error_messages_are_english(api_client, wine):
    # A service-domain error carries its English source message, not the Swedish
    # catalogue string — even when the client asks for Swedish.
    body = assert_error(
        post_json(api_client, f"/api/v1/wines/{wine.pk}/consume", {}, HTTP_ACCEPT_LANGUAGE="sv"),
        422,
        "validation_error",
    )
    assert body["error"]["message"] == "That bottle is no longer available. Nothing was changed."

    body = assert_error(
        post_json(
            api_client,
            f"/api/v1/wines/{wine.pk}/reviews",
            {"date": "2026-01-15", "score": None, "notes": ""},
        ),
        422,
        "validation_error",
    )
    assert body["error"]["message"] == "Enter a score or a review note."


def test_api_input_validation_message_is_english(api_client, wine, location):
    # quantity 0 is rejected by the input schema before the service sees it;
    # the envelope message is the English source string either way.
    body = assert_error(
        post_json(
            api_client,
            f"/api/v1/wines/{wine.pk}/bottles",
            {"location_id": location.pk, "quantity": 0},
        ),
        422,
        "validation_error",
    )
    assert body["error"]["message"] == "Validation failed"


def test_api_401_message_is_english(client):
    response = client.get("/api/v1/me")
    body = assert_error(response, 401, "invalid_credentials")
    assert body["error"]["message"] == "A valid bearer token is required"


def test_api_responses_declare_content_language_en(client, api_client, wine):
    # API-owned envelope errors and service-raised errors alike.
    assert client.get("/api/v1/me")["Content-Language"] == "en"
    response = post_json(api_client, f"/api/v1/wines/{wine.pk}/consume", {})
    assert response.status_code == 422
    assert response["Content-Language"] == "en"
    # Even a client asking for Swedish gets an English-declared response.
    response = api_client.get("/api/v1/me", HTTP_ACCEPT_LANGUAGE="sv")
    assert response["Content-Language"] == "en"


def test_ui_responses_keep_content_language_sv(client):
    response = client.get("/accounts/login/")
    assert response.status_code == 200
    assert response["Content-Language"] == "sv"


def test_ui_error_messages_stay_swedish(actor, wine):
    # The same class of service error on the web path still renders Swedish.
    client = Client()
    client.force_login(actor)
    response = client.post(
        f"/wines/{wine.pk}/reviews/add/", {"date": "2026-01-15", "score": "", "notes": ""}
    )
    assert response.status_code == 200
    assert "Ange ett betyg eller en recensionsanteckning." in response.content.decode()


# --- Consume parameters -------------------------------------------------------


def test_consume_selects_a_specific_bottle(api_client, stocked, addition, actor, location):
    add_bottles(
        token=uuid4(),
        actor=actor,
        wine_id=addition["wine_id"],
        location_id=location.pk,
        quantity=1,
        vintage_year=2023,
        purchase_price=None,
    )
    chosen = Bottle.objects.get(vintage_year=2023)
    response = post_json(
        api_client, f"/api/v1/wines/{addition['wine_id']}/consume", {"bottle_id": chosen.pk}
    )
    assert response.status_code == 200
    assert response.json()["bottle_ids"] == [chosen.pk]
    chosen.refresh_from_db()
    assert chosen.state == "consumed"
    assert Bottle.objects.filter(vintage_year=2021, state="available").count() == 2


def test_consume_location_scope_picks_the_group(api_client, wine, actor):
    first = Location.objects.create(name="Rack A")
    second = Location.objects.create(name="Rack B")
    for location in (first, second):
        add_bottles(
            token=uuid4(),
            actor=actor,
            wine_id=wine.pk,
            location_id=location.pk,
            quantity=1,
            vintage_year=2021,
            purchase_price=None,
        )
    url = f"/api/v1/wines/{wine.pk}/consume"
    # Same vintage and price but different locations: two groups.
    assert_error(post_json(api_client, url, {}), 409, "choose_bottle_group")

    response = post_json(api_client, url, {"location_scope": str(first.pk)})
    assert response.status_code == 200
    assert Bottle.objects.get(location=first).state == "consumed"
    assert Bottle.objects.get(location=second).state == "available"

    assert_error(post_json(api_client, url, {"location_scope": "bogus"}), 422, "validation_error")


# --- Anonymous access matrix ---------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/v1/me"),
        ("get", "/api/v1/wines"),
        ("get", "/api/v1/wines/1"),
        ("get", "/api/v1/wines/1/image/display"),
        ("get", "/api/v1/bottles"),
        ("get", "/api/v1/reviews"),
        ("get", "/api/v1/locations"),
        ("get", "/api/v1/timeline"),
        ("post", "/api/v1/wines"),
        ("post", "/api/v1/wines/import"),
        ("post", "/api/v1/wines/1/bottles"),
        ("post", "/api/v1/wines/1/consume"),
        ("post", "/api/v1/wines/1/reviews"),
        ("post", "/api/v1/bottles/1/remove"),
        ("patch", "/api/v1/bottles/1"),
    ],
)
def test_anonymous_requests_get_the_json_401(client, method, path):
    if method == "get":
        response = client.get(path)
    else:
        response = getattr(client, method)(path, data="{}", content_type="application/json")
    assert_error(response, 401, "invalid_credentials")


# --- UI CSRF on token revoke ---------------------------------------------------


def test_the_ui_token_revoke_keeps_its_csrf_protection(actor):
    token, _ = issue(actor, "revoke me")
    client = Client(enforce_csrf_checks=True)
    client.force_login(actor)
    assert client.get("/settings/tokens/").status_code == 200
    csrf_token = client.cookies["csrftoken"].value
    url = f"/settings/tokens/{token.pk}/revoke/"

    assert client.post(url).status_code == 403
    token.refresh_from_db()
    assert token.revoked_at is None

    accepted = client.post(url, {"csrfmiddlewaretoken": csrf_token})
    assert accepted.status_code == 302
    token.refresh_from_db()
    assert token.revoked_at is not None


# --- Embedded list cap ----------------------------------------------------------


def test_wine_detail_caps_embedded_lists(api_client, wine, django_user_model):
    extra = 5
    bottles = [Bottle(wine=wine) for _ in range(EMBEDDED_LIST_LIMIT + extra)]
    Bottle.objects.bulk_create(bottles)
    django_user_model.objects.bulk_create(
        [
            django_user_model(username=f"cap-reviewer-{index}")
            for index in range(EMBEDDED_LIST_LIMIT + extra)
        ]
    )
    users = list(django_user_model.objects.filter(username__startswith="cap-reviewer-"))
    operations = [
        InventoryOperation(token=uuid4(), kind="review", fingerprint="x", actor=user)
        for user in users
    ]
    InventoryOperation.objects.bulk_create(operations)
    Review.objects.bulk_create(
        [
            Review(wine=wine, operation=operation, author=user, notes="n")
            for operation, user in zip(operations, users, strict=True)
        ]
    )

    body = api_client.get(f"/api/v1/wines/{wine.pk}").json()
    assert len(body["bottles"]) == EMBEDDED_LIST_LIMIT
    assert len(body["reviews"]) == EMBEDDED_LIST_LIMIT
    # The most recent are kept: the oldest bottles fall outside the cap.
    oldest_ids = {bottle.pk for bottle in bottles[:extra]}
    returned_ids = {item["id"] for item in body["bottles"]}
    assert not oldest_ids & returned_ids


# --- Swagger UI assets -----------------------------------------------------------


def test_the_docs_page_uses_local_static_assets(api_client):
    html = api_client.get("/api/v1/docs").content.decode()
    assert "jsdelivr" not in html.lower()
    assert "cdn" not in html.lower()
    assert "/static/ninja/swagger-ui-bundle.js" in html
    assert "/static/ninja/swagger-ui.css" in html
    assert "/static/ninja/swagger-ui-init.js" in html


def test_the_swagger_static_assets_are_findable():
    assert find_static("ninja/swagger-ui-bundle.js") is not None
    assert find_static("ninja/swagger-ui.css") is not None
    assert find_static("ninja/swagger-ui-init.js") is not None
