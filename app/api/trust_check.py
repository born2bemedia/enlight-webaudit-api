from fastapi import APIRouter, Request

from app.core.config import get_settings
from app.core.rate_limit import limiter
from app.models.schemas import TrustCheckRequest, TrustCheckResponse
from app.services.domain_checks import run_trust_check

router = APIRouter()


@router.post("/trust-check", response_model=TrustCheckResponse)
@limiter.limit(get_settings().trust_check_rate_limit)
async def trust_check(request: Request, payload: TrustCheckRequest) -> TrustCheckResponse:
    _ = request
    return await run_trust_check(payload.domain)
