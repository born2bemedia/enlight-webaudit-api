import base64
import io
import json
import logging
from pathlib import Path

import httpx
from pydantic import ValidationError
from PIL import Image

from app.core.config import get_settings
from app.models.schemas import SiteReportLLMResponse
from app.services.domain_checks import build_http_client

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """
You are a conversion-rate optimization analyst.
Score each detected section from 0 to 100 against clarity, trust signals, friction, and CTA strength.
Keep top_issues and top_fixes to exactly three short strings when possible.
"""

SITE_REPORT_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "overall_score": {"type": "integer"},
        "summary": {"type": "string"},
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "section_type": {"type": "string"},
                    "section_label": {"type": "string"},
                    "score": {"type": "integer"},
                    "top_issues": {"type": "array", "items": {"type": "string"}},
                    "top_fixes": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["section_type", "section_label", "score", "top_issues", "top_fixes"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["overall_score", "summary", "sections"],
    "additionalProperties": False,
}


def _describe_exception(exc: Exception | None) -> str:
    if exc is None:
        return "Unknown AI scoring error."
    message = str(exc).strip()
    if message:
        return f"{exc.__class__.__name__}: {message}"
    return f"{exc.__class__.__name__} with no message."


def _image_to_base64(path: str) -> str:
    image_path = Path(path)
    with Image.open(image_path) as image:
        # Keep screenshots vision-friendly without sending extremely large full-page files.
        image = image.convert("RGB")
        image.thumbnail((1568, 4096))
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=72, optimize=True)
    return base64.b64encode(buffer.getvalue()).decode("utf-8")


def build_analysis_prompt(capture_payload: dict) -> str:
    structured_payload = {
        "url": capture_payload["url"],
        "page_title": capture_payload.get("title"),
        "headings": capture_payload.get("headings", []),
        "cta_texts": capture_payload.get("ctas", []),
        "detected_sections": capture_payload.get("extracted_sections", []),
    }
    return (
        "Analyze this landing page for conversion quality.\n"
        "Use the screenshots as the visual source of truth.\n"
        "Focus on practical CRO issues and fixes.\n"
        "Use section types like hero, pricing, testimonials, faq, footer, features, contact, or section.\n"
        "Keep issues and fixes concise.\n\n"
        f"Structured DOM snapshot:\n{json.dumps(structured_payload, indent=2)}"
    )


async def _request_model(prompt: str, desktop_screenshot_path: str, mobile_screenshot_path: str) -> SiteReportLLMResponse:
    settings = get_settings()
    if not settings.anthropic_api_key:
        raise RuntimeError("ANTHROPIC_API_KEY is not configured.")

    payload = {
        "model": settings.anthropic_model,
        "max_tokens": 2500,
        "temperature": 0,
        "system": SYSTEM_PROMPT.strip(),
        "output_config": {
            "format": {
                "type": "json_schema",
                "schema": SITE_REPORT_OUTPUT_SCHEMA,
            }
        },
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/jpeg",
                            "data": _image_to_base64(desktop_screenshot_path),
                        },
                    },
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/jpeg",
                            "data": _image_to_base64(mobile_screenshot_path),
                        },
                    },
                ],
            }
        ],
    }
    headers = {
        "x-api-key": settings.anthropic_api_key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }

    anthropic_timeout = httpx.Timeout(
        timeout=settings.anthropic_request_timeout_seconds,
        connect=20.0,
        read=settings.anthropic_request_timeout_seconds,
        write=30.0,
        pool=20.0,
    )

    async with build_http_client(timeout=anthropic_timeout) as client:
        response = await client.post("https://api.anthropic.com/v1/messages", headers=headers, json=payload)
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            error_detail = response.text.strip()
            logger.error(
                "anthropic_request_failed",
                extra={
                    "status_code": response.status_code,
                    "response_body": error_detail[:2000],
                    "model": settings.anthropic_model,
                },
            )
            raise RuntimeError(
                f"Anthropic API request failed with HTTP {response.status_code}: {error_detail[:500]}"
            ) from exc
    body = response.json()
    text_blocks = [item.get("text", "") for item in body.get("content", []) if item.get("type") == "text"]
    if not text_blocks:
        raise RuntimeError("Claude returned no text content.")
    raw_text = "\n".join(text_blocks).strip()
    try:
        parsed_json = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        logger.error(
            "anthropic_structured_output_parse_failed",
            extra={"response_preview": raw_text[:2000], "model": settings.anthropic_model},
        )
        raise exc
    return SiteReportLLMResponse.model_validate(parsed_json)


async def score_site_report(capture_payload: dict) -> SiteReportLLMResponse:
    prompt = build_analysis_prompt(capture_payload)
    attempts = 2
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            logger.info("site_report_ai_attempt", extra={"job_id": capture_payload["job_id"], "attempt": attempt})
            return await _request_model(
                prompt,
                capture_payload["desktop_screenshot_path"],
                capture_payload["mobile_screenshot_path"],
            )
        except (ValidationError, ValueError, json.JSONDecodeError) as exc:
            last_error = exc
            prompt += "\n\nYour previous response was invalid. Return only valid JSON matching the schema."
        except Exception as exc:
            last_error = exc
            break
    raise RuntimeError(f"AI scoring failed: {_describe_exception(last_error)}") from last_error
