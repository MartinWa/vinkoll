"""Request and response schemas for the API, plus the row-to-dict serializers.

Decimals are declared as ``Decimal`` and serialize as strings, so a price never
loses its cents to a float.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from django.utils.translation import gettext_lazy as _
from ninja import Schema
from pydantic import ConfigDict, Field, field_validator

from cellar.models import Bottle, InventoryEvent, Location, Review, Wine

WINE_TYPES = Literal["red", "white", "rose", "sparkling", "dessert", "fortified", "other"]
VINTAGE_KINDS = Literal["year", "unknown", "non_vintage"]
BOTTLE_STATES = Literal["available", "consumed", "removed"]
REMOVAL_REASONS = Literal["gift", "loss", "adjustment"]
LOCATION_SCOPES = r"^(all|unassigned|\d{1,19})$"


def _quantize(value: Decimal | None, places: str) -> Decimal | None:
    """Pad a decimal so equivalent JSON inputs ("129.50" vs 129.5) fingerprint identically.

    The Field constraints reject NaN, infinities and excess precision first, so
    the quantize itself cannot fail.
    """
    return value.quantize(Decimal(places)) if value is not None else None


class Envelope(Schema):
    contract_version: str
    generated_at: str


# --- Inputs (extra keys are rejected) -------------------------------------


class WineCreateIn(Schema):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    producer: str = Field("", max_length=200)
    wine_type: WINE_TYPES = "red"
    country: str = Field("", max_length=100)
    region: str = Field("", max_length=200)
    grapes: list[str] = []
    volume_ml: int = Field(750, ge=1)
    article_number: str | None = Field(None, max_length=20)
    notes: str = ""
    taste_group: str = Field("", max_length=100)
    packaging: str = Field("", max_length=100)
    colour: str = Field("", max_length=200)
    aroma: str = ""
    taste: str = ""
    serving: str = ""
    alcohol_percentage: Decimal | None = None
    sugar_g_per_100ml: Decimal | None = None


class WineImportIn(Schema):
    model_config = ConfigDict(extra="forbid")

    article_number: str = Field(min_length=1, max_length=20)


class BottleAddIn(Schema):
    model_config = ConfigDict(extra="forbid")

    location_id: int | None = None
    quantity: int = Field(ge=1, le=1000)
    vintage_kind: VINTAGE_KINDS = "unknown"
    vintage_year: int | None = Field(None, ge=1800, le=2200)
    purchase_price: Decimal | None = Field(
        None, ge=0, max_digits=10, decimal_places=2, allow_inf_nan=False
    )

    @field_validator("purchase_price")
    @classmethod
    def normalize_price(cls, value):
        return _quantize(value, "0.01")


class BottleConsumeIn(Schema):
    model_config = ConfigDict(extra="forbid")

    bottle_id: int | None = None
    location_scope: str = Field("all", pattern=LOCATION_SCOPES)


class BottleEditIn(Schema):
    """A replace, not a partial update: every editable field must be sent.

    The web form always submits all of them, and edit_bottle assigns each one
    unconditionally, so an omitted field would be silently reset.
    """

    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=0)
    location_id: int | None
    vintage_kind: VINTAGE_KINDS
    vintage_year: int | None = Field(ge=1800, le=2200)
    purchase_price: Decimal | None = Field(
        ge=0, max_digits=10, decimal_places=2, allow_inf_nan=False
    )

    @field_validator("purchase_price")
    @classmethod
    def normalize_price(cls, value):
        return _quantize(value, "0.01")


class BottleRemoveIn(Schema):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=0)
    reason: REMOVAL_REASONS
    location_scope: str = Field("all", pattern=LOCATION_SCOPES)


class ReviewCreateIn(Schema):
    model_config = ConfigDict(extra="forbid")

    date: date
    score: Decimal | None = Field(None, max_digits=2, decimal_places=1, allow_inf_nan=False)
    notes: str = ""

    @field_validator("score")
    @classmethod
    def half_star_steps(cls, value):
        value = _quantize(value, "0.1")
        if value is not None and value not in [Decimal(n) / 2 for n in range(2, 11)]:
            raise ValueError(_("Choose 1–5 stars in half-star steps."))
        return value


# --- Outputs ---------------------------------------------------------------


class MeOut(Envelope):
    username: str
    token_name: str
    token_prefix: str


class WineItem(Schema):
    id: int
    name: str
    producer: str
    wine_type: str
    country: str
    region: str
    grapes: list[str]
    volume_ml: int
    article_number: str | None
    short_article_number: str
    retail_price: Decimal | None
    alcohol_percentage: Decimal | None
    sugar_g_per_100ml: Decimal | None
    packaging: str
    colour: str
    aroma: str
    taste: str
    serving: str
    taste_clocks: dict[str, int]
    is_organic: bool
    is_discontinued: bool
    notes: str
    archived: bool
    available_bottles: int


class BottleItem(Schema):
    id: int
    wine_id: int
    wine_name: str
    state: str
    version: int
    vintage_kind: str
    vintage_year: int | None
    location_id: int | None
    location_name: str | None
    purchase_price: Decimal | None
    acquired_at: datetime


class ReviewItem(Schema):
    id: int
    wine_id: int
    wine_name: str
    author: str
    date: date
    score: Decimal | None
    notes: str
    created_at: datetime


class LocationItem(Schema):
    id: int
    name: str
    archived: bool
    available_bottles: int


class TimelineItem(Schema):
    id: int
    operation: UUID
    kind: str
    actor: str
    created_at: datetime
    bottle_id: int
    wine_id: int
    wine_name: str
    reason: str
    previous: dict
    current: dict


class OperationItem(Schema):
    token: UUID
    kind: str
    created_at: datetime


class PageOut(Envelope):
    count: int
    limit: int
    offset: int


class WineListOut(PageOut):
    items: list[WineItem]


class WineDetailOut(Envelope):
    wine: WineItem
    bottles: list[BottleItem]
    reviews: list[ReviewItem]


class BottleListOut(PageOut):
    items: list[BottleItem]


class ReviewListOut(PageOut):
    items: list[ReviewItem]


class LocationListOut(PageOut):
    items: list[LocationItem]


class TimelineListOut(PageOut):
    items: list[TimelineItem]


class WriteOut(Envelope):
    operation: OperationItem
    bottle_ids: list[int]


# --- Serializers ------------------------------------------------------------


def wine_item(wine: Wine) -> dict:
    return {
        "id": wine.pk,
        "name": wine.name,
        "producer": wine.producer,
        "wine_type": wine.wine_type,
        "country": wine.country,
        "region": wine.region,
        "grapes": wine.grapes,
        "volume_ml": wine.volume_ml,
        "article_number": wine.article_number,
        "short_article_number": wine.short_article_number,
        "retail_price": wine.retail_price,
        "alcohol_percentage": wine.alcohol_percentage,
        "sugar_g_per_100ml": wine.sugar_g_per_100ml,
        "packaging": wine.packaging,
        "colour": wine.colour,
        "aroma": wine.aroma,
        "taste": wine.taste,
        "serving": wine.serving,
        "taste_clocks": wine.taste_clocks or {},
        "is_organic": wine.is_organic,
        "is_discontinued": wine.is_discontinued,
        "notes": wine.notes,
        "archived": wine.archived,
        "available_bottles": getattr(wine, "available_bottles", 0),
    }


def bottle_item(bottle: Bottle) -> dict:
    return {
        "id": bottle.pk,
        "wine_id": bottle.wine_id,
        "wine_name": bottle.wine.name,
        "state": bottle.state,
        "version": bottle.version,
        "vintage_kind": bottle.vintage_kind,
        "vintage_year": bottle.vintage_year,
        "location_id": bottle.location_id,
        "location_name": bottle.location.name if bottle.location else None,
        "purchase_price": bottle.purchase_price,
        "acquired_at": bottle.acquired_at,
    }


def review_item(review: Review) -> dict:
    return {
        "id": review.pk,
        "wine_id": review.wine_id,
        "wine_name": review.wine.name,
        "author": review.author.username,
        "date": review.date,
        "score": review.score,
        "notes": review.notes,
        "created_at": review.created_at,
    }


def location_item(location: Location) -> dict:
    return {
        "id": location.pk,
        "name": location.name,
        "archived": location.archived,
        "available_bottles": getattr(location, "available_bottles", 0),
    }


def timeline_item(event: InventoryEvent) -> dict:
    return {
        "id": event.pk,
        "operation": event.operation_id,
        "kind": event.operation.kind,
        "actor": event.operation.actor.username,
        "created_at": event.operation.created_at,
        "bottle_id": event.bottle_id,
        "wine_id": event.bottle.wine_id,
        "wine_name": event.bottle.wine.name,
        "reason": event.reason,
        "previous": event.previous,
        "current": event.current,
    }
