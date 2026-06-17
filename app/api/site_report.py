import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db_session
from app.core.rate_limit import limiter
from app.models.db_models import SiteReportJob
from app.models.schemas import SiteReportCreateResponse, SiteReportRequest, SiteReportStatusResponse
from app.services.artifact_storage import ArtifactNotFoundError, artifact_key, get_artifact_storage, guess_content_type
from app.services.site_report_pipeline import (
    build_status_response,
    domain_from_url,
    find_recent_site_report_job,
    get_cached_job_id,
    normalize_site_url,
    refresh_stale_pending_job,
)
from app.tasks.site_report_tasks import submit_site_report_job

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/site-report", response_model=SiteReportCreateResponse, status_code=status.HTTP_202_ACCEPTED)
@limiter.limit(get_settings().site_report_rate_limit)
async def create_site_report(
    request: Request,
    payload: SiteReportRequest,
    session: AsyncSession = Depends(get_db_session),
) -> SiteReportCreateResponse:
    _ = request
    normalized_url = normalize_site_url(str(payload.url))
    domain = domain_from_url(normalized_url)

    cached_job_id = await get_cached_job_id(domain)
    if cached_job_id:
        cached_job = await session.get(SiteReportJob, cached_job_id)
        if cached_job and cached_job.status == "done":
            return SiteReportCreateResponse(job_id=cached_job.id, status="done", cached=True)

    recent_job = await find_recent_site_report_job(domain)
    if recent_job and recent_job.status in {"pending", "processing", "done"}:
        return SiteReportCreateResponse(job_id=recent_job.id, status=recent_job.status, cached=recent_job.status == "done")

    job = SiteReportJob(url=normalized_url, cache_domain=domain, status="pending")
    session.add(job)
    await session.commit()
    await session.refresh(job)
    try:
        submit_site_report_job(job.id)
    except Exception as exc:
        logger.exception("site_report_enqueue_failed", extra={"job_id": job.id, "error": str(exc)})
        job.status = "failed"
        job.error_message = f"Failed to enqueue background job: {exc}"
        await session.commit()
        await session.refresh(job)
    return SiteReportCreateResponse(job_id=job.id, status=job.status, cached=False)


@router.get("/site-report/{job_id}", response_model=SiteReportStatusResponse)
async def get_site_report(job_id: str, session: AsyncSession = Depends(get_db_session)) -> SiteReportStatusResponse:
    job = await session.get(SiteReportJob, job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Site report job not found.")
    job = await refresh_stale_pending_job(job)
    return build_status_response(job)


@router.get("/site-report/report/{report_id}", response_model=SiteReportStatusResponse)
async def get_site_report_by_report_id(
    report_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> SiteReportStatusResponse:
    statement = select(SiteReportJob).where(SiteReportJob.report_id == report_id).limit(1)
    result = await session.execute(statement)
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Shareable report not found.")
    job = await refresh_stale_pending_job(job)
    return build_status_response(job)


@router.get("/site-report/{job_id}/artifacts/{filename}")
async def get_site_report_artifact(
    job_id: str,
    filename: str,
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    job = await session.get(SiteReportJob, job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Site report job not found.")

    try:
        key = artifact_key(job_id, filename)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unsupported artifact.") from exc

    try:
        content = await get_artifact_storage().read_bytes(key)
    except ArtifactNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not found.") from exc

    return Response(content=content, media_type=guess_content_type(filename))
