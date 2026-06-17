from celery import Celery

from app.core.config import get_settings

settings = get_settings()

celery_app = Celery(
    "webaudit",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["app.tasks.site_report_tasks"],
)

celery_app.conf.update(
    task_always_eager=settings.celery_task_always_eager,
    task_eager_propagates=False,
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
)
