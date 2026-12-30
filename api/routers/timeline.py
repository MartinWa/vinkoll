"""The inventory timeline, newest event first."""

from ninja import Query, Router

from cellar.models import InventoryEvent

from ..contract import envelope
from ..schemas import TimelineListOut, timeline_item

router = Router()


@router.get("/timeline", response=TimelineListOut, tags=["timeline"], summary="Inventory timeline")
def list_timeline(
    request,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    events = InventoryEvent.objects.select_related("operation__actor", "bottle__wine").order_by(
        "-pk"
    )
    total = events.count()
    page = list(events[offset : offset + limit])
    return {
        **envelope(),
        "count": total,
        "limit": limit,
        "offset": offset,
        "items": [timeline_item(event) for event in page],
    }
