import base64
from datetime import UTC, datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.async_api import async_playwright

from app.models.schemas import SiteReportResult

template_dir = Path(__file__).resolve().parents[1] / "templates"
jinja_env = Environment(
    loader=FileSystemLoader(template_dir),
    autoescape=select_autoescape(["html", "xml"]),
)


def _image_file_to_data_uri(path: str, mime_type: str) -> str:
    encoded = base64.b64encode(Path(path).read_bytes()).decode("utf-8")
    return f"data:{mime_type};base64,{encoded}"


def build_report_html(report: SiteReportResult, *, render_mode: str = "web") -> str:
    template = jinja_env.get_template("report.html.j2")
    return template.render(
        report=report.model_dump(mode="json"),
        generated_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
        render_mode=render_mode,
    )


def render_report_html(report: SiteReportResult, html_path: str) -> str:
    html = build_report_html(report, render_mode="web")
    Path(html_path).write_text(html, encoding="utf-8")
    return html


def build_report_pdf_html(report: SiteReportResult, desktop_screenshot_path: str, mobile_screenshot_path: str) -> str:
    pdf_report = report.model_copy(deep=True)
    pdf_report.desktop_screenshot_url = _image_file_to_data_uri(desktop_screenshot_path, "image/png")
    pdf_report.mobile_screenshot_url = _image_file_to_data_uri(mobile_screenshot_path, "image/png")
    return build_report_html(pdf_report, render_mode="pdf")


async def render_report_pdf(html: str, pdf_path: str) -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        page = await browser.new_page()
        await page.set_content(html, wait_until="domcontentloaded")
        try:
            await page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass
        await page.wait_for_function(
            """
            () => Array.from(document.images).every((img) => img.complete && img.naturalWidth > 0)
            """,
            timeout=15000,
        )
        await page.emulate_media(media="print")
        await page.pdf(
            path=pdf_path,
            format="A4",
            print_background=True,
            prefer_css_page_size=True,
            margin={"top": "12mm", "right": "10mm", "bottom": "12mm", "left": "10mm"},
        )
        await browser.close()
