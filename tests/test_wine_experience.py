import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.db import connections
from django.test import Client
from django.utils import timezone

from cellar.forms import DefaultLocationForm
from cellar.models import Bottle, Location, Wine
from cellar.services import add_bottles
from core.models import UserCellarSettings

pytestmark = pytest.mark.django_db


def test_card_art_and_title_share_the_detail_link(client, actor, stocked, wine):
    client.force_login(actor)
    for url in ("/wines/", "/"):
        html = client.get(url).content.decode()
        art_url = html.split('<a class="wine-art" href="', 1)[1].split('"', 1)[0]
        title_url = html.split('<h2><a href="', 1)[1].split('"', 1)[0]
        assert art_url == title_url
        assert art_url.startswith(f"/wines/{wine.pk}/?")


def test_detail_bottle_add_prefills_and_submitted_values_win(client, actor, wine, location):
    wine.vintage_year = 2021
    wine.retail_price = Decimal("149.00")
    wine.save()
    client.force_login(actor)

    detail = client.get(f"/wines/{wine.pk}/")
    url = detail.context["bottle_add_url"]
    assert url == f"/bottles/add/?wine={wine.pk}&return_to=detail&location=all"
    header = detail.content.decode().split("bottles-section-head", 1)[1].split("</div>", 1)[0]
    assert "Lägg till flaskor" in header
    assert header.index("Lägg till flaskor") < header.index("count-pill")

    page = client.get(url)
    assert page.status_code == 200
    assert page.context["form"].initial["wine"] == wine.pk
    assert page.context["form"].initial["vintage_year"] == 2021
    assert page.context["form"].initial["purchase_price"] == Decimal("149.00")
    assert page.context["back_url"].startswith(f"/wines/{wine.pk}/")

    response = client.post(
        url,
        {
            "token": str(uuid4()),
            "wine": wine.pk,
            "location": location.pk,
            "quantity": 1,
            "vintage_year": "2022",
            "purchase_price": "0",
        },
    )
    assert response.status_code == 302
    assert response.url.startswith(f"/wines/{wine.pk}/")
    bottle = wine.bottles.get()
    assert bottle.vintage_year == 2022 and bottle.purchase_price == Decimal("0")
    wine.refresh_from_db()
    assert wine.vintage_year == 2021 and wine.retail_price == Decimal("149.00")

    direct = client.post(
        "/bottles/add/",
        {
            "token": str(uuid4()),
            "wine": wine.pk,
            "return_to": "detail",
            "quantity": 1,
            "vintage_year": "2023",
            "purchase_price": "10",
        },
    )
    assert direct.status_code == 302
    assert direct.url.startswith(f"/wines/{wine.pk}/")


def test_detail_bottle_add_redirects_to_the_submitted_wine(client, actor, wine):
    other = Wine.objects.create(name="Other wine")
    client.force_login(actor)
    url = client.get(f"/wines/{wine.pk}/").context["bottle_add_url"]

    response = client.post(
        url,
        {
            "token": str(uuid4()),
            "wine": other.pk,
            "quantity": 1,
            "vintage_year": "",
            "purchase_price": "",
        },
    )

    assert response.status_code == 302
    assert response.url.startswith(f"/wines/{other.pk}/")
    assert other.bottles.count() == 1
    assert wine.bottles.count() == 0


def test_general_bottle_add_provides_defaults_for_selector_changes(client, actor, wine):
    wine.vintage_year = 2021
    wine.retail_price = Decimal("149.00")
    wine.save(update_fields=["vintage_year", "retail_price"])
    zero = Wine.objects.create(name="Zero price", vintage_year=2023, retail_price=Decimal("0.00"))
    blank = Wine.objects.create(name="Unknown defaults")
    client.force_login(actor)

    response = client.get("/bottles/add/")

    assert response.status_code == 200
    assert response.context["form"].initial == {}
    defaults = response.context["wine_defaults"]
    assert defaults == {
        str(wine.pk): {"vintage_year": 2021, "purchase_price": "149.00"},
        str(zero.pk): {"vintage_year": 2023, "purchase_price": "0.00"},
        str(blank.pk): {"vintage_year": None, "purchase_price": None},
    }
    html = response.content.decode()
    script = html.split('<script id="wine-defaults" type="application/json">', 1)[1].split(
        "</script>", 1
    )[0]
    assert json.loads(script) == defaults

    invalid = client.post(
        "/bottles/add/",
        {
            "token": str(uuid4()),
            "wine": wine.pk,
            "quantity": 0,
            "vintage_year": "2022",
            "purchase_price": "0",
        },
    )
    assert invalid.status_code == 200
    assert invalid.context["form"]["vintage_year"].value() == "2022"
    assert invalid.context["form"]["purchase_price"].value() == "0"
    assert invalid.context["wine_defaults"] == defaults


def test_detail_bottle_count_uses_the_selected_location(client, actor, wine, location):
    other = Location.objects.create(name="Other rack")
    for target in (location, other):
        add_bottles(
            token=uuid4(),
            actor=actor,
            wine_id=wine.pk,
            location_id=target.pk,
            quantity=1,
            vintage_year=None,
            purchase_price=None,
        )
    client.force_login(actor)

    response = client.get(f"/wines/{wine.pk}/", {"location": location.pk})

    assert response.context["total"] == 1
    assert len(response.context["groups"]) == 1


