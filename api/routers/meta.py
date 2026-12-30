"""Token identity."""

from ninja import Router

from ..contract import envelope
from ..schemas import MeOut

router = Router()


@router.get("/me", response=MeOut, tags=["meta"], summary="Token identity")
def me(request):
    token = request.api_token
    return {
        **envelope(),
        "username": request.auth.username,
        "token_name": token.name,
        "token_prefix": token.prefix,
    }
