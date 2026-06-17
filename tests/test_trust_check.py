from app.models.schemas import ContentSignal, DnsSignal, ReputationSignal, SslSignal, TrustSignals, WhoisSignal
from app.services.domain_checks import determine_risk_level, normalize_domain, score_domain_signals


def test_normalize_domain_strips_scheme_and_path():
    assert normalize_domain("https://Example.com/path") == "example.com"


def test_determine_risk_level_thresholds():
    assert determine_risk_level(80) == "low"
    assert determine_risk_level(55) == "medium"
    assert determine_risk_level(30) == "high"


def test_score_domain_signals_for_trusted_domain():
    signals = TrustSignals(
        whois=WhoisSignal(domain_age_days=3650, registrar="Example Registrar", privacy_protected=False),
        ssl=SslSignal(issuer="Let's Encrypt", self_signed=False, days_remaining=80),
        dns=DnsSignal(has_a=True, has_mx=True, has_ns=True, mx_is_sane=True),
        reputation=ReputationSignal(safe_browsing_flagged=False, virustotal_malicious=0, virustotal_suspicious=0),
        content=ContentSignal(has_contact_info=True, https_enforced=True, urgency_hits=[]),
    )

    result = score_domain_signals(signals, "example.com")

    assert result.trust_score >= 85
    assert result.risk_level == "low"
    assert any(factor.name == "registration" and factor.score >= 90 for factor in result.factors)


def test_score_domain_signals_for_risky_domain():
    signals = TrustSignals(
        whois=WhoisSignal(domain_age_days=14, registrar="Unknown", privacy_protected=True),
        ssl=SslSignal(issuer="Self", self_signed=True, days_remaining=3),
        dns=DnsSignal(has_a=True, has_mx=False, has_ns=False, mx_is_sane=False),
        reputation=ReputationSignal(safe_browsing_flagged=True, virustotal_malicious=4, virustotal_suspicious=2),
        content=ContentSignal(has_contact_info=False, https_enforced=False, urgency_hits=["act now", "limited time"]),
    )

    result = score_domain_signals(signals, "shady.example")

    assert result.trust_score <= 30
    assert result.risk_level == "high"
    assert any(factor.name == "safe_browsing" and factor.score == 0 for factor in result.factors)