def test_default_location_is_per_user_and_explicit_scope_wins(
    client, actor, django_user_model, location, wine
):
    client.force_login(actor)
    assert client.get("/").context["scope"] == "all"
    response = client.post("/settings/default-location/", {"default_location": location.pk})
    assert response.status_code == 302
    assert UserCellarSettings.objects.get(user=actor).default_location == location
    assert client.get("/").context["scope"] == str(location.pk)
    explicit_all = client.get("/", {"location": "all"})
    assert explicit_all.context["scope"] == "all"
    assert explicit_all.context["clear_url"] == "/?location=all"
    assert client.get("/", {"location": str(2**63)}).status_code == 404
    assert client.get("/", {"location": "unassigned"}).context["scope"] == "unassigned"
    assert client.get(f"/wines/{wine.pk}/", {"location": "all"}).context["back_url"] == (
        "/?location=all"
    )
    assert client.get("/bottles/add/", {"location": "all"}).context["back_url"] == (
        "/?location=all"
    )
    assert client.get("/").context["clear_filters_url"] == "/?location=all"
    settings = client.get("/settings/")
    assert settings.context["default_location_form"].instance.default_location == location

    other = django_user_model.objects.create_user("other-cellar-user")
    client.force_login(other)
    assert client.get("/").context["scope"] == "all"

    client.force_login(actor)
    location.archived = True
    location.save(update_fields=["archived"])
    assert client.get("/").context["scope"] == "all"


@pytest.mark.django_db(transaction=True)
def test_concurrent_first_default_location_saves_both_succeed(actor, location):
    clients = []
    for _ in range(2):
        client = Client(raise_request_exception=False)
        client.force_login(actor)
        clients.append(client)

    barrier = Barrier(2)
    original_is_valid = DefaultLocationForm.is_valid

    def synchronized_is_valid(form):
        valid = original_is_valid(form)
        barrier.wait(timeout=5)
        return valid

    def save(client):
        try:
            return client.post(
                "/settings/default-location/", {"default_location": location.pk}
            ).status_code
        finally:
            connections.close_all()

    with patch.object(DefaultLocationForm, "is_valid", synchronized_is_valid):
        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(save, clients))

    assert statuses == [302, 302]
    preferences = UserCellarSettings.objects.get(user=actor)
    assert preferences.default_location == location


def test_default_location_selector_autosaves_and_keeps_nojs_fallback(client, actor):
    client.force_login(actor)

    response = client.get("/settings/")

    assert response.status_code == 200
    field = response.context["default_location_form"].fields["default_location"]
    assert field.widget.attrs["data-auto-submit"] == ""
    html = response.content.decode()
    form_html = html.split('<form method="post" action="/settings/default-location/"', 1)[1].split(
        "</form>", 1
    )[0]
    assert "data-auto-submit" in form_html
    assert 'data-preserve-form class="default-location-form"' in form_html
    assert '<ul class="location-list settings-location-list">' in html
    assert 'class="draft-status muted" role="status" hidden' in form_html
    assert '<div class="card-form-actions" data-retry-actions hidden>' in form_html
    assert form_html.count("<button") == 2
    noscript_html = form_html.split("<noscript>", 1)[1].split("</noscript>", 1)[0]
    assert noscript_html.count("<button") == 1


def test_wines_type_filter_and_all_sort_orders(client, actor):
    now = timezone.now()
    alpha = Wine.objects.create(
        name="Alpha", wine_type=Wine.Type.RED, created_at=now - timedelta(days=3)
    )
    middle = Wine.objects.create(
        name="Middle", wine_type=Wine.Type.RED, created_at=now - timedelta(days=2)
    )
    zulu = Wine.objects.create(
        name="Zulu", wine_type=Wine.Type.WHITE, created_at=now - timedelta(days=1)
    )
    for wine, age in ((alpha, 0), (zulu, 1)):
        add_bottles(
            token=uuid4(),
            actor=actor,
            wine_id=wine.pk,
            location_id=None,
            quantity=1,
            vintage_year=None,
            purchase_price=None,
        )
        Bottle.objects.filter(wine=wine).update(acquired_at=now - timedelta(days=age))

    client.force_login(actor)

    def ids(response):
        return [wine.pk for wine in response.context["wines"]]

    assert ids(client.get("/wines/")) == [alpha.pk, middle.pk, zulu.pk]
    assert ids(client.get("/wines/", {"type": "red"})) == [alpha.pk, middle.pk]
    assert ids(client.get("/wines/", {"sort": "wine_added"})) == [
        zulu.pk,
        middle.pk,
        alpha.pk,
    ]
    assert ids(client.get("/wines/", {"sort": "bottle_added"})) == [
        alpha.pk,
        zulu.pk,
        middle.pk,
    ]
    assert ids(client.get("/wines/", {"type": "red", "sort": "wine_added"})) == [
        middle.pk,
        alpha.pk,
    ]
    assert client.get("/wines/", {"type": "invalid"}).status_code == 404
    assert client.get("/wines/", {"sort": "invalid"}).status_code == 404

    response = client.get("/wines/", {"type": "red", "sort": "wine_added"})
    html = response.content.decode()
    assert 'name="type"' in html and 'name="sort"' in html
    assert f"/wines/{alpha.pk}/?from=wines&amp;type=red&amp;sort=wine_added" in html


def test_manual_wine_form_includes_optional_vintage(client, actor):
    client.force_login(actor)
    assert 'id="id_vintage_year"' in client.get("/wines/add/").content.decode()
    response = client.post(
        "/wines/add/",
        {
            "name": "Manual vintage",
            "wine_type": Wine.Type.RED,
            "volume_ml": 750,
            "vintage_year": "2020",
            "grapes_text": "",
        },
    )
    assert response.status_code == 302
    assert Wine.objects.get(name="Manual vintage").vintage_year == 2020
