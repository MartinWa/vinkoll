"""Review reads and the review write."""

from ninja import Query, Router

from cellar.models import Review, Wine
from cellar.services import append_review

from ..contract import envelope
from ..schemas import ReviewCreateIn, ReviewListOut, WriteOut, review_item
from . import operation_token, write_out

router = Router()


@router.get("/reviews", response=ReviewListOut, tags=["reviews"], summary="List reviews")
def list_reviews(
    request,
    wine_id: int | None = None,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    reviews = Review.objects.select_related("wine", "author")
    if wine_id is not None:
        reviews = reviews.filter(wine_id=wine_id)
    total = reviews.count()
    page = list(reviews[offset : offset + limit])
    return {
        **envelope(),
        "count": total,
        "limit": limit,
        "offset": offset,
        "items": [review_item(review) for review in page],
    }


@router.post(
    "/wines/{wine_id}/reviews", response=WriteOut, tags=["reviews"], summary="Append a review"
)
def append_wine_review(request, wine_id: int, payload: ReviewCreateIn):
    # The service would report an unknown wine as a validation error; it is a 404.
    Wine.objects.get(pk=wine_id)
    operation = append_review(
        token=operation_token(request),
        actor=request.auth,
        wine_id=wine_id,
        date=payload.date,
        score=payload.score,
        notes=payload.notes,
    )
    return write_out(operation)
