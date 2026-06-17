import logging
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright

from app.core.config import get_settings

logger = logging.getLogger(__name__)

PREPARE_PAGE_SCRIPT = """
async () => {
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const root = document.documentElement;
  const body = document.body;
  const pageHeight = Math.max(
    body ? body.scrollHeight : 0,
    root ? root.scrollHeight : 0,
    body ? body.offsetHeight : 0,
    root ? root.offsetHeight : 0
  );
  const step = Math.max(Math.floor(window.innerHeight * 0.8), 420);

  window.scrollTo(0, 0);
  await wait(120);

  for (let y = 0; y < pageHeight; y += step) {
    window.scrollTo(0, y);
    window.dispatchEvent(new Event("scroll"));
    document.dispatchEvent(new Event("scroll"));
    await wait(120);
  }

  window.scrollTo(0, pageHeight);
  await wait(180);
  window.scrollTo(0, 0);
  await wait(220);
}
"""

DISABLE_ANIMATIONS_STYLE = """
*, *::before, *::after {
  animation-delay: 0s !important;
  animation-duration: 0.01ms !important;
  animation-iteration-count: 1 !important;
  transition-delay: 0s !important;
  transition-duration: 0.01ms !important;
  scroll-behavior: auto !important;
}
"""

DOM_EXTRACTION_SCRIPT = """
() => {
  const normalize = (value) => (value || "").replace(/\\s+/g, " ").trim();
  const pickLabel = (el, fallback) => normalize(el.getAttribute("aria-label") || el.getAttribute("title") || fallback);
  const matchesSectionHint = (value) => /(section|block|panel|hero|feature|benefit|pricing|faq|testimonial|review|content|campaign|consulting|service)/.test(value || "");
  const sectionType = (el, index) => {
    const blob = normalize([
      el.tagName,
      el.id,
      el.className,
      el.getAttribute("data-testid"),
      el.innerText.slice(0, 400)
    ].join(" ").toLowerCase());

    if (el.tagName.toLowerCase() === "footer" || blob.includes("footer")) return "footer";
    if (blob.includes("pricing") || blob.includes("plan") || blob.includes("subscription")) return "pricing";
    if (blob.includes("testimonial") || blob.includes("review") || blob.includes("customer stories")) return "testimonials";
    if (blob.includes("faq") || blob.includes("frequently asked")) return "faq";
    if (blob.includes("feature") || blob.includes("benefit") || blob.includes("why choose")) return "features";
    if (blob.includes("contact") || blob.includes("support")) return "contact";
    if (blob.includes("about")) return "about";
    if (index === 0 || (blob.includes("hero") || blob.includes("headline"))) return "hero";
    return "section";
  };
  const isMeaningfulContainer = (el) => {
    const tag = el.tagName.toLowerCase();
    const meta = `${el.id || ""} ${el.className || ""} ${el.getAttribute("data-testid") || ""}`.toLowerCase();
    if (["header", "footer", "section", "article", "main"].includes(tag)) return true;
    if (el.hasAttribute("data-section") || el.getAttribute("role") === "region") return true;
    if (matchesSectionHint(meta)) return true;
    if (el.querySelector("h1, h2, h3")) return true;
    return false;
  };

  const allHeadings = Array.from(document.querySelectorAll("h1, h2, h3"))
    .map((el) => normalize(el.innerText))
    .filter(Boolean)
    .slice(0, 40);

  const ctas = Array.from(document.querySelectorAll("a, button, input[type='button'], input[type='submit']"))
    .map((el) => normalize(el.innerText || el.value || el.getAttribute("aria-label")))
    .filter((text) => text && text.length <= 80)
    .slice(0, 40);

  const candidates = Array.from(document.querySelectorAll(
    "header, footer, main, main section, main article, main > div, body > section, body > article, [data-section], [role='region'], [class*='section'], [class*='block'], [class*='panel']"
  )).filter(isMeaningfulContainer);
  const sections = [];
  const seen = new Set();

  for (const [index, el] of candidates.entries()) {
    const rect = el.getBoundingClientRect();
    const text = normalize(el.innerText).slice(0, 400);
    const area = rect.width * rect.height;
    if (rect.height < 90 || rect.width < 220 || area < 50000 || !text) continue;

    const type = sectionType(el, index);
    const headingNode = el.querySelector("h1, h2, h3");
    const label = pickLabel(el, normalize(headingNode?.innerText || `${type} ${index + 1}`));
    const key = `${type}-${Math.round(rect.top + window.scrollY)}-${label}`;
    if (seen.has(key)) continue;
    seen.add(key);

    const localCtas = Array.from(el.querySelectorAll("a, button, input[type='button'], input[type='submit']"))
      .map((node) => normalize(node.innerText || node.value || node.getAttribute("aria-label")))
      .filter(Boolean)
      .slice(0, 6);

    sections.push({
      section_type: type,
      section_label: label,
      heading: headingNode ? normalize(headingNode.innerText) : null,
      body_preview: text.slice(0, 240),
      ctas: localCtas,
      screenshot_top: Math.max(0, Math.round(rect.top + window.scrollY)),
      screenshot_height: Math.round(rect.height),
    });
  }

  return {
    title: document.title || null,
    headings: allHeadings,
    ctas,
    page_height: Math.max(document.body.scrollHeight, document.documentElement.scrollHeight),
    sections: sections.slice(0, 24),
    seo_signals: {
      canonical_href: document.querySelector("link[rel='canonical']")?.href || null,
      meta_description_length: normalize(document.querySelector("meta[name='description']")?.content || "").length,
      title_length: normalize(document.title || "").length,
      h1_count: document.querySelectorAll("h1").length,
      images_total: document.images.length,
      images_missing_alt: Array.from(document.images).filter((img) => !normalize(img.getAttribute("alt"))).length,
      images_missing_title: Array.from(document.images).filter((img) => !normalize(img.getAttribute("title"))).length,
      html_length: (document.documentElement?.outerHTML || "").length,
      visible_text_length: normalize(document.body?.innerText || "").length,
      visible_text_sample: normalize(document.body?.innerText || "").slice(0, 1600),
      has_lang: Boolean(document.documentElement?.getAttribute("lang")),
      script_count: document.scripts.length,
      resource_count: performance.getEntriesByType("resource").length,
      load_time_ms: (() => {
        const nav = performance.getEntriesByType("navigation")[0];
        if (nav && typeof nav.loadEventEnd === "number" && typeof nav.startTime === "number") {
          const duration = nav.loadEventEnd - nav.startTime;
          return duration > 0 ? Math.round(duration) : null;
        }
        return null;
      })()
    }
  };
}
"""


