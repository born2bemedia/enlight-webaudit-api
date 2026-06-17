from __future__ import annotations

from urllib.parse import urljoin, urlparse

from app.models.schemas import TechnicalSeoIssue
from app.services.domain_checks import build_http_client


def _priority(level: str) -> str:
    return level if level in {"low", "medium", "high"} else "low"


def _safe_ratio(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return numerator / denominator


def _estimate_readability(text: str) -> float:
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return 100.0
    sentences = max(1, cleaned.count(".") + cleaned.count("!") + cleaned.count("?"))
    words = [word for word in cleaned.split(" ") if word]
    word_count = max(1, len(words))
    avg_sentence_length = word_count / sentences
    complex_words = sum(1 for word in words if len(word) >= 10)
    complexity_ratio = complex_words / word_count
    # Lightweight heuristic: lower is easier to scan.
    score = 100 - (avg_sentence_length * 1.2) - (complexity_ratio * 80)
    return max(0.0, min(100.0, score))


async def analyze_technical_seo(capture_payload: dict) -> list[TechnicalSeoIssue]:
    seo = capture_payload.get("seo_signals", {})
    issues: list[TechnicalSeoIssue] = []

    canonical_href = seo.get("canonical_href")
    if not canonical_href:
        issues.append(
            TechnicalSeoIssue(
                issue="Canonical tag missing",
                priority="medium",
                fix="Add a canonical URL so search engines can consolidate duplicate or variant URLs correctly.",
            )
        )

    images_total = seo.get("images_total", 0)
    images_missing_alt = seo.get("images_missing_alt", 0)
    if images_total and images_missing_alt:
        priority = "medium" if images_missing_alt >= max(2, images_total // 4) else "low"
        issues.append(
            TechnicalSeoIssue(
                issue="Images missing alt text",
                priority=_priority(priority),
                fix="Add descriptive alt text to meaningful images to improve accessibility and image search context.",
            )
        )

    html_length = seo.get("html_length", 0)
    visible_text_length = seo.get("visible_text_length", 0)
    text_to_html_ratio = _safe_ratio(visible_text_length, html_length)
    if html_length and text_to_html_ratio < 0.12:
        issues.append(
            TechnicalSeoIssue(
                issue="Low text-to-HTML ratio",
                priority="medium",
                fix="Add more meaningful on-page copy and reduce excessive wrapper markup, duplicated UI text, or heavy inline code.",
            )
        )

    load_time_ms = seo.get("load_time_ms")
    resource_count = seo.get("resource_count", 0)
    script_count = seo.get("script_count", 0)
    if (load_time_ms and load_time_ms > 3500) or resource_count > 140 or script_count > 25:
        issues.append(
            TechnicalSeoIssue(
                issue="Page speed needs improvement",
                priority="medium",
                fix="Reduce heavy scripts, compress media, and defer non-critical assets to improve rendering speed.",
            )
        )

    images_missing_title = seo.get("images_missing_title", 0)
    if images_total and images_missing_title >= max(2, images_total // 2):
        issues.append(
            TechnicalSeoIssue(
                issue="Images missing title attribute",
                priority="low",
                fix="Add title attributes only to key images where extra hover or context text is genuinely helpful.",
            )
        )

    readability_score = _estimate_readability(seo.get("visible_text_sample", ""))
    if readability_score < 50:
        issues.append(
            TechnicalSeoIssue(
                issue="Content is hard to read",
                priority="low",
                fix="Shorten long sentences, simplify wording, and break dense paragraphs into easier-to-scan chunks.",
            )
        )

    if not seo.get("has_lang"):
        issues.append(
            TechnicalSeoIssue(
                issue="HTML lang attribute missing",
                priority="low",
                fix="Set the document language on the root html element to improve accessibility and crawler interpretation.",
            )
        )

    title_length = seo.get("title_length", 0)
    if title_length and (title_length < 20 or title_length > 65):
        issues.append(
            TechnicalSeoIssue(
                issue="Title tag length needs improvement",
                priority="low",
                fix="Keep the title tag clear, descriptive, and ideally within roughly 20 to 65 characters.",
            )
        )

    meta_description_length = seo.get("meta_description_length", 0)
    if meta_description_length == 0:
        issues.append(
            TechnicalSeoIssue(
                issue="Meta description missing",
                priority="medium",
                fix="Add a concise meta description that explains the page value and improves search snippet quality.",
            )
        )
    elif meta_description_length > 170 or meta_description_length < 70:
        issues.append(
            TechnicalSeoIssue(
                issue="Meta description length needs improvement",
                priority="low",
                fix="Aim for a meta description that is specific, compelling, and roughly 70 to 170 characters long.",
            )
        )

    url = capture_payload.get("url")
    if url:
        parsed = urlparse(url)
        robots_url = urljoin(f"{parsed.scheme}://{parsed.netloc}", "/robots.txt")
        try:
            async with build_http_client(follow_redirects=True, timeout=8.0) as client:
                response = await client.get(robots_url)
            if response.status_code >= 400 or "user-agent" not in response.text.lower():
                issues.append(
                    TechnicalSeoIssue(
                        issue="robots.txt not found",
                        priority="low",
                        fix="Publish a robots.txt file with explicit crawl guidance for search engines and staging exclusions.",
                    )
                )
        except Exception:
            issues.append(
                TechnicalSeoIssue(
                    issue="robots.txt not found",
                    priority="low",
                    fix="Publish a robots.txt file with explicit crawl guidance for search engines and staging exclusions.",
                )
            )

    return issues
