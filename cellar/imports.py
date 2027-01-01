"""Provider product data mapped onto a wine profile, and its optional private image."""

import logging

from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from integrations.systembolaget import client
from integrations.systembolaget.client import ProviderError

from .images import import_wine_image
from .models import Wine

logger = logging.getLogger(__name__)

WINE_TYPES = {
    "Rött vin": Wine.Type.RED,
    "Vitt vin": Wine.Type.WHITE,
    "Rosévin": Wine.Type.ROSE,
    "Mousserande vin": Wine.Type.SPARKLING,
    "Starkvin": Wine.Type.FORTIFIED,
    "Dessertvin": Wine.Type.DESSERT,
}
TYPE_TO_CATEGORY = {code: category for category, code in WINE_TYPES.items()}
FILTER_TYPES = [(code, Wine.Type(code).label) for code in TYPE_TO_CATEGORY]

MESSAGES = {
    "unavailable": _(
        "Systembolaget could not be reached. Your cellar is unaffected; try again later "
        "or enter the wine manually."
    ),
    "rate_limited": _("Systembolaget is limiting requests right now. Try again in a few minutes."),
    "malformed": _(
        "Systembolaget sent an answer Vinkoll could not read. Enter the wine manually instead."
    ),
    "invalid_article": _("Enter the article number with digits only, or search by name."),
}


STORE_MESSAGES = {
    "unavailable": _(
        "Systembolaget could not be reached. Try again later or enter the store manually."
    ),
    "rate_limited": _("Systembolaget is limiting requests right now. Try again in a few minutes."),
    "malformed": _(
        "Systembolaget sent an answer Vinkoll could not read. Enter the store manually instead."
    ),
}


def message(reason):
    return MESSAGES.get(reason, MESSAGES["unavailable"])


def store_message(reason):
    return STORE_MESSAGES.get(reason, STORE_MESSAGES["unavailable"])


def groups(products):
    """Package variants of one wine stay in one row so the size is chosen once."""
    found = {}
    for product in products:
        found.setdefault((product.name, product.producer, product.type), []).append(product)
    result = []
    for (name, producer, wine_type_name), items in found.items():
        ordered = sorted(items, key=lambda item: item.volume_ml or 0)
        wine_type = WINE_TYPES.get(wine_type_name, Wine.Type.OTHER)
        result.append(
            {
                "name": name,
                "producer": producer,
                "wine_type": wine_type,
                "wine_type_display": Wine.Type(wine_type).label,
                "preview_article": next(
                    (item.article_number for item in ordered if item.image_url), ""
                ),
                "products": ordered,
            }
        )
    return result


def initial(product):
    """Prefilled form values; the household may correct anything before saving."""
    return {
        "article_number": product.article_number,
        "name": product.name,
        "producer": product.producer,
        "wine_type": WINE_TYPES.get(product.type, Wine.Type.OTHER),
        "country": product.country,
        "region": product.origin,
        "grapes_text": ", ".join(product.grapes),
        "volume_ml": product.volume_ml or 750,
        "vintage_year": product.vintage,
    }


def apply_provider_fields(wine, product):
    """What the provider says about the product; the price paid stays a per-bottle field."""
    if product is None:
        return wine
    wine.retail_price = product.price
    wine.retail_price_source = "Systembolaget"
    wine.retail_price_retrieved_at = timezone.now()
    wine.short_article_number = product.short_number
    wine.alcohol_percentage = product.alcohol
    wine.taste_group = product.taste_group[:100]
    wine.packaging = product.packaging[:100]
    wine.colour = product.colour[:200]
    wine.taste = product.taste
    wine.serving = product.serving
    wine.sugar_g_per_100ml = product.sugar_g_per_100ml
    wine.taste_clocks = dict(product.taste_clocks)
    wine.is_organic = product.is_organic
    wine.is_discontinued = product.is_discontinued
    return wine


def save_product_aroma(wine, product):
    """The aroma sentence, which needs one page read. A failure leaves it empty."""
    if product is None:
        return
    try:
        aroma = client.product_aroma(product.article_number)
        if aroma:
            Wine.objects.filter(pk=wine.pk).update(aroma=aroma)
            wine.aroma = aroma
    except Exception:
        # The profile is already saved; an optional field must never undo that.
        logger.exception("Could not read or store the aroma for wine %s", wine.pk)


def save_product_image(wine, product):
    """One private copy of the product image; the profile stays saved if it is unavailable."""
    if product is None or not product.image_url:
        return None
    try:
        data = client.product_image(product.image_url)
    except ProviderError as exc:
        logger.warning("No imported image for wine %s: %s", wine.pk, exc.reason)
        return None
    return import_wine_image(wine, data, product.image_url)
