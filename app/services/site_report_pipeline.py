import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter
from urllib.parse import urlparse

from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.models.db_models import SiteReportJob
from app.models.schemas import ScoredSection, SiteReportResult, SiteReportStatusResponse
from app.services.ai_scoring import score_site_report
from app.services.artifact_storage import artifact_key, artifact_url, persist_site_report_artifacts
from app.services.cache import get_json, set_json
from app.services.pdf_render import render_report_html
from app.services.screenshot import NavigationFailure, capture_site_assets
from app.services.technical_seo import analyze_technical_seo

logger = logging.getLogger(__name__)


def normalize_site_url(url: str) -> str:
    parsed = urlparse(url)
    if not parsed.scheme:
        url = f"https://{url}"
        parsed = urlparse(url)
    return parsed.geturl()


def site_report_cache_key(domain: str) -> str:
    return f"site-report:{domain.lower()}"


async def get_cached_job_id(domain: str) -> str | None:
    cached = await get_json(site_report_cache_key(domain))
    if cached:
        return cached.get("job_id")
    return None


async def cache_job_id(domain: str, job_id: str) -> None:
    settings = get_settings()
    await set_json(
        site_report_cache_key(domain),
        {"job_id": job_id},
        settings.site_report_cache_ttl_seconds,
    )


def domain_from_url(url: str) -> str:
    return urlparse(url).netloc.lower()


def build_artifact_url(relative_path: str | None) -> str | None:
    if not relative_path:
        return None
    normalized = relative_path.replace("\\", "/").lstrip("/")
    if normalized.startswith("reports/"):
        parts = normalized.split("/")
        if len(parts) >= 3:
            _, job_id, filename = parts[:3]
            return artifact_url(job_id, filename)
    settings = get_settings()
    return f"{settings.resolved_base_url}/storage/{normalized}"


def build_status_response(job: SiteReportJob) -> SiteReportStatusResponse:
    report = None
    if job.report_json:
        report = SiteReportResult.model_validate(job.report_json)
    return SiteReportStatusResponse(
        status=job.status,
        report=report,
        html_url=build_artifact_url(job.html_path),
        pdf_url=build_artifact_url(job.pdf_path),
        error=job.error_message,
    )


async def refresh_stale_pending_job(job: SiteReportJob) -> SiteReportJob:
    settings = get_settings()
    if job.status != "pending" or not job.created_at:
        return job

    pending_timeout_cutoff = datetime.now(UTC) - timedelta(seconds=settings.site_report_pending_timeout_seconds)
    if job.created_at >= pending_timeout_cutoff:
        return job

    session_factory = get_session_factory()
    async with session_factory() as session:
        current_job = await session.get(SiteReportJob, job.id)
        if not current_job:
            return job
        if current_job.status == "pending" and current_job.created_at and current_job.created_at < pending_timeout_cutoff:
            current_job.status = "failed"
            current_job.error_message = "The background worker did not start this job in time."
            current_job.completed_at = datetime.now(UTC)
            await session.commit()
            await session.refresh(current_job)
        return current_job


