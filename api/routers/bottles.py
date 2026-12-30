"""Bottle reads and the edit/remove writes."""

from ninja import Query, Router

from cellar.models import Bottle
from cellar.services import edit_bottle, remove_bottle

from ..contract import envelope
from ..schemas import (
    BOTTLE_STATES,
    BottleEditIn,
    BottleListOut,
    BottleRemoveIn,
    WriteOut,
    bottle_item,
)
from . import operation_token, write_out

router = Router()


@router.get("/bottles", response=BottleListOut, tags=["bottles"], summary="List bottles")
def list_bottles(
    request,
    wine_id: int | None = None,
    state: BOTTLE_STATES | None = None,
    location_id: int | None = None,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    bottles = Bottle.objects.select_related("wine", "location")
    if wine_id is not None:
        bottles = bottles.filter(wine_id=wine_id)
    if state is not None:
        bottles = bottles.filter(state=state)
    if location_id is not None:
        bottles = bottles.filter(location_id=location_id)
    total = bottles.count()
    page = list(bottles[offset : offset + limit])
    return {
        **envelope(),
        "count": total,
        "limit": limit,
        "offset": offset,
        "items": [bottle_item(bottle) for bottle in page],
    }


@router.patch("/bottles/{bottle_id}", response=WriteOut, tags=["bottles"], summary="Edit a bottle")
def edit_bottle_endpoint(request, bottle_id: int, payload: BottleEditIn):
    operation = edit_bottle(
        token=operation_token(request),
        actor=request.auth,
        bottle_id=bottle_id,
        version=payload.version,
        location_id=payload.location_id,
        vintage_kind=payload.vintage_kind,
        vintage_year=payload.vintage_year,
        purchase_price=payload.purchase_price,
    )
    return write_out(operation)


@router.post(
    "/bottles/{bottle_id}/remove", response=WriteOut, tags=["bottles"], summary="Remove a bottle"
)
def remove_bottle_endpoint(request, bottle_id: int, payload: BottleRemoveIn):
    operation = remove_bottle(
        token=operation_token(request),
        actor=request.auth,
        bottle_id=bottle_id,
        version=payload.version,
        reason=payload.reason,
        location_scope=payload.location_scope,
    )
    return write_out(operation)
