"""Bounded, cached Systembolaget adapters.

Every call is user-triggered, time- and size-bounded, and made from the backend.
A discovered upstream credential stays in memory: it never appears in a URL, a
log line or a saved record. Failures raise :class:`ProviderError` so a caller can
tell an outage from an empty result.
"""

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from decimal import Decimal

WEBSITE = "https://www.systembolaget.se"
API = "https://api-extern.systembolaget.se/sb-api-ecommerce/v1"
USER_AGENT = "Vinkoll/0.1"
TIMEOUT = 8
MAX_BYTES = 4 * 1024 * 1024
# The image host answers the bare address from a product's ``images`` list with 404, so the
# size and file type must be part of the address. WebP keeps the cut-out background the jpg
# variant flattens onto white, and is a sixth of the png size.
IMAGE_VARIANT = "_800.webp"
IMAGE_THUMB_VARIANT = "_200.png"
IMAGE_HOST = "product-cdn.systembolaget.se"
PAGE_SIZE = 10
WINE_CATEGORY = "Vin"
SEARCH_TTL = 600
STORE_SEARCH_TTL = 300
THUMBNAIL_TTL = 1800
THUMBNAIL_MISS_TTL = 60
DETAIL_TTL = 14400
LOOKUP_PAGES = 2
CREDENTIAL_TTL = 3600
DISCOVERY_CHUNKS = 40
DISCOVERY_BUDGET = 60
DISCOVERY_RETRY = 30
CACHE_LIMIT = 128

_CHUNK = re.compile(rb'src="(/_next/static/chunks/[^"?]+\.js)"')
_CREDENTIAL = re.compile(rb'NEXT_PUBLIC_API_KEY_APIM:"([^"\s]+)"')
_PAGE_PAYLOAD = re.compile(
    rb'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.S
)
_PRODUCT_LINK = re.compile(
    r"^https?://(?:www\.)?systembolaget\.se/produkt/[^/?#]+/(\d{1,20})/?(?:[?#].*)?$"
)

_cache: dict[tuple, tuple[object, float]] = {}
_image_urls: dict[str, str] = {}
_credential: dict[str, object] = {"key": None, "expires": 0.0, "retry_after": 0.0}


class ProviderError(Exception):
    """A call that produced no usable answer. ``reason`` is a stable code."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Product:
    """One package variant as reported upstream. Identifiers stay separate strings."""

    product_id: str
    article_number: str
    short_number: str
    name: str
    producer: str
    category: str
    type: str
    volume_ml: int | None
    vintage: int | None
    grapes: tuple[str, ...]
    price: Decimal | None
    image_url: str = ""
    country: str = ""
    origin: str = ""
    taste_group: str = ""
    packaging: str = ""
    colour: str = ""
    taste: str = ""
    serving: str = ""
    alcohol: Decimal | None = None
    sugar_g_per_100ml: Decimal | None = None
    taste_clocks: tuple[tuple[str, int], ...] = ()
    is_organic: bool = False
    is_discontinued: bool = False


@dataclass(frozen=True)
class SearchPage:
    products: tuple[Product, ...]
    next_page: int | None


@dataclass(frozen=True)
class Store:
    """One Systembolaget store returned by site search."""

    site_id: str
    name: str
    city: str


def request(url, key=None):
    """One bounded GET, returning ``(status, body)``."""
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if key:
        headers |= {"Origin": WEBSITE, "Ocp-Apim-Subscription-Key": key}
    try:
        with urllib.request.urlopen(
            urllib.request.Request(url, headers=headers), timeout=TIMEOUT
        ) as response:
            status, body = response.status, response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except OSError:  # covers timeouts, DNS and connection failures
        raise ProviderError("unavailable") from None
    if len(body) > MAX_BYTES:
        raise ProviderError("unavailable")
    return status, body


def credential(force=False):
    """The discovered upstream key, cached in memory and renewed when forced."""
    if not force and _credential["key"] and time.monotonic() < _credential["expires"]:
        return _credential["key"]
    if not force and time.monotonic() < _credential["retry_after"]:
        # A failing discovery is remembered briefly so one search cannot stall the server.
        raise ProviderError("unavailable")
    try:
        key = discover()
    except ProviderError:
        _credential.update(expires=0.0, retry_after=time.monotonic() + DISCOVERY_RETRY)
        raise
    _credential.update(key=key, expires=time.monotonic() + CREDENTIAL_TTL, retry_after=0.0)
    return key


def discover():
    """Extract the website's API key from its JavaScript chunks."""
    status, body = request(WEBSITE)
    if status != 200:
        raise ProviderError("unavailable")
    chunks = list(dict.fromkeys(_CHUNK.findall(body)))[:DISCOVERY_CHUNKS]
    deadline = time.monotonic() + DISCOVERY_BUDGET
    for chunk in chunks:
        if time.monotonic() >= deadline:
            break
        status, body = request(WEBSITE + chunk.decode())
        if status != 200:
            continue
        if match := _CREDENTIAL.search(body):
            return match[1].decode()
    raise ProviderError("unavailable")


