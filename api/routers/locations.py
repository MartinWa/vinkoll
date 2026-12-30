"""Storage location reads."""

from django.db.models import Count, Q
from ninja import Query, Router

from cellar.models import Bottle, Location

from ..contract import envelope
from ..schemas import LocationListOut, location_item

router = Router()


@router.get("/locations", response=LocationListOut, tags=["locations"], summary="List locations")
def list_locations(
    request,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    locations = Location.objects.annotate(
        available_bottles=Count("bottles", filter=Q(bottles__state=Bottle.State.AVAILABLE))
    )
    total = locations.count()
    page = list(locations[offset : offset + limit])
    return {
        **envelope(),
        "count": total,
        "limit": limit,
        "offset": offset,
        "items": [location_item(location) for location in page],
    }
