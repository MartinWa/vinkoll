"""The import screen: wine-only results, package choice, preview and profile save."""

import re
from dataclasses import replace
from decimal import Decimal

import pytest

from cellar.models import Wine
from integrations.systembolaget import client as provider
from integrations.systembolaget.client import Product, ProviderError, SearchPage

pytestmark = pytest.mark.django_db


def synthetic(article="9900101", volume=750, price="129.50"):
    return Product(
        product_id="900001",
        article_number=article,
        short_number="99001",
        name="Synthetic Estate",
        producer="Synthetic Producer",
        category="Vin",
        type="Rött vin",
        volume_ml=volume,
        vintage=2021,
        grapes=("Corvina", "Rondinella"),
        price=Decimal(price) if price else None,
    )


def search_page(*products):
    return SearchPage(tuple(products), None)


@pytest.fixture
def signed_in(client, actor):
    client.force_login(actor)
    return client


def test_search_shows_one_row_per_wine_with_a_size_choice(signed_in, monkeypatch):
    monkeypatch.setattr(
        provider,
        "search",
        lambda query, page=1: search_page(synthetic(), synthetic(article="9900106", volume=1500)),
    )
    response = signed_in.get("/wines/import/", {"q": "Synthetic"})
    content = response.content.decode()
    assert response.status_code == 200
    assert content.count('name="article"') == 1
    assert "9900101" in content and "9900106" in content
    assert "1500 ml" in content


def test_an_outage_keeps_the_search_page_usable(signed_in, monkeypatch):
    def unavailable(query, page=1):
        raise ProviderError("unavailable")

    monkeypatch.setattr(provider, "search", unavailable)
    response = signed_in.get("/wines/import/", {"q": "Synthetic"})
    content = response.content.decode()
    assert response.status_code == 200
    assert "Systembolaget kunde inte nås" in content
    assert 'id="q"' in content and 'value="Synthetic"' in content
    # An outage must not also read as "no such wine".
    assert "Inga viner hittades" not in content


def test_the_preview_is_prefilled_from_the_product(signed_in, monkeypatch):
    monkeypatch.setattr(provider, "product", lambda article: synthetic())
    response = signed_in.get("/wines/import/", {"article": "9900101"})
    content = response.content.decode()
    assert response.status_code == 200
    assert 'value="Synthetic Estate"' in content
    assert 'value="750"' in content
    assert 'value="9900101"' in content


def test_saving_creates_a_profile_without_bottles(signed_in, monkeypatch, actor):
    monkeypatch.setattr(provider, "product", lambda article: synthetic())
    response = signed_in.post(
        "/wines/import/",
        {
            "article_number": "9900101",
            "name": "Synthetic Estate",
            "producer": "Synthetic Producer",
            "wine_type": Wine.Type.RED,
            "volume_ml": 750,
            "grapes_text": "Corvina, Rondinella",
            "notes": "",
        },
    )
    wine = Wine.objects.get(article_number="9900101")
    assert response.status_code == 302
    assert response.url == f"/wines/{wine.pk}/"
    assert wine.bottles.count() == 0
    assert wine.retail_price == Decimal("129.50")
    assert wine.retail_price_source == "Systembolaget"
    assert wine.retail_price_retrieved_at is not None
    assert wine.short_article_number == "99001"
    assert wine.grapes == ["Corvina", "Rondinella"]


def test_a_known_product_opens_the_existing_profile(signed_in, monkeypatch, wine):
    wine.article_number = "9900101"
    wine.save()
    monkeypatch.setattr(provider, "product", lambda article: synthetic())
    response = signed_in.get("/wines/import/", {"article": "9900101"})
    assert response.status_code == 302
    assert response.url == f"/wines/{wine.pk}/"
    signed_in.post("/wines/import/", {"article_number": "9900101", "name": "Another"})
    assert Wine.objects.filter(article_number="9900101").count() == 1


def test_a_failed_lookup_on_save_keeps_the_input_and_saves_without_retail_price(
    signed_in, monkeypatch
):
    def unavailable(article):
        raise ProviderError("unavailable")

    monkeypatch.setattr(provider, "product", unavailable)
    response = signed_in.post(
        "/wines/import/",
        {
            "article_number": "9900101",
            "name": "Corrected Name",
            "producer": "Synthetic Producer",
            "wine_type": Wine.Type.RED,
            "volume_ml": 750,
            "grapes_text": "",
            "notes": "",
        },
    )
    wine = Wine.objects.get(article_number="9900101")
    assert response.status_code == 302
    assert wine.name == "Corrected Name"
    assert wine.retail_price is None and wine.short_article_number == ""


def test_an_invalid_save_keeps_the_typed_values(signed_in, monkeypatch):
    def unavailable(article):
        raise ProviderError("unavailable")

    monkeypatch.setattr(provider, "product", unavailable)
    response = signed_in.post(
        "/wines/import/",
        {"article_number": "9900101", "name": "", "wine_type": Wine.Type.RED, "volume_ml": 750},
    )
    content = response.content.decode()
    assert response.status_code == 200
    assert 'value="9900101"' in content
    assert not Wine.objects.filter(article_number="9900101").exists()


def test_the_search_button_sits_beside_the_name_field_and_nowhere_else(signed_in):
    add_page = signed_in.get("/wines/add/").content.decode()
    assert 'id="import-q"' not in add_page
    beside_name = re.search(r'id="id_name">.{0,200}?formaction="/wines/import/"', add_page)
    assert beside_name, "the search button must follow the name input"
    wines_page = signed_in.get("/wines/").content.decode()
    assert "/wines/import/" not in wines_page


def test_the_search_button_looks_up_the_typed_name(signed_in, monkeypatch):
    monkeypatch.setattr(provider, "search", lambda query, page=1: search_page(synthetic()))
    response = signed_in.post("/wines/import/", {"name": "Synthetic Estate"})
    assert response.status_code == 302
    assert response.url == "/wines/import/?q=Synthetic+Estate"
    assert "9900101" in signed_in.get(response.url).content.decode()
    assert not Wine.objects.exists()


def test_a_non_numeric_article_number_is_reported_instead_of_crashing(signed_in):
    response = signed_in.get("/wines/import/", {"article": "SB12345"})
    assert response.status_code == 302
    assert response.url == "/wines/import/"

    response = signed_in.post("/wines/import/", {"article_number": "12-3", "name": "Typo"})
    content = response.content.decode()
    assert response.status_code == 200
    assert "enbart siffror" in content
    assert not Wine.objects.exists()


def test_a_product_that_is_not_wine_is_not_prefilled(signed_in, monkeypatch):
    monkeypatch.setattr(
        provider, "product", lambda article: replace(synthetic(), category="Öl", type="Öl")
    )
    response = signed_in.get("/wines/import/", {"article": "9900101"})
    assert response.status_code == 302
    assert response.url == "/wines/import/"
    assert not Wine.objects.exists()


def test_results_paging_follows_the_provider(signed_in, monkeypatch):
    seen = []

    def search(query, page=1):
        seen.append((query, page))
        return SearchPage((synthetic(),), 2 if page == 1 else None)

    monkeypatch.setattr(provider, "search", search)
    first = signed_in.get("/wines/import/", {"q": "Synthetic"}).content.decode()
    assert "page=2" in first and "Nästa sida" in first
    second = signed_in.get("/wines/import/", {"q": "Synthetic", "page": "2"}).content.decode()
    assert seen[-1] == ("Synthetic", 2)
    assert "Nästa sida" not in second
    assert "page=1" in second and "Föregående sida" in second
