import asyncio
import base64
import logging
import re
import socket
import ssl
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import dns.asyncresolver
import httpx
import whois
from bs4 import BeautifulSoup
from fastapi.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.models.schemas import (
    ContentSignal,
    DnsSignal,
    ReputationSignal,
    SslSignal,
    TrustCheckResponse,
    TrustFactor,
    TrustSignals,
    WhoisSignal,
)
from app.services.cache import get_json, set_json

logger = logging.getLogger(__name__)

URGENCY_PATTERNS = [
    "limited time",
    "act now",
    "only today",
    "urgent",
    "last chance",
    "offer expires",
    "buy now",
    "risk free",
]

CONTACT_PATTERNS = [
    re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.IGNORECASE),
    re.compile(r"\+?\d[\d\-\s()]{7,}\d"),
]

TRUST_WEIGHTS = {
    "registration": 25,
    "ssl": 20,
    "dns": 15,
    "safe_browsing": 20,
    "virustotal": 10,
    "content": 10,
}


def normalize_domain(domain: str) -> str:
    cleaned = domain.strip().lower()
    cleaned = cleaned.replace("http://", "").replace("https://", "").strip("/")
    if "/" in cleaned:
        cleaned = cleaned.split("/", 1)[0]
    return cleaned


def determine_risk_level(score: int) -> str:
    if score >= 75:
        return "low"
    if score >= 45:
        return "medium"
    return "high"


def _safe_average_contribution(score: int, weight: int) -> float:
    return round((score * weight) / 100, 2)


