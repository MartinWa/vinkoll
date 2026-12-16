"""Offline checks for the Stage 3 adapters; no provider request leaves the process."""

import io
import urllib.error
from pathlib import Path

import pytest

from integrations.systembolaget import client

FIXTURES = Path(__file__).parent / "fixtures" / "systembolaget"
KEY = "synthetic-credential-never-log"


class Response(io.BytesIO):
    def __init__(self, body, status=200):
        super().__init__(body)
        self.status = status


def load(name):
    return (FIXTURES / name).read_bytes()


def install(monkeypatch, handler):
    """Serve ``handler(request) -> (status, body)`` and record every request."""
    calls = []

    def urlopen(request, timeout=None):
        calls.append(request)
        status, body = handler(request)
        if status != 200:
            raise urllib.error.HTTPError(request.full_url, status, "synthetic", {}, None)
        return Response(body)

    monkeypatch.setattr(client.urllib.request, "urlopen", urlopen)
    return calls


def search_handler(request):
    return 200, load("search_page2.json" if "page=2" in request.full_url else "search_page1.json")


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(client, "_cache", {})
    monkeypatch.setattr(
        client, "_credential", {"key": KEY, "expires": float("inf"), "retry_after": 0.0}
    )


def test_search_maps_variants_identifiers_and_pagination(monkeypatch):
    install(monkeypatch, search_handler)
    first = client.search("99001")
    assert first.next_page == 2
    assert [item.volume_ml for item in first.products[:2]] == [750, 1500]
    assert first.products[0].product_id == "900001"
    assert first.products[0].article_number == "9900101"
    assert first.products[1].vintage is None
    assert first.products[0].grapes == ("Corvina", "Rondinella")
    assert len(first.products) == 2  # the fixture also holds a beer row
    assert str(first.products[0].price) == "129.5"
    second = client.search("99001", page=2)
    assert second.next_page is None
    assert second.products[0].price is None


def test_a_product_link_becomes_an_article_query(monkeypatch):
    calls = install(monkeypatch, search_handler)
    client.search("https://www.systembolaget.se/produkt/vin/9900101/")
    assert "textQuery=9900101" in calls[0].full_url
    assert "categoryLevel1=Vin" in calls[0].full_url
    assert KEY not in calls[0].full_url


def test_blank_query_returns_no_products_without_a_request(monkeypatch):
    calls = install(monkeypatch, search_handler)
    assert client.search("   ") == client.SearchPage((), None)
    assert calls == []


def test_a_401_rediscovers_the_key_once(monkeypatch):
    monkeypatch.setattr(client, "_credential", {"key": "stale-key", "expires": float("inf")})
    monkeypatch.setattr(client, "discover", lambda: KEY)
    calls = install(
        monkeypatch,
        lambda request: (
            (200, load("search_page1.json"))
            if request.get_header("Ocp-apim-subscription-key") == KEY
            else (401, b"")
        ),
    )
    assert client.search("99001").products
    assert len(calls) == 2
    assert calls[0].get_header("Ocp-apim-subscription-key") == "stale-key"


@pytest.mark.parametrize(
    ("status", "body", "reason"),
    [
        (429, b"", "rate_limited"),
        (500, b"", "unavailable"),
        (200, b"not json", "malformed"),
        (200, b"[]", "malformed"),
    ],
)
def test_failures_are_explicit_and_never_cached(monkeypatch, status, body, reason):
    calls = install(monkeypatch, lambda request: (status, body))
    for _ in range(2):
        with pytest.raises(client.ProviderError) as error:
            client.search("99001")
        assert error.value.reason == reason
    assert len(calls) == 2


