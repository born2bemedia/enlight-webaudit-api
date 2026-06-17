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
Return strict JSON only.
Score each detected section from 0 to 100 against clarity, trust signals, friction, and CTA strength.
Keep top_issues and top_fixes to exactly three short strings when possible.
"""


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


def _extract_json(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        return stripped
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("No JSON object found in model response.")
    return stripped[start : end + 1]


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
        "Return JSON with this shape:\n"
        "{\n"
        '  "overall_score": 0-100,\n'
        '  "summary": "short paragraph",\n'
        '  "sections": [\n'
        "    {\n"
        '      "section_type": "hero|pricing|testimonials|faq|footer|features|contact|section",\n'
        '      "section_label": "string",\n'
        '      "score": 0-100,\n'
        '      "top_issues": ["issue 1", "issue 2", "issue 3"],\n'
        '      "top_fixes": ["fix 1", "fix 2", "fix 3"]\n'
        "    }\n"
        "  ]\n"
        "}\n\n"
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
    parsed_json = json.loads(_extract_json("\n".join(text_blocks)))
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
