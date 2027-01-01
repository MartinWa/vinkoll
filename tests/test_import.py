"""The import screen: wine-only results, package choice, preview and profile save."""

import io
import re
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import OperationalError
from PIL import Image

from cellar import imports
from cellar.models import Wine, WineImage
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
        country="Italien",
        origin="Trevenezie",
        taste_group="Mjukt & Bärigt",
        packaging="Lättare glasflaska",
        colour="Röd färg.",
        taste="Bärig smak med inslag av fat.",
        serving="Serveras vid cirka 16°C.",
        alcohol=Decimal("12.5"),
        sugar_g_per_100ml=Decimal("0.7"),
        taste_clocks=(("body", 5), ("roughness", 5), ("fruitacid", 9)),
        is_organic=True,
        is_discontinued=False,
    )


def search_page(*products):
    return SearchPage(tuple(products), None)


@pytest.fixture
def signed_in(client, actor):
    client.force_login(actor)
    return client


@pytest.fixture(autouse=True)
def no_page_reads(monkeypatch):
    """The aroma lives on the product page, so every test stays offline unless it opts in."""
    monkeypatch.setattr(provider, "product_aroma", lambda article: "")


@pytest.fixture(autouse=True)
def private_media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"
    return settings.MEDIA_ROOT


IMAGE_URL = "https://product-cdn.systembolaget.se/productimages/900001/900001_800.webp"
IMPORT_FORM = {
    "article_number": "9900101",
    "name": "Synthetic Estate",
    "producer": "Synthetic Producer",
    "wine_type": Wine.Type.RED,
    "volume_ml": 750,
    "vintage_year": 2021,
    "grapes_text": "Corvina, Rondinella",
    "notes": "",
}


def product_image_bytes():
    output = io.BytesIO()
    Image.new("RGB", (60, 90), (90, 40, 60)).save(output, "PNG")
    return output.getvalue()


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
    assert 'value="2021"' in content
    assert 'value="9900101"' in content
    assert 'value="Italien"' in content and 'value="Trevenezie"' in content


def test_saving_creates_a_profile_without_bottles(signed_in, monkeypatch, actor):
    monkeypatch.setattr(provider, "product", lambda article: synthetic())
    response = signed_in.post(
        "/wines/import/",
        {
            "article_number": "9900101",
            "name": "Synthetic Estate",
            "producer": "Synthetic Producer",
            "wine_type": Wine.Type.RED,
            "country": "Italien",
            "region": "Trevenezie",
            "volume_ml": 750,
            "vintage_year": 2021,
            "grapes_text": "Corvina, Rondinella",
            "notes": "",
        },
    )
    wine = Wine.objects.get(article_number="9900101")
    assert response.status_code == 302
    assert response.url == f"/wines/{wine.pk}/"
    assert wine.bottles.count() == 0
    assert wine.retail_price == Decimal("129.50")
    assert wine.vintage_year == 2021
    assert wine.retail_price_source == "Systembolaget"
    assert wine.retail_price_retrieved_at is not None
    assert wine.short_article_number == "99001"
    assert wine.grapes == ["Corvina", "Rondinella"]
    assert wine.country == "Italien" and wine.region == "Trevenezie"
    # The provider's tasting profile is stored on the profile, not on any bottle.
    assert str(wine.alcohol_percentage) == "12.5"
    assert wine.taste_group == "Mjukt & Bärigt"
    assert wine.packaging == "Lättare glasflaska" and wine.colour == "Röd färg."
    assert wine.taste == "Bärig smak med inslag av fat."
    assert wine.serving == "Serveras vid cirka 16°C."
    assert str(wine.sugar_g_per_100ml) == "0.7"
    assert wine.taste_clocks == {"body": 5, "roughness": 5, "fruitacid": 9}
    assert wine.is_organic is True and wine.is_discontinued is False
    assert wine.aroma == ""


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


def imported_product():
    return replace(synthetic(), image_url=IMAGE_URL)


def test_saving_an_import_keeps_a_private_copy_of_the_product_image(
    signed_in, monkeypatch, private_media
):
    data = product_image_bytes()
    monkeypatch.setattr(provider, "product", lambda article: imported_product())
    monkeypatch.setattr(provider, "product_image", lambda url: data)
    response = signed_in.post("/wines/import/", IMPORT_FORM)
    wine = Wine.objects.get(article_number="9900101")
    image = wine.images.get()
    assert response.status_code == 302
    assert image.source == "imported" and image.source_url == IMAGE_URL
    assert (private_media / image.original.name).read_bytes() == data
    detail = signed_in.get(f"/wines/{wine.pk}/").content.decode()
    assert f"/images/{image.pk}/display/" in detail