def test_a_repeated_search_is_cached_until_its_ttl_expires(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(client.time, "monotonic", lambda: now[0])
    calls = install(monkeypatch, search_handler)
    client.search("99001")
    client.search("99001")
    assert len(calls) == 1
    now[0] += client.SEARCH_TTL + 1
    client.search("99001")
    assert len(calls) == 2


def test_product_needs_an_exact_number_and_is_cached(monkeypatch):
    calls = install(
        monkeypatch,
        lambda request: (
            (200, load("search_page1.json"))
            if "textQuery=9900101" in request.full_url
            else (200, load("search_empty.json"))
        ),
    )
    detail = client.product("9900101")
    assert detail.article_number == "9900101"
    assert detail.volume_ml == 750
    assert detail.image_url == (
        "https://product-cdn.systembolaget.se/productimages/900001/900001_800.webp"
    )
    assert client.product("9900101") is detail
    assert len(calls) == 1
    # A numeric query that only matches partially is not an identity.
    assert client.product("99001") is None
    assert client.product("777000000000") is None
    with pytest.raises(ValueError):
        client.product("not-a-number")


def test_image_urls_use_the_sized_variant_and_are_optional(monkeypatch):
    install(monkeypatch, search_handler)
    assert [item.image_url for item in client.search("99001").products] == [
        "https://product-cdn.systembolaget.se/productimages/900001/900001_800.webp",
        "",
    ]


def test_product_image_downloads_only_from_the_provider_host(monkeypatch):
    url = "https://product-cdn.systembolaget.se/productimages/900001/900001_800.webp"
    calls = install(monkeypatch, lambda request: (200, b"synthetic-image-bytes"))
    assert client.product_image(url) == b"synthetic-image-bytes"
    assert calls[0].full_url == url


@pytest.mark.parametrize(
    "url",
    [
        "http://product-cdn.systembolaget.se/productimages/900001/900001_800.webp",
        "https://example.test/productimages/900001/900001_800.webp",
        "https://product-cdn.systembolaget.se.example.test/900001_800.webp",
        "https://product-cdn.systembolaget.se:8443/productimages/900001/900001_800.webp",
        "https://user@product-cdn.systembolaget.se/900001.jpg",  # hygiene: allow
        "",
    ],
)
def test_product_image_refuses_any_other_address(monkeypatch, url):
    calls = install(monkeypatch, lambda request: (200, b"synthetic-image-bytes"))
    with pytest.raises(client.ProviderError) as error:
        client.product_image(url)
    assert error.value.reason == "malformed"
    assert calls == []


def test_a_missing_image_is_an_outage_not_an_empty_image(monkeypatch):
    install(monkeypatch, lambda request: (404, b""))
    with pytest.raises(client.ProviderError) as error:
        client.product_image(
            "https://product-cdn.systembolaget.se/productimages/900001/900001_800.webp"
        )
    assert error.value.reason == "unavailable"


def test_lookup_follows_a_second_page_and_survives_a_repeating_one(monkeypatch):
    install(
        monkeypatch,
        lambda request: (
            200,
            load("search_page2.json" if "page=2" in request.full_url else "search_page1.json"),
        ),
    )
    assert client.product("9900301").article_number == "9900301"
    # An upstream nextPage that never advances must end the lookup, not spin on it.
    install(
        monkeypatch,
        lambda request: (200, b'{"metadata": {"nextPage": 1}, "products": []}'),
    )
    assert client.product("777000000000") is None


def test_an_unknown_article_is_not_remembered_as_a_product(monkeypatch):
    install(monkeypatch, lambda request: (200, load("search_empty.json")))
    assert client.product("777000000000") is None
    assert ("product", "777000000000") not in client._cache
    assert ("search", "777000000000", 1, "") not in client._cache


def test_discovery_reads_chunks_and_keeps_the_key_out_of_urls(monkeypatch):
    def handler(request):
        url = request.full_url
        if url == client.WEBSITE:
            return (
                200,
                b'<script src="/_next/static/chunks/one.js"></script>'
                b'<script src="/_next/static/chunks/two.js"></script>',
            )
        if url.endswith("/two.js"):
            return 200, b'NEXT_PUBLIC_API_KEY_APIM:"' + KEY.encode() + b'"'
        return 200, b"no key here"

    calls = install(monkeypatch, handler)
    assert client.credential(force=True) == KEY
    assert [call.full_url for call in calls] == [
        client.WEBSITE,
        client.WEBSITE + "/_next/static/chunks/one.js",
        client.WEBSITE + "/_next/static/chunks/two.js",
    ]
    assert all(KEY not in call.full_url for call in calls)


def test_discovery_failure_is_an_outage_not_an_empty_search(monkeypatch):
    monkeypatch.setattr(client, "_credential", {"key": None, "expires": 0.0, "retry_after": 0.0})
    install(monkeypatch, lambda request: (200, b"<html>no chunks</html>"))
    with pytest.raises(client.ProviderError) as error:
        client.search("99001")
    assert error.value.reason == "unavailable"


def test_a_failing_discovery_is_not_repeated_on_every_request(monkeypatch):
    monkeypatch.setattr(client, "_credential", {"key": None, "expires": 0.0, "retry_after": 0.0})
    now = [1000.0]
    monkeypatch.setattr(client.time, "monotonic", lambda: now[0])
    calls = install(monkeypatch, lambda request: (200, b"<html>no chunks</html>"))
    for _ in range(2):
        with pytest.raises(client.ProviderError):
            client.search("99001")
    assert len(calls) == 1
    now[0] += client.DISCOVERY_RETRY + 1
    with pytest.raises(client.ProviderError):
        client.search("99001")
    assert len(calls) == 2


def test_store_search_parses_and_caches_results(monkeypatch):
    payload = (
        b'{"siteSearchResults": ['
        b'{"siteId": "0102", "displayName": "Falt", "city": "Stockholm"},'
        b'{"siteId": "", "displayName": "Skipped"}'
        b"]}"
    )

    def handler(request):
        if request.full_url.startswith(client.API + "/sitesearch/site"):
            return 200, payload
        return 200, b'src="/_next/static/chunks/app.js" NEXT_PUBLIC_API_KEY_APIM:"k1"'

    calls = install(monkeypatch, handler)
    first = client.search_stores("Falt")
    second = client.search_stores("Falt")
    assert first == second == (client.Store(site_id="0102", name="Falt", city="Stockholm"),)
    assert sum("/sitesearch/site" in req.full_url for req in calls) == 1
    assert client.search_stores("   ") == ()


def test_product_thumbnail_fetches_small_variant_and_caches(monkeypatch):
    client._image_urls.clear()
    client._image_urls["9900101"] = (
        "https://product-cdn.systembolaget.se/productimages/1/1_800.webp"
    )
    calls = install(monkeypatch, lambda request: (200, b"thumb-png"))
    first = client.product_thumbnail("9900101")
    second = client.product_thumbnail("9900101")
    assert first == second == (b"thumb-png", "image/png")
    assert [req.full_url for req in calls] == [
        "https://product-cdn.systembolaget.se/productimages/1/1_200.png"
    ]
    assert client.product_thumbnail("unknown") is None


def test_product_thumbnail_caches_cdn_failures_briefly(monkeypatch):
    client._image_urls.clear()
    client._image_urls["9900102"] = (
        "https://product-cdn.systembolaget.se/productimages/2/2_800.webp"
    )
    calls = install(monkeypatch, lambda request: (503, b""))
    assert client.product_thumbnail("9900102") is None
    assert client.product_thumbnail("9900102") is None
    assert len(calls) == 1


def test_search_passes_and_enforces_wine_type_filter(monkeypatch):
    payload = (
        b'{"metadata": {"nextPage": -1}, "products": ['
        b'{"productId": "1", "productNumber": "101", "productNameBold": "Red", '
        b'"categoryLevel1": "Vin", "categoryLevel2": "R\\u00f6tt vin", "volume": 750},'
        b'{"productId": "2", "productNumber": "102", "productNameBold": "White", '
        b'"categoryLevel1": "Vin", "categoryLevel2": "Vitt vin", "volume": 750}'
        b"]}"
    )

    def handler(request):
        if "/productsearch/search" in request.full_url:
            return 200, payload
        return 200, b'src="/_next/static/chunks/app.js" NEXT_PUBLIC_API_KEY_APIM:"k1"'

    calls = install(monkeypatch, handler)
    page = client.search("Piemonte", 1, "Rött vin")
    assert [p.article_number for p in page.products] == ["101"]
    search_urls = [req.full_url for req in calls if "/productsearch/search" in req.full_url]
    assert len(search_urls) == 1 and "categoryLevel2=R%C3%B6tt+vin" in search_urls[0]


ROW = {
    "productId": "43098269",
    "productNumber": "7281901",
    "productNumberShort": "72819",
    "productNameBold": "This is The Idiot",
    "productNameThin": "Pinot Noir",
    "producerName": "Synthetic Producer",
    "categoryLevel1": "Vin",
    "categoryLevel2": "Rött vin",
    "categoryLevel3": "Mjukt & Bärigt",
    "country": "Italien",
    "originLevel1": "Trevenezie",
    "bottleText": "Lättare glasflaska",
    "color": "Röd färg.",
    "taste": "Bärig smak med inslag av fat.",
    "usage": "Serveras vid cirka 16°C.",
    "alcoholPercentage": 12.5,
    "sugarContentGramPer100ml": "0.7",
    "tasteClocks": [
        {"key": "TasteClockBody", "value": 5},
        {"key": "TasteClockRoughness", "value": 5},
        {"key": "TasteClockFruitacid", "value": 9},
    ],
    "isOrganic": True,
    "isDiscontinued": False,
    "volume": 750,
}


def test_the_tasting_profile_is_read_from_the_search_row():
    product = client._product(ROW)
    assert product.country == "Italien" and product.origin == "Trevenezie"
    assert product.taste_group == "Mjukt & Bärigt"
    assert product.packaging == "Lättare glasflaska"
    assert product.colour == "Röd färg." and product.taste == "Bärig smak med inslag av fat."
    assert product.serving == "Serveras vid cirka 16°C."
    assert str(product.alcohol) == "12.5" and str(product.sugar_g_per_100ml) == "0.7"
    assert product.taste_clocks == (("body", 5), ("roughness", 5), ("fruitacid", 9))
    assert product.is_organic is True and product.is_discontinued is False
    # A row without the tasting block is not an error: the fields stay empty.
    sparse = client._product({"productNumber": "1", "categoryLevel1": "Vin"})
    assert sparse.taste_clocks == () and sparse.alcohol is None and sparse.country == ""


def test_a_non_finite_number_is_not_a_price_or_a_strength():
    # JSON accepts Infinity and NaN, and a DecimalField cannot store either.
    row = dict(
        ROW,
        price=float("inf"),
        alcoholPercentage=float("nan"),
        sugarContentGramPer100ml=float("-inf"),
    )
    product = client._product(row)
    assert product.price is None and product.alcohol is None
    assert product.sugar_g_per_100ml is None


def page(body):
    return b'<html><script id="__NEXT_DATA__" type="application/json">' + body + b"</script></html>"


def test_the_aroma_sentence_comes_from_the_product_page(monkeypatch):
    payload = rb'{"props":{"pageProps":{"product":{"aroma":"B\u00e4rig doft.","taste":"Smak."}}}}'
    calls = install(monkeypatch, lambda request: (200, page(payload)))
    assert client.product_aroma("7281901") == "Bärig doft."
    assert calls[0].full_url == "https://www.systembolaget.se/produkt/vin/7281901/"


@pytest.mark.parametrize(
    "handler",
    [
        lambda request: (404, b""),
        lambda request: (200, b"<html>no payload</html>"),
        lambda request: (200, page(b"not json")),
        lambda request: (200, page(b'{"props":{"aroma":null}}')),
    ],
    ids=["missing-page", "no-payload", "bad-json", "empty-aroma"],
)
def test_a_missing_aroma_is_empty_rather_than_an_error(monkeypatch, handler):
    install(monkeypatch, handler)
    assert client.product_aroma("7281901") == ""


def test_the_aroma_is_only_read_for_an_article_number(monkeypatch):
    calls = install(monkeypatch, lambda request: (200, page(b"{}")))
    assert client.product_aroma("../../etc/passwd") == ""
    assert client.product_aroma("") == ""
    assert calls == []


@pytest.mark.parametrize(
    "value, expected",
    [
        (float("inf"), ()),
        (float("-inf"), ()),
        (float("nan"), ()),
        (True, ()),
        ("Rött", ()),
        (None, ()),
        (5.9, (("body", 5),)),
    ],
    ids=["inf", "-inf", "nan", "boolean", "text", "null", "fraction"],
)
def test_a_clock_value_is_only_kept_when_it_is_a_number(value, expected):
    row = dict(ROW, tasteClocks=[{"key": "TasteClockBody", "value": value}])
    assert client._product(row).taste_clocks == expected


def test_a_related_products_aroma_does_not_hide_the_products_own(monkeypatch):
    # A related-products block can carry its own aroma before the product itself.
    payload = (
        rb'{"related":[{"productNumber":"999","aroma":"Annat vin."}],'
        rb'"product":{"productNumber":"7281901","aroma":"R\u00e4tt doft."}}'
    )
    install(monkeypatch, lambda request: (200, page(payload)))
    assert client.product_aroma("7281901") == "Rätt doft."


def test_another_products_aroma_is_not_stored(monkeypatch):
    payload = rb'{"product":{"productNumber":"999","aroma":"Annat vin."}}'
    install(monkeypatch, lambda request: (200, page(payload)))
    assert client.product_aroma("7281901") == ""


def test_a_non_string_aroma_is_empty(monkeypatch):
    payload = rb'{"product":{"productNumber":"7281901","aroma":{"nested":"fel"}}}'
    install(monkeypatch, lambda request: (200, page(payload)))
    assert client.product_aroma("7281901") == ""