async def process_site_report_job(job_id: str) -> None:
    job_started_at = perf_counter()
    session_factory = get_session_factory()
    async with session_factory() as session:
        job = await session.get(SiteReportJob, job_id)
        if not job:
            logger.error("site_report_job_missing", extra={"job_id": job_id})
            return
        job.status = "processing"
        job.error_message = None
        await session.commit()
        await session.refresh(job)

    try:
        capture_started_at = perf_counter()
        capture_payload = await capture_site_assets(job_id, job.url)
        logger.info(
            "site_report_capture_complete",
            extra={
                "job_id": job_id,
                "domain": job.cache_domain,
                "duration_seconds": round(perf_counter() - capture_started_at, 2),
            },
        )
        ai_started_at = perf_counter()
        ai_result = await score_site_report(capture_payload)
        logger.info(
            "site_report_ai_complete",
            extra={
                "job_id": job_id,
                "domain": job.cache_domain,
                "duration_seconds": round(perf_counter() - ai_started_at, 2),
            },
        )
        technical_seo_started_at = perf_counter()
        technical_seo = await analyze_technical_seo(capture_payload)
        logger.info(
            "site_report_technical_seo_complete",
            extra={
                "job_id": job_id,
                "domain": job.cache_domain,
                "duration_seconds": round(perf_counter() - technical_seo_started_at, 2),
                "issues_detected": len(technical_seo),
            },
        )

        report = SiteReportResult(
            report_id=job.report_id,
            url=capture_payload["url"],
            domain=job.cache_domain,
            overall_score=ai_result.overall_score,
            summary=ai_result.summary,
            sections=[
                ScoredSection(
                    section_type=section.section_type,
                    section_label=section.section_label,
                    score=section.score,
                    top_issues=section.top_issues[:3],
                    top_fixes=section.top_fixes[:3],
                )
                for section in ai_result.sections
            ],
            technical_seo=technical_seo,
            markers=capture_payload["markers"],
            extracted_sections=capture_payload["extracted_sections"],
            desktop_screenshot_url=artifact_url(job.id, "desktop.png"),
            mobile_screenshot_url=None,
        )
        report_dir = Path(capture_payload["report_dir"])
        html_relative = f"reports/{job_id}/report.html"
        html_path = report_dir / "report.html"
        html_started_at = perf_counter()
        render_report_html(report, str(html_path))
        logger.info(
            "site_report_html_render_complete",
            extra={"job_id": job_id, "duration_seconds": round(perf_counter() - html_started_at, 2)},
        )
        upload_started_at = perf_counter()
        await persist_site_report_artifacts(
            job_id,
            {
                "desktop.png": capture_payload["desktop_screenshot_path"],
                "report.html": str(html_path),
            },
        )
        logger.info(
            "site_report_artifact_upload_complete",
            extra={"job_id": job_id, "duration_seconds": round(perf_counter() - upload_started_at, 2)},
        )

        async with session_factory() as session:
            job = await session.get(SiteReportJob, job_id)
            if not job:
                return
            job.status = "done"
            job.report_json = report.model_dump(mode="json")
            job.html_path = artifact_key(job_id, "report.html")
            job.pdf_path = None
            job.completed_at = datetime.now(UTC)
            await session.commit()
        await cache_job_id(job.cache_domain, job_id)
        logger.info(
            "site_report_job_complete",
            extra={"job_id": job_id, "total_duration_seconds": round(perf_counter() - job_started_at, 2)},
        )
    except NavigationFailure as exc:
        logger.warning("site_report_navigation_failed", extra={"job_id": job_id, "error": str(exc)})
        async with session_factory() as session:
            job = await session.get(SiteReportJob, job_id)
            if job:
                job.status = "failed"
                job.error_message = str(exc)
                job.completed_at = datetime.now(UTC)
                await session.commit()
    except Exception as exc:
        logger.exception("site_report_processing_failed", extra={"job_id": job_id, "error": str(exc)})
        async with session_factory() as session:
            job = await session.get(SiteReportJob, job_id)
            if job:
                job.status = "failed"
                job.error_message = str(exc)
                job.completed_at = datetime.now(UTC)
                await session.commit()


async def find_recent_site_report_job(domain: str) -> SiteReportJob | None:
    settings = get_settings()
    cutoff = datetime.now(UTC) - timedelta(seconds=settings.site_report_cache_ttl_seconds)
    pending_timeout_cutoff = datetime.now(UTC) - timedelta(seconds=settings.site_report_pending_timeout_seconds)
    session_factory = get_session_factory()
    async with session_factory() as session:
        statement = (
            select(SiteReportJob)
            .where(
                SiteReportJob.cache_domain == domain,
                SiteReportJob.created_at >= cutoff,
                SiteReportJob.status != "failed",
            )
            .order_by(SiteReportJob.created_at.desc())
            .limit(1)
        )
        result = await session.execute(statement)
        job = result.scalar_one_or_none()
        if not job:
            return None
        if job.status == "pending" and job.created_at and job.created_at < pending_timeout_cutoff:
            job.status = "failed"
            job.error_message = "The background worker did not start this job in time."
            job.completed_at = datetime.now(UTC)
            await session.commit()
            return None
        return job
