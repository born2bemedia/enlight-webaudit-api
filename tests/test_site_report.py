import os

import pytest
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient


@pytest.fixture
def site_report_test_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'site_report.db'}")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/15")
    monkeypatch.setenv("CELERY_TASK_ALWAYS_EAGER", "true")
    monkeypatch.setenv("BASE_URL", "http://testserver")
    monkeypatch.setenv("FRONTEND_ORIGIN", "http://localhost:3000")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("STORAGE_DIR", str(tmp_path / "storage"))

    from app.core.config import get_settings
    from app.core.database import get_engine, get_session_factory
    from app.services.artifact_storage import get_artifact_storage
    from app.services.cache import get_redis_client

    get_settings.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    get_artifact_storage.cache_clear()
    get_redis_client.cache_clear()

    from app.main import create_app

    return create_app()


@pytest.mark.asyncio
async def test_site_report_job_lifecycle_with_mocked_dependencies(site_report_test_env, monkeypatch):
    app = site_report_test_env

    capture_payload = {
        "job_id": "placeholder",
        "url": "https://example.com/",
        "domain": "example.com",
        "title": "Example Domain",
        "headings": ["Example Domain"],
        "ctas": ["Get Started"],
        "seo_signals": {
            "canonical_href": None,
            "meta_description_length": 0,
            "title_length": 14,
            "h1_count": 1,
            "images_total": 2,
            "images_missing_alt": 1,
            "images_missing_title": 2,
            "html_length": 10000,
            "visible_text_length": 600,
            "visible_text_sample": "This is a sample marketing page. It is readable and concise.",
            "has_lang": True,
            "script_count": 3,
            "resource_count": 20,
            "load_time_ms": 900,
        },
        "markers": [
            {
                "index": 1,
                "section_type": "hero",
                "section_label": "Hero",
                "top_percent": 8.5,
                "screenshot_top": 120,
                "screenshot_height": 420,
            }
        ],
        "extracted_sections": [
            {
                "section_type": "hero",
                "section_label": "Hero",
                "heading": "Example Domain",
                "ctas": ["Get Started"],
                "body_preview": "This is a sample hero section.",
            }
        ],
        "desktop_screenshot_path": "",
        "desktop_screenshot_url": "http://testserver/api/v1/site-report/fake/artifacts/desktop.png",
        "mobile_screenshot_url": None,
        "report_dir": os.path.dirname(__file__),
    }

    async def fake_capture(job_id: str, url: str):
        payload = dict(capture_payload)
        payload["job_id"] = job_id
        payload["report_dir"] = os.path.join(os.path.dirname(__file__), job_id)
        os.makedirs(payload["report_dir"], exist_ok=True)
        desktop_path = os.path.join(payload["report_dir"], "desktop.png")
        with open(desktop_path, "wb") as handle:
            handle.write(b"fake-desktop")
        payload["desktop_screenshot_path"] = desktop_path
        return payload

    class FakeAiResult:
        overall_score = 82
        summary = "Strong baseline clarity with room to improve trust and proof."
        sections = [
            type(
                "Section",
                (),
                {
                    "section_type": "hero",
                    "section_label": "Hero",
                    "score": 82,
                    "top_issues": ["Headline could be more specific", "Social proof is missing", "CTA is slightly generic"],
                    "top_fixes": ["Clarify the headline benefit", "Add customer logos", "Tighten CTA copy"],
                },
            )()
        ]

    async def fake_score(_: dict):
        return FakeAiResult()

    monkeypatch.setattr("app.services.site_report_pipeline.capture_site_assets", fake_capture)
    monkeypatch.setattr("app.services.site_report_pipeline.score_site_report", fake_score)

    async with LifespanManager(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            create_response = await client.post("/api/v1/site-report", json={"url": "https://example.com"})
            assert create_response.status_code == 202
            payload = create_response.json()
            assert payload["job_id"]

            status_response = await client.get(f"/api/v1/site-report/{payload['job_id']}")
            assert status_response.status_code == 200
            status_payload = status_response.json()
            assert status_payload["status"] == "done"
            assert status_payload["report"]["overall_score"] == 82
            assert status_payload["report"]["mobile_screenshot_url"] is None
            assert status_payload["report"]["technical_seo"]
            assert status_payload["html_url"].endswith("/artifacts/report.html")
            assert status_payload["pdf_url"] is None

            html_response = await client.get(status_payload["html_url"])
            assert html_response.status_code == 200
            assert "Website Audit Report" in html_response.text
            assert "Technical SEO" in html_response.text