def test_an_unavailable_image_never_blocks_the_save(signed_in, monkeypatch):
    def unavailable(url):
        raise ProviderError("unavailable")

    monkeypatch.setattr(provider, "product", lambda article: imported_product())
    monkeypatch.setattr(provider, "product_image", unavailable)
    response = signed_in.post("/wines/import/", IMPORT_FORM)
    wine = Wine.objects.get(article_number="9900101")
    assert response.status_code == 302
    assert wine.retail_price == Decimal("129.50")
    assert not WineImage.objects.exists()


def test_an_unreadable_image_never_blocks_the_save(signed_in, monkeypatch):
    monkeypatch.setattr(provider, "product", lambda article: imported_product())
    monkeypatch.setattr(provider, "product_image", lambda url: b"not an image")
    response = signed_in.post("/wines/import/", IMPORT_FORM)
    assert response.status_code == 302
    assert Wine.objects.filter(article_number="9900101").exists()
    assert not WineImage.objects.exists()


def test_an_uploaded_photo_is_never_replaced_by_the_product_image(signed_in, monkeypatch):
    def unexpected(url):
        pytest.fail("the product image must not be fetched when a photo is uploaded")

    monkeypatch.setattr(provider, "product", lambda article: imported_product())
    monkeypatch.setattr(provider, "product_image", unexpected)
    upload = SimpleUploadedFile("photo.png", product_image_bytes(), content_type="image/png")
    response = signed_in.post("/wines/import/", {**IMPORT_FORM, "photo": upload})
    assert response.status_code == 302
    assert list(WineImage.objects.values_list("source", flat=True)) == ["user"]


def test_a_storage_failure_on_the_image_never_fails_the_save(signed_in, monkeypatch, private_media):
    from django.core.files.storage import default_storage

    monkeypatch.setattr(provider, "product", lambda article: imported_product())
    monkeypatch.setattr(provider, "product_image", lambda url: product_image_bytes())
    monkeypatch.setattr(
        default_storage, "save", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("full"))
    )
    response = signed_in.post("/wines/import/", IMPORT_FORM)
    assert response.status_code == 302
    assert Wine.objects.filter(article_number="9900101").exists()
    assert not WineImage.objects.exists()


def test_import_preview_thumbnail_serves_cached_image_and_rejects_unknown(signed_in, monkeypatch):
    from django.test import Client

    assert Client().get("/wines/import/image/9900101/").status_code == 302
    assert signed_in.get("/wines/import/image/not-digits/").status_code == 404
    monkeypatch.setattr(provider, "product_thumbnail", lambda article: (b"png-bytes", "image/png"))
    ok = signed_in.get("/wines/import/image/9900101/")
    assert ok.status_code == 200
    assert ok["Content-Type"] == "image/png"
    assert ok["Cache-Control"] == "private, max-age=1800"
    assert ok.content == b"png-bytes"
    monkeypatch.setattr(provider, "product_thumbnail", lambda article: None)
    assert signed_in.get("/wines/import/image/9900101/").status_code == 404


def test_import_search_type_filter_passes_category_and_survives_paging(signed_in, monkeypatch):
    seen = []

    def search(query, page=1, wine_type=""):
        seen.append((query, page, wine_type))
        return SearchPage((synthetic(),), 2 if page == 1 else None)

    monkeypatch.setattr(provider, "search", search)
    html = signed_in.get("/wines/import/", {"q": "Piemonte", "type": "red"}).content.decode()
    assert seen == [("Piemonte", 1, "Rött vin")]
    assert "type=red" in html and "page=2" in html


def test_the_aroma_is_read_from_the_page_and_kept(signed_in, monkeypatch):
    monkeypatch.setattr(provider, "product", lambda article: synthetic())
    monkeypatch.setattr(provider, "product_aroma", lambda article: "Bärig doft med inslag av fat.")
    signed_in.post(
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
    assert Wine.objects.get(article_number="9900101").aroma == "Bärig doft med inslag av fat."


def test_a_failed_page_read_saves_the_profile_without_an_aroma(signed_in, monkeypatch):
    monkeypatch.setattr(provider, "product", lambda article: synthetic())

    def broken(article):
        raise ProviderError("unavailable")

    monkeypatch.setattr(provider, "product_aroma", broken)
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
    assert response.status_code == 302 and wine.aroma == ""
    assert wine.taste == "Bärig smak med inslag av fat."


def test_a_failed_aroma_write_keeps_the_saved_profile(signed_in, monkeypatch):
    """The aroma is optional: a locked database must not turn a saved wine into a 500."""
    monkeypatch.setattr(provider, "product", lambda article: synthetic())
    monkeypatch.setattr(provider, "product_aroma", lambda article: "Bärig doft.")

    def locked(**kwargs):
        raise OperationalError("database is locked")

    # The whole handle is faked because Wine.save() writes through objects.filter too, and
    # patching the real manager would break the save this test needs to succeed.
    monkeypatch.setattr(
        imports, "Wine", SimpleNamespace(objects=SimpleNamespace(filter=locked), Type=Wine.Type)
    )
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
    assert response.status_code == 302 and wine.aroma == ""
