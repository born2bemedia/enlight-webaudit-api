import asyncio
import logging

from app.core.celery_app import celery_app
from app.services.site_report_pipeline import process_site_report_job

logger = logging.getLogger(__name__)


@celery_app.task(name="app.tasks.process_site_report")
def process_site_report_task(job_id: str) -> None:
    asyncio.run(process_site_report_job(job_id))


def submit_site_report_job(job_id: str) -> str:
    result = process_site_report_task.delay(job_id)
    logger.info("site_report_task_enqueued", extra={"job_id": job_id, "task_id": result.id})
    return result.id
