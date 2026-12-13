"""Provider product data mapped onto a wine profile. Nothing here writes to the cellar."""

from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .models import Wine

WINE_TYPES = {
    "Rött vin": Wine.Type.RED,
    "Vitt vin": Wine.Type.WHITE,
    "Rosévin": Wine.Type.ROSE,
    "Mousserande vin": Wine.Type.SPARKLING,
    "Starkvin": Wine.Type.FORTIFIED,
    "Dessertvin": Wine.Type.DESSERT,
}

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


def message(reason):
    return MESSAGES.get(reason, MESSAGES["unavailable"])


def groups(products):
    """Package variants of one wine stay in one row so the size is chosen once."""
    found = {}
    for product in products:
        found.setdefault((product.name, product.producer, product.type), []).append(product)
    return [
        {
            "name": name,
            "producer": producer,
            "products": sorted(items, key=lambda item: item.volume_ml or 0),
        }
        for (name, producer, _type), items in found.items()
    ]


def initial(product):
    """Prefilled form values; the household may correct anything before saving."""
    return {
        "article_number": product.article_number,
        "name": product.name,
        "producer": product.producer,
        "wine_type": WINE_TYPES.get(product.type, Wine.Type.OTHER),
        "grapes_text": ", ".join(product.grapes),
        "volume_ml": product.volume_ml or 750,
    }


def apply_provider_fields(wine, product):
    """Retail price is provider data; the price paid stays a per-bottle field."""
    if product is None:
        return wine
    wine.retail_price = product.price
    wine.retail_price_source = "Systembolaget"
    wine.retail_price_retrieved_at = timezone.now()
    wine.short_article_number = product.short_number
    return wine
