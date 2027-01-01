"""Wine catalogue reads, wine creation and the Systembolaget import."""

from django.db.models import Count, Q
from django.http import FileResponse, Http404
from ninja import Query, Router, Status

from cellar import imports
from cellar.forms import ImportWineForm, WineForm
from cellar.images import display_image, open_variant, save_wine_form
from cellar.models import Bottle, Review, Wine
from cellar.search import search_wines
from cellar.services import add_bottles, consume_bottle
from integrations.systembolaget import client as systembolaget
from integrations.systembolaget.client import ProviderError

from ..contract import STATUS_CODES, ApiError, envelope
from ..schemas import (
    BottleAddIn,
    BottleConsumeIn,
    WineCreateIn,
    WineDetailOut,
    WineImportIn,
    WineListOut,
    WriteOut,
    bottle_item,
    review_item,
    wine_item,
)
from . import run_write

router = Router()

AVAILABLE = Q(bottles__state=Bottle.State.AVAILABLE)

# Embedded detail lists are capped so a large cellar cannot produce an
# unbounded response; the list endpoints paginate the full history.
EMBEDDED_LIST_LIMIT = 100


@router.get("/wines", response=WineListOut, tags=["wines"], summary="List wines")
def list_wines(
    request,
    q: str = "",
    archived: bool = False,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    wines = Wine.objects.filter(archived=archived)
    if q.strip():
        wines = search_wines(wines, q.strip()[:200])
    total = wines.count()
    page = list(
        wines.annotate(available_bottles=Count("bottles", filter=AVAILABLE))[
            offset : offset + limit
        ]
    )
    return {
        **envelope(),
        "count": total,
        "limit": limit,
        "offset": offset,
        "items": [wine_item(wine) for wine in page],
    }


@router.post("/wines", response={201: WineDetailOut}, tags=["wines"], summary="Create a wine")
def create_wine(request, payload: WineCreateIn):
    # No photo upload over JSON: the photo and remove_photo form fields stay unset.
    form = WineForm(
        data={
            "name": payload.name,
            "producer": payload.producer,
            "wine_type": payload.wine_type,
            "country": payload.country,
            "region": payload.region,
            "grapes_text": ", ".join(payload.grapes),
            "volume_ml": payload.volume_ml,
            "vintage_year": payload.vintage_year,
            "article_number": payload.article_number or "",
            "notes": payload.notes,
            "taste_group": payload.taste_group,
            "packaging": payload.packaging,
            "colour": payload.colour,
            "aroma": payload.aroma,
            "taste": payload.taste,
            "serving": payload.serving,
            "alcohol_percentage": payload.alcohol_percentage,
            "sugar_g_per_100ml": payload.sugar_g_per_100ml,
        }
    )
    if not form.is_valid():
        raise ApiError(422, "validation_error", STATUS_CODES[422][1], form.errors.get_json_data())
    wine = save_wine_form(form)
    return Status(201, {**envelope(), "wine": wine_item(wine), "bottles": [], "reviews": []})


# Registered before /wines/{wine_id}: ninja matches path parameters as strings,
# so "import" would otherwise be swallowed by the detail route.
@router.post(
    "/wines/import",
    response={201: WineDetailOut},
    tags=["wines"],
    summary="Import from Systembolaget",
)
def import_wine(request, payload: WineImportIn):
    article = payload.article_number.strip()
    if not article.isdigit():
        raise ApiError(422, "invalid_article", imports.message("invalid_article"))
    existing = Wine.objects.filter(article_number=article).first()
    if existing:
        raise ApiError(
            409,
            "already_imported",
            "That product is already in your catalogue.",
            {"wine_id": existing.pk},
        )
    try:
        product = systembolaget.product(article)
    except ProviderError as exc:
        status = 429 if exc.reason == "rate_limited" else 502
        raise ApiError(
            status, "provider_error", imports.message(exc.reason), {"reason": exc.reason}
        ) from exc
    except ValueError:
        raise ApiError(422, "invalid_article", imports.message("invalid_article")) from None
    if product is None or product.category != systembolaget.WINE_CATEGORY:
        # Search filters wine-only; a direct article lookup must not import anything else.
        raise ApiError(404, "not_found", "Systembolaget has no wine with that article number.")
    # The provider's own fields are the submission; correct them in the UI afterwards.
    form = ImportWineForm(data=imports.initial(product))
    if not form.is_valid():
        raise ApiError(422, "validation_error", STATUS_CODES[422][1], form.errors.get_json_data())
    imports.apply_provider_fields(form.instance, product)
    wine = save_wine_form(form)
    imports.save_product_image(wine, product)
    imports.save_product_aroma(wine, product)
    return Status(201, {**envelope(), "wine": wine_item(wine), "bottles": [], "reviews": []})


@router.get("/wines/{wine_id}", response=WineDetailOut, tags=["wines"], summary="Wine detail")
def wine_detail(request, wine_id: int):
    wine = Wine.objects.annotate(available_bottles=Count("bottles", filter=AVAILABLE)).get(
        pk=wine_id
    )
    bottles = (
        Bottle.objects.filter(wine=wine)
        .select_related("wine", "location")
        .order_by("-acquired_at", "-pk")[:EMBEDDED_LIST_LIMIT]
    )
    reviews = Review.objects.filter(wine=wine).select_related("wine", "author")[
        :EMBEDDED_LIST_LIMIT
    ]
    return {
        **envelope(),
        "wine": wine_item(wine),
        "bottles": [bottle_item(bottle) for bottle in bottles],
        "reviews": [review_item(review) for review in reviews],
    }


@router.get("/wines/{wine_id}/image/{variant}", tags=["wines"], summary="Wine photo")
def wine_photo(request, wine_id: int, variant: str):
    """Serve a photo derivative; the original file is never exposed."""
    wine = Wine.objects.get(pk=wine_id)
    image = display_image(wine.pk)
    if image is None:
        raise Http404
    return FileResponse(
        open_variant(image, variant),
        content_type="image/webp",
        filename=f"wine-{wine.pk}.webp",
    )


@router.post("/wines/{wine_id}/bottles", response=WriteOut, tags=["bottles"], summary="Add bottles")
def add_wine_bottles(request, wine_id: int, payload: BottleAddIn):
    return run_write(
        request,
        "add",
        add_bottles,
        wine_id=wine_id,
        location_id=payload.location_id,
        quantity=payload.quantity,
        vintage_year=payload.vintage_year,
        purchase_price=payload.purchase_price,
    )


@router.post(
    "/wines/{wine_id}/consume", response=WriteOut, tags=["bottles"], summary="Consume a bottle"
)
def consume_wine_bottle(request, wine_id: int, payload: BottleConsumeIn):
    # The service filters by wine without loading it; an unknown wine is a 404.
    Wine.objects.get(pk=wine_id)
    return run_write(
        request,
        "consume",
        consume_bottle,
        wine_id=wine_id,
        bottle_id=payload.bottle_id,
        location_scope=payload.location_scope,
    )