def score_domain_signals(signals: TrustSignals, domain: str) -> TrustCheckResponse:
    factors: list[TrustFactor] = []

    registration_score = 50
    registration_explanation = "WHOIS and RDAP data was limited, so this factor stayed neutral."
    if signals.whois.domain_age_days is not None:
        if signals.whois.domain_age_days >= 365 * 5:
            registration_score = 95
            registration_explanation = "The domain has been registered for several years, which is a strong trust signal."
        elif signals.whois.domain_age_days >= 365:
            registration_score = 78
            registration_explanation = "The domain is over a year old, which is generally reassuring."
        elif signals.whois.domain_age_days >= 180:
            registration_score = 60
            registration_explanation = "The domain is moderately aged but not especially established."
        else:
            registration_score = 25
            registration_explanation = "The domain appears recently registered, which raises risk."
    if signals.whois.privacy_protected is True:
        registration_score = max(15, registration_score - 10)
        registration_explanation += " Privacy protection is enabled, which slightly reduces transparency."
    if signals.whois.registrar:
        registration_explanation += f" Registrar: {signals.whois.registrar}."
    factors.append(
        TrustFactor(
            name="registration",
            score=registration_score,
            weight=TRUST_WEIGHTS["registration"],
            contribution=_safe_average_contribution(registration_score, TRUST_WEIGHTS["registration"]),
            explanation=registration_explanation,
        )
    )

    ssl_score = 40
    ssl_explanation = "The SSL certificate could not be fully verified."
    if signals.ssl.self_signed is False:
        ssl_score = 85
        ssl_explanation = "The site presents a third-party issued TLS certificate."
    if signals.ssl.days_remaining is not None:
        if signals.ssl.days_remaining < 0:
            ssl_score = 5
            ssl_explanation = "The TLS certificate appears expired."
        elif signals.ssl.days_remaining < 14:
            ssl_score = min(ssl_score, 40)
            ssl_explanation = "The TLS certificate is close to expiry."
    if signals.ssl.self_signed is True:
        ssl_score = 10
        ssl_explanation = "The TLS certificate appears self-signed, which is a strong risk signal."
    if signals.ssl.issuer:
        ssl_explanation += f" Issuer: {signals.ssl.issuer}."
    factors.append(
        TrustFactor(
            name="ssl",
            score=ssl_score,
            weight=TRUST_WEIGHTS["ssl"],
            contribution=_safe_average_contribution(ssl_score, TRUST_WEIGHTS["ssl"]),
            explanation=ssl_explanation,
        )
    )

    dns_score = 20
    dns_explanation = "The domain is missing important DNS records."
    if signals.dns.has_a and signals.dns.has_ns:
        dns_score = 75
        dns_explanation = "The domain has core DNS records in place."
        if signals.dns.has_mx and signals.dns.mx_is_sane:
            dns_score = 90
            dns_explanation = "The domain has A, NS, and sane MX records."
    factors.append(
        TrustFactor(
            name="dns",
            score=dns_score,
            weight=TRUST_WEIGHTS["dns"],
            contribution=_safe_average_contribution(dns_score, TRUST_WEIGHTS["dns"]),
            explanation=dns_explanation,
        )
    )

    safe_browsing_score = 65
    safe_browsing_explanation = "Google Safe Browsing was unavailable, so this factor stayed mildly positive."
    if signals.reputation.safe_browsing_flagged is False:
        safe_browsing_score = 95
        safe_browsing_explanation = "Google Safe Browsing did not flag the domain."
    elif signals.reputation.safe_browsing_flagged is True:
        safe_browsing_score = 0
        safe_browsing_explanation = "Google Safe Browsing flagged the domain for risky behavior."
    factors.append(
        TrustFactor(
            name="safe_browsing",
            score=safe_browsing_score,
            weight=TRUST_WEIGHTS["safe_browsing"],
            contribution=_safe_average_contribution(safe_browsing_score, TRUST_WEIGHTS["safe_browsing"]),
            explanation=safe_browsing_explanation,
        )
    )

    vt_score = 60
    vt_explanation = "VirusTotal data was unavailable, so this factor stayed neutral."
    malicious = signals.reputation.virustotal_malicious
    suspicious = signals.reputation.virustotal_suspicious
    if malicious is not None:
        total_hits = malicious + (suspicious or 0)
        if total_hits == 0:
            vt_score = 90
            vt_explanation = "VirusTotal did not report malicious or suspicious detections."
        elif total_hits <= 2:
            vt_score = 45
            vt_explanation = "VirusTotal reported a small number of suspicious detections."
        else:
            vt_score = 5
            vt_explanation = "VirusTotal reported multiple malicious or suspicious detections."
    factors.append(
        TrustFactor(
            name="virustotal",
            score=vt_score,
            weight=TRUST_WEIGHTS["virustotal"],
            contribution=_safe_average_contribution(vt_score, TRUST_WEIGHTS["virustotal"]),
            explanation=vt_explanation,
        )
    )

    content_score = 50
    content_explanation = "The page content scan was inconclusive."
    if signals.content.https_enforced and signals.content.has_contact_info and not signals.content.urgency_hits:
        content_score = 88
        content_explanation = "The site enforces HTTPS, exposes contact details, and avoids suspicious urgency language."
    else:
        pieces = []
        if signals.content.https_enforced:
            content_score += 15
            pieces.append("HTTPS is enforced")
        else:
            content_score -= 10
            pieces.append("HTTPS enforcement was not confirmed")
        if signals.content.has_contact_info:
            content_score += 15
            pieces.append("contact details were found")
        else:
            content_score -= 5
            pieces.append("contact details were not obvious")
        if signals.content.urgency_hits:
            content_score -= min(25, 8 * len(signals.content.urgency_hits))
            pieces.append(f"suspicious urgency language was found: {', '.join(signals.content.urgency_hits[:3])}")
        else:
            pieces.append("no suspicious urgency language stood out")
        content_explanation = "; ".join(pieces) + "."
    content_score = max(0, min(100, content_score))
    factors.append(
        TrustFactor(
            name="content",
            score=content_score,
            weight=TRUST_WEIGHTS["content"],
            contribution=_safe_average_contribution(content_score, TRUST_WEIGHTS["content"]),
            explanation=content_explanation,
        )
    )

    trust_score = round(sum(factor.contribution for factor in factors))
    return TrustCheckResponse(
        domain=domain,
        trust_score=trust_score,
        risk_level=determine_risk_level(trust_score),
        factors=factors,
    )


