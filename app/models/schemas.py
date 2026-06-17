from typing import Literal

from pydantic import BaseModel, Field, HttpUrl, field_validator


class HealthResponse(BaseModel):
    status: str


class SiteReportRequest(BaseModel):
    url: HttpUrl


class SiteReportCreateResponse(BaseModel):
    job_id: str
    status: Literal["pending", "processing", "done", "failed"]
    cached: bool = False


class ReportMarker(BaseModel):
    index: int
    section_type: str
    section_label: str
    top_percent: float
    screenshot_top: int
    screenshot_height: int


class SectionContentSnapshot(BaseModel):
    section_type: str
    section_label: str
    heading: str | None = None
    ctas: list[str] = Field(default_factory=list)
    body_preview: str | None = None


class ScoredSection(BaseModel):
    section_type: str
    section_label: str
    score: int = Field(ge=0, le=100)
    top_issues: list[str] = Field(default_factory=list, max_length=3)
    top_fixes: list[str] = Field(default_factory=list, max_length=3)


class SiteReportLLMSection(BaseModel):
    section_type: str
    section_label: str
    score: int = Field(ge=0, le=100)
    top_issues: list[str] = Field(default_factory=list, max_length=3)
    top_fixes: list[str] = Field(default_factory=list, max_length=3)


class SiteReportLLMResponse(BaseModel):
    overall_score: int = Field(ge=0, le=100)
    summary: str
    sections: list[SiteReportLLMSection]


class TechnicalSeoIssue(BaseModel):
    issue: str
    priority: Literal["low", "medium", "high"]
    fix: str


class SiteReportResult(BaseModel):
    report_id: str
    url: HttpUrl
    domain: str
    overall_score: int = Field(ge=0, le=100)
    summary: str
    sections: list[ScoredSection]
    technical_seo: list[TechnicalSeoIssue] = Field(default_factory=list)
    markers: list[ReportMarker]
    extracted_sections: list[SectionContentSnapshot]
    desktop_screenshot_url: str
    mobile_screenshot_url: str | None = None


class SiteReportStatusResponse(BaseModel):
    status: Literal["pending", "processing", "done", "failed"]
    report: SiteReportResult | None = None
    html_url: str | None = None
    pdf_url: str | None = None
    error: str | None = None


class TrustCheckRequest(BaseModel):
    domain: str = Field(min_length=1, max_length=255)

    @field_validator("domain")
    @classmethod
    def normalize_domain(cls, value: str) -> str:
        cleaned = value.strip().lower()
        cleaned = cleaned.replace("http://", "").replace("https://", "").strip("/")
        if not cleaned:
            raise ValueError("domain must not be empty")
        return cleaned


class TrustFactor(BaseModel):
    name: str
    score: int = Field(ge=0, le=100)
    weight: int = Field(ge=0, le=100)
    contribution: float
    explanation: str


class TrustCheckResponse(BaseModel):
    domain: str
    trust_score: int = Field(ge=0, le=100)
    risk_level: Literal["low", "medium", "high"]
    factors: list[TrustFactor]


class WhoisSignal(BaseModel):
    domain_age_days: int | None = None
    registrar: str | None = None
    privacy_protected: bool | None = None
    source: str = "whois"


class SslSignal(BaseModel):
    issuer: str | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    self_signed: bool | None = None
    days_remaining: int | None = None


class DnsSignal(BaseModel):
    has_a: bool = False
    has_mx: bool = False
    has_ns: bool = False
    mx_is_sane: bool = False


class ReputationSignal(BaseModel):
    safe_browsing_flagged: bool | None = None
    safe_browsing_detail: str | None = None
    virustotal_malicious: int | None = None
    virustotal_suspicious: int | None = None
    virustotal_harmless: int | None = None


class ContentSignal(BaseModel):
    has_contact_info: bool = False
    https_enforced: bool = False
    urgency_hits: list[str] = Field(default_factory=list)
    fetched_url: str | None = None


class TrustSignals(BaseModel):
    whois: WhoisSignal = Field(default_factory=WhoisSignal)
    ssl: SslSignal = Field(default_factory=SslSignal)
    dns: DnsSignal = Field(default_factory=DnsSignal)
    reputation: ReputationSignal = Field(default_factory=ReputationSignal)
    content: ContentSignal = Field(default_factory=ContentSignal)