class NavigationFailure(RuntimeError):
    """Raised when browser navigation fails in a user-facing way."""


def _artifact_paths(job_id: str) -> tuple[Path, Path]:
    settings = get_settings()
    report_dir = Path(settings.reports_dir) / job_id
    report_dir.mkdir(parents=True, exist_ok=True)
    return report_dir, report_dir / "desktop.png"


def _storage_url(path: Path) -> str:
    settings = get_settings()
    storage_root = Path(settings.storage_dir).resolve()
    relative = path.resolve().relative_to(storage_root)
    return f"{settings.resolved_base_url}/storage/{relative.as_posix()}"


def _normalize_section_markers(raw_sections: list[dict], page_height: int) -> tuple[list[dict], list[dict]]:
    markers: list[dict] = []
    extracted_sections: list[dict] = []
    bounded_height = max(1, page_height)
    for index, section in enumerate(raw_sections, start=1):
        top_percent = round((section["screenshot_top"] / bounded_height) * 100, 2)
        markers.append(
            {
                "index": index,
                "section_type": section["section_type"],
                "section_label": section["section_label"],
                "top_percent": top_percent,
                "screenshot_top": section["screenshot_top"],
                "screenshot_height": section["screenshot_height"],
            }
        )
        extracted_sections.append(
            {
                "section_type": section["section_type"],
                "section_label": section["section_label"],
                "heading": section.get("heading"),
                "ctas": section.get("ctas", []),
                "body_preview": section.get("body_preview"),
            }
        )
    return markers, extracted_sections


async def _prepare_page_for_capture(page) -> None:
    await page.add_style_tag(content=DISABLE_ANIMATIONS_STYLE)
    await page.wait_for_timeout(250)
    await page.evaluate(PREPARE_PAGE_SCRIPT)
    try:
        await page.wait_for_load_state("networkidle", timeout=2500)
    except PlaywrightTimeoutError:
        logger.info("page_prepare_networkidle_timeout")
    await page.wait_for_timeout(200)


async def capture_site_assets(job_id: str, url: str) -> dict:
    settings = get_settings()
    report_dir, desktop_path = _artifact_paths(job_id)
    logger.info("site_capture_started", extra={"job_id": job_id, "url": url})

    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            desktop_context = await browser.new_context(viewport={"width": 1440, "height": 2200})
            desktop_page = await desktop_context.new_page()
            response = await desktop_page.goto(
                url,
                wait_until="domcontentloaded",
                timeout=settings.site_report_navigation_timeout_ms,
            )
            if response and response.status >= 400:
                raise NavigationFailure(f"Navigation failed with HTTP {response.status}.")
            if desktop_page.url.startswith("chrome-error://"):
                raise NavigationFailure("The browser could not load the requested page.")

            final_url = desktop_page.url
            await _prepare_page_for_capture(desktop_page)
            extracted = await desktop_page.evaluate(DOM_EXTRACTION_SCRIPT)
            logger.info(
                "site_capture_extracted_sections",
                extra={"job_id": job_id, "sections_detected": len(extracted.get("sections", []))},
            )
            await desktop_page.screenshot(path=str(desktop_path), full_page=True)
            await desktop_context.close()
            await browser.close()
    except PlaywrightTimeoutError as exc:
        raise NavigationFailure("The page timed out while loading.") from exc
    except PlaywrightError as exc:
        message = str(exc)
        if "ERR_NAME_NOT_RESOLVED" in message:
            raise NavigationFailure("The domain could not be resolved.") from exc
        if "ERR_CONNECTION" in message or "ERR_CERT" in message:
            raise NavigationFailure("The browser could not establish a secure connection.") from exc
        raise NavigationFailure(message) from exc

    markers, extracted_sections = _normalize_section_markers(extracted["sections"], extracted["page_height"])
    return {
        "job_id": job_id,
        "url": final_url if "final_url" in locals() else url,
        "domain": urlparse(final_url if "final_url" in locals() else url).netloc,
        "title": extracted.get("title"),
        "headings": extracted.get("headings", []),
        "ctas": extracted.get("ctas", []),
        "seo_signals": extracted.get("seo_signals", {}),
        "markers": markers,
        "extracted_sections": extracted_sections,
        "desktop_screenshot_path": str(desktop_path),
        "desktop_screenshot_url": _storage_url(desktop_path),
        "mobile_screenshot_url": None,
        "report_dir": str(report_dir),
    }