def api_json(url):
    """JSON from the authenticated API, rediscovering the key once after a 401."""
    status, body = request(url, credential())
    if status == 401:
        status, body = request(url, credential(force=True))
    return _json(status, body)


def search(query, page=1, wine_type=""):
    """One page of wine products for a name, producer, article number or product link."""
    text = _query_text(query)
    if not text:
        return SearchPage((), None)
    category2 = _text(wine_type)
    return _cached(
        ("search", text, page, category2), SEARCH_TTL, lambda: _search(text, page, category2)
    )


def product(article_number):
    """Cached exact match for one full article number, or ``None`` when unknown."""
    number = _query_text(article_number)
    if not number.isdigit():
        raise ValueError(article_number)
    return _cached(("product", number), DETAIL_TTL, lambda: _lookup(number))


def search_stores(query):
    """Cached Systembolaget store search by name, street or city."""
    text = _query_text(query)
    if not text:
        return ()
    return _cached(("stores", text), STORE_SEARCH_TTL, lambda: _search_stores(text))


def _search_stores(text):
    url = (
        API
        + "/sitesearch/site?"
        + urllib.parse.urlencode({"q": text, "includePredictions": "false"})
    )
    data = api_json(url)
    rows = data.get("siteSearchResults")
    if not isinstance(rows, list):
        raise ProviderError("malformed")
    stores = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        site_id = _text(row.get("siteId"))
        name = _text(row.get("displayName"))
        if not site_id or not name:
            continue
        stores.append(Store(site_id=site_id, name=name, city=_text(row.get("city"))))
        if len(stores) >= 12:
            break
    return tuple(stores)


def _search(text, page, category2=""):
    params = {
        "textQuery": text,
        "size": PAGE_SIZE,
        "page": page,
        "categoryLevel1": WINE_CATEGORY,
    }
    if category2:
        params["categoryLevel2"] = category2
    url = API + "/productsearch/search?" + urllib.parse.urlencode(params)
    data = api_json(url)
    rows = data.get("products")
    if not isinstance(rows, list):
        raise ProviderError("malformed")
    next_page = (data.get("metadata") or {}).get("nextPage")
    # The upstream filter is a hint: a mislabelled row must not become a wine profile.
    products = tuple(
        item
        for row in rows
        if isinstance(row, dict)
        if (item := _product(row)).category == WINE_CATEGORY
        and (not category2 or item.type == category2)
    )
    return SearchPage(products, next_page if isinstance(next_page, int) and next_page > 0 else None)


def _lookup(number):
    """The row whose article number matches exactly; a numeric query is only a hint."""
    page = 1
    # shortcut: an exact full number ranks on the first page, so two pages is the
    # safety margin before reporting not-found; widen it if upstream reorders numeric
    # matches.
    while page and page <= LOOKUP_PAGES:
        found = _search(number, page)
        for item in found.products:
            if item.article_number == number:
                return item
        # A page must advance, or a repeated nextPage would spin on the same response.
        page = found.next_page if (found.next_page or 0) > page else None
    return None


def _json(status, body):
    if status == 429:
        raise ProviderError("rate_limited")
    if status != 200:
        raise ProviderError("unavailable")
    try:
        data = json.loads(body)
    except ValueError:
        raise ProviderError("malformed") from None
    if not isinstance(data, dict):
        raise ProviderError("malformed")
    return data


def _query_text(value):
    text = (value or "").strip()
    if match := _PRODUCT_LINK.match(text):
        return match[1]
    return " ".join(text.split())


def _product(row):
    article_number = _text(row.get("productNumber"))
    image_url = _image_url(row)
    if article_number and image_url:
        _image_urls[article_number] = image_url
    return Product(
        product_id=_text(row.get("productId")),
        article_number=article_number,
        short_number=_text(row.get("productNumberShort")),
        name=" ".join(
            part
            for part in (_text(row.get("productNameBold")), _text(row.get("productNameThin")))
            if part
        ),
        producer=_text(row.get("producerName")),
        category=_text(row.get("categoryLevel1")),
        type=_text(row.get("categoryLevel2")),
        volume_ml=_number(row.get("volume")),
        vintage=_number(row.get("vintage")),
        grapes=tuple(_text(grape) for grape in row.get("grapes") or ()),
        price=_decimal(row.get("price")),
        image_url=image_url,
        country=_text(row.get("country")),
        origin=_text(row.get("originLevel1")),
        taste_group=_text(row.get("categoryLevel3")),
        packaging=_text(row.get("bottleText")),
        colour=_text(row.get("color")),
        taste=_text(row.get("taste")),
        serving=_text(row.get("usage")),
        alcohol=_decimal(row.get("alcoholPercentage")),
        sugar_g_per_100ml=_decimal(row.get("sugarContentGramPer100ml")),
        taste_clocks=_taste_clocks(row),
        is_organic=row.get("isOrganic") is True,
        is_discontinued=row.get("isDiscontinued") is True,
    )