async def fetch_whois_signal(domain: str) -> WhoisSignal:
    try:
        data = await run_in_threadpool(whois.whois, domain)
        creation_date = data.creation_date
        if isinstance(creation_date, list):
            creation_date = creation_date[0]
        domain_age_days = None
        if isinstance(creation_date, datetime):
            creation_date = creation_date.replace(tzinfo=creation_date.tzinfo or UTC)
            domain_age_days = (datetime.now(UTC) - creation_date.astimezone(UTC)).days
        registrar = data.registrar if hasattr(data, "registrar") else None
        raw_blob = " ".join(str(value) for value in data.values() if value is not None).lower()
        privacy_protected = any(term in raw_blob for term in ("privacy", "proxy", "redacted"))
        return WhoisSignal(
            domain_age_days=domain_age_days,
            registrar=registrar,
            privacy_protected=privacy_protected,
            source="whois",
        )
    except Exception as exc:
        logger.warning("whois_lookup_failed", extra={"domain": domain, "error": str(exc)})

    try:
        async with build_http_client() as client:
            response = await client.get(f"https://rdap.org/domain/{domain}")
            response.raise_for_status()
        payload = response.json()
        events = payload.get("events", [])
        registration_date = None
        for event in events:
            if event.get("eventAction") in {"registration", "registered"}:
                registration_date = event.get("eventDate")
                break
        domain_age_days = None
        if registration_date:
            parsed = datetime.fromisoformat(registration_date.replace("Z", "+00:00"))
            domain_age_days = (datetime.now(UTC) - parsed.astimezone(UTC)).days
        registrar = None
        entities = payload.get("entities", [])
        for entity in entities:
            roles = entity.get("roles", [])
            if "registrar" in roles:
                vcard = entity.get("vcardArray", [None, []])[1]
                for item in vcard:
                    if item[0] == "fn":
                        registrar = item[3]
                        break
        text_blob = str(payload).lower()
        privacy_protected = any(term in text_blob for term in ("privacy", "proxy", "redacted"))
        return WhoisSignal(
            domain_age_days=domain_age_days,
            registrar=registrar,
            privacy_protected=privacy_protected,
            source="rdap",
        )
    except Exception as exc:
        logger.warning("rdap_lookup_failed", extra={"domain": domain, "error": str(exc)})
        return WhoisSignal()