def _taste_clocks(row):
    """The presented taste scales, in the provider's own order and naming."""
    clocks = row.get("tasteClocks")
    if not isinstance(clocks, list):
        return ()
    found = []
    for clock in clocks:
        if not isinstance(clock, dict):
            continue
        key = _text(clock.get("key")).removeprefix("TasteClock").lower()
        value = _number(clock.get("value"))
        if key and value is not None:
            found.append((key, value))
    return tuple(found)


def _image_url(row):
    images = row.get("images")
    if isinstance(images, list) and images and isinstance(images[0], dict):
        base = _text(images[0].get("imageUrl"))
        if base:
            return base + IMAGE_VARIANT
    return ""


def product_image(url):
    """One bounded image download. Only the provider's image host may be fetched."""
    parts = urllib.parse.urlsplit(url or "")
    if parts.scheme != "https" or parts.netloc != IMAGE_HOST:
        raise ProviderError("malformed")
    status, body = request(url)
    if status != 200 or not body:
        raise ProviderError("unavailable")
    return body


def product_aroma(article_number):
    """The aroma sentence, which only the product page carries. Empty when unavailable."""
    number = _text(article_number)
    if not number.isascii() or not number.isdecimal():
        return ""
    try:
        status, body = request(f"{WEBSITE}/produkt/vin/{number}/")
    except ProviderError:
        return ""
    if status != 200 or not (match := _PAGE_PAYLOAD.search(body)):
        return ""
    try:
        payload = json.loads(match[1])
    except ValueError:
        return ""
    for found in _objects(payload, "aroma"):
        # A payload can mention other products; only this article's own aroma may be stored.
        other = _text(found.get("productNumber"))
        if other and other != number:
            continue
        value = found.get("aroma")
        return " ".join(value.split()) if isinstance(value, str) else ""
    return ""


def _objects(node, key):
    """Every object in a page payload that carries ``key``, in document order."""
    if isinstance(node, dict):
        if key in node:
            yield node
        children = node.values()
    elif isinstance(node, list):
        children = node
    else:
        return
    for child in children:
        yield from _objects(child, key)


def product_thumbnail(article_number):
    """Cached small preview thumbnail for an article seen in search results."""
    url = _image_urls.get(_text(article_number), "")
    if not url or not url.endswith(IMAGE_VARIANT):
        return None
    thumb_url = url.removesuffix(IMAGE_VARIANT) + IMAGE_THUMB_VARIANT
    parts = urllib.parse.urlsplit(thumb_url)
    if parts.scheme != "https" or parts.netloc != IMAGE_HOST:
        return None
    key = ("thumb", thumb_url)
    hit = _cache.get(key)
    if hit and hit[1] > time.monotonic():
        return (hit[0], "image/png") if hit[0] else None
    body = _fetch_thumbnail(thumb_url)
    if len(_cache) >= CACHE_LIMIT:
        _cache.clear()
        _image_urls.clear()
    _cache[key] = (body, time.monotonic() + (THUMBNAIL_TTL if body else THUMBNAIL_MISS_TTL))
    return (body, "image/png") if body else None


def _fetch_thumbnail(url):
    try:
        status, body = request(url)
    except ProviderError:
        return b""
    return body if status == 200 and body else b""


def _text(value):
    return " ".join(str(value).split()) if value not in (None, "") else ""


def _number(value):
    # JSON true is also an int in Python, and a boolean is not a quantity.
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except TypeError, ValueError, ArithmeticError:
        # JSON accepts Infinity and NaN, and int(inf) raises OverflowError.
        return None


def _decimal(value):
    try:
        number = None if value is None else Decimal(str(value))
    except ArithmeticError:
        return None
    # Decimal accepts the strings "Infinity" and "NaN"; a DecimalField cannot store either.
    return number if number is None or number.is_finite() else None


def _cached(key, ttl, produce):
    hit = _cache.get(key)
    if hit and hit[1] > time.monotonic():
        return hit[0]
    value = produce()
    if value is not None:
        # An unknown article is not an answer: it may be listed later under the same number.
        if len(_cache) >= CACHE_LIMIT:
            _cache.clear()
            _image_urls.clear()
        _cache[key] = (value, time.monotonic() + ttl)
    return value