def _ssl_lookup(domain: str) -> SslSignal:
    context = ssl.create_default_context()
    with socket.create_connection((domain, 443), timeout=5) as sock:
        with context.wrap_socket(sock, server_hostname=domain) as secure_sock:
            cert = secure_sock.getpeercert()

    issuer_parts = ["=".join(part) for section in cert.get("issuer", []) for part in section]
    subject_parts = ["=".join(part) for section in cert.get("subject", []) for part in section]
    issuer = ", ".join(issuer_parts) if issuer_parts else None
    valid_from = cert.get("notBefore")
    valid_to = cert.get("notAfter")
    days_remaining = None
    if valid_to:
        expiry = datetime.strptime(valid_to, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
        days_remaining = (expiry - datetime.now(UTC)).days
    return SslSignal(
        issuer=issuer,
        valid_from=valid_from,
        valid_to=valid_to,
        self_signed=bool(issuer and issuer == ", ".join(subject_parts)),
        days_remaining=days_remaining,
    )


async def fetch_ssl_signal(domain: str) -> SslSignal:
    try:
        return await asyncio.to_thread(_ssl_lookup, domain)
    except Exception as exc:
        logger.warning("ssl_lookup_failed", extra={"domain": domain, "error": str(exc)})
        return SslSignal()


async def fetch_dns_signal(domain: str) -> DnsSignal:
    resolver = dns.asyncresolver.Resolver()

    async def has_record(record_type: str) -> list[str]:
        try:
            answers = await resolver.resolve(domain, record_type)
            return [answer.to_text() for answer in answers]
        except Exception:
            return []

    a_records, mx_records, ns_records = await asyncio.gather(
        has_record("A"), has_record("MX"), has_record("NS")
    )
    sane_mx = any("localhost" not in record.lower() for record in mx_records)
    return DnsSignal(
        has_a=bool(a_records),
        has_mx=bool(mx_records),
        has_ns=bool(ns_records),
        mx_is_sane=sane_mx,
    )


async def fetch_safe_browsing_signal(domain: str) -> ReputationSignal:
    settings = get_settings()
    if not settings.google_safe_browsing_api_key:
        return ReputationSignal()

    payload = {
        "client": {"clientId": "webaudit", "clientVersion": "0.1.0"},
        "threatInfo": {
            "threatTypes": ["MALWARE", "SOCIAL_ENGINEERING", "UNWANTED_SOFTWARE"],
            "platformTypes": ["ANY_PLATFORM"],
            "threatEntryTypes": ["URL"],
            "threatEntries": [{"url": f"https://{domain}/"}],
        },
    }

    try:
        async with build_http_client() as client:
            response = await client.post(
                "https://safebrowsing.googleapis.com/v4/threatMatches:find",
                params={"key": settings.google_safe_browsing_api_key},
                json=payload,
            )
            response.raise_for_status()
        body = response.json()
        matches = body.get("matches", [])
        return ReputationSignal(
            safe_browsing_flagged=bool(matches),
            safe_browsing_detail=str(matches[0]) if matches else None,
        )
    except Exception as exc:
        logger.warning("safe_browsing_failed", extra={"domain": domain, "error": str(exc)})
        return ReputationSignal()


async def fetch_virustotal_signal(domain: str) -> ReputationSignal:
    settings = get_settings()
    if not settings.virustotal_api_key:
        return ReputationSignal()

    url = f"https://{domain}/"
    url_id = base64.urlsafe_b64encode(url.encode()).decode().strip("=")
    headers = {"x-apikey": settings.virustotal_api_key}

    try:
        async with build_http_client() as client:
            response = await client.get(f"https://www.virustotal.com/api/v3/urls/{url_id}", headers=headers)
        if response.status_code == 404:
            return ReputationSignal()
        response.raise_for_status()
        stats = response.json()["data"]["attributes"]["last_analysis_stats"]
        return ReputationSignal(
            virustotal_malicious=stats.get("malicious"),
            virustotal_suspicious=stats.get("suspicious"),
            virustotal_harmless=stats.get("harmless"),
        )
    except Exception as exc:
        logger.warning("virustotal_failed", extra={"domain": domain, "error": str(exc)})
        return ReputationSignal()


def _extract_visible_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return " ".join(soup.stripped_strings)


async def fetch_content_signal(domain: str) -> ContentSignal:
    async with build_http_client(follow_redirects=True) as client:
        try:
            http_response = await client.get(f"http://{domain}")
        except Exception:
            http_response = None

        try:
            https_response = await client.get(f"https://{domain}")
        except Exception as exc:
            logger.warning("content_scan_failed", extra={"domain": domain, "error": str(exc)})
            return ContentSignal()

    chosen_response = https_response if https_response.status_code < 500 else http_response or https_response
    fetched_url = str(chosen_response.url)
    https_enforced = fetched_url.startswith("https://")
    text = _extract_visible_text(chosen_response.text)
    lower_text = text.lower()

    has_contact_info = any(pattern.search(text) for pattern in CONTACT_PATTERNS) or "contact us" in lower_text
    urgency_hits = [pattern for pattern in URGENCY_PATTERNS if pattern in lower_text]
    return ContentSignal(
        has_contact_info=bool(has_contact_info),
        https_enforced=https_enforced,
        urgency_hits=urgency_hits,
        fetched_url=fetched_url,
    )


def build_http_client(*, follow_redirects: bool = False, timeout: float | httpx.Timeout | None = None) -> httpx.AsyncClient:
    settings = get_settings()
    return httpx.AsyncClient(
        timeout=timeout if timeout is not None else settings.request_timeout_seconds,
        headers={"User-Agent": settings.user_agent},
        follow_redirects=follow_redirects,
    )


def merge_reputation_signals(*signals: ReputationSignal) -> ReputationSignal:
    merged: dict[str, Any] = {}
    for signal in signals:
        merged.update(signal.model_dump(exclude_none=True))
    return ReputationSignal(**merged)


async def run_trust_check(domain: str) -> TrustCheckResponse:
    normalized_domain = normalize_domain(domain)
    settings = get_settings()
    cache_key = f"trust-check:{normalized_domain}"
    logger.info("trust_check_started", extra={"domain": normalized_domain})
    cached = await get_json(cache_key)
    if cached:
        logger.info("trust_check_cache_hit", extra={"domain": normalized_domain})
        return TrustCheckResponse.model_validate(cached)

    whois_signal, ssl_signal, dns_signal, safe_browsing_signal, virustotal_signal, content_signal = await asyncio.gather(
        fetch_whois_signal(normalized_domain),
        fetch_ssl_signal(normalized_domain),
        fetch_dns_signal(normalized_domain),
        fetch_safe_browsing_signal(normalized_domain),
        fetch_virustotal_signal(normalized_domain),
        fetch_content_signal(normalized_domain),
    )
    signals = TrustSignals(
        whois=whois_signal,
        ssl=ssl_signal,
        dns=dns_signal,
        reputation=merge_reputation_signals(safe_browsing_signal, virustotal_signal),
        content=content_signal,
    )
    result = score_domain_signals(signals, normalized_domain)
    await set_json(cache_key, result.model_dump(mode="json"), settings.trust_check_cache_ttl_seconds)
    logger.info(
        "trust_check_completed",
        extra={"domain": normalized_domain, "trust_score": result.trust_score, "risk_level": result.risk_level},
    )
    return result
