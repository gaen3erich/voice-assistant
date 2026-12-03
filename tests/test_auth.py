"""Подпись сессионных cookie и ограничение попыток входа (ADR-0011)."""

from __future__ import annotations

import pytest

from app.adapters.channels.auth import (
    LoginRateLimiter,
    SessionSigner,
    check_tenant_token,
    cookie_name,
)
from app.config import PROJECT_ROOT
from app.core.errors import AuthError, RateLimitError
from app.core.tenants import TenantRegistry

TENANTS = PROJECT_ROOT / "tenants"


@pytest.fixture
def tenant():
    return TenantRegistry(TENANTS).load("demo")


def test_issued_cookie_verifies(tenant) -> None:
    signer = SessionSigner("secret", max_age_sec=3600)
    value = signer.issue(tenant)
    assert signer.verify(tenant, value)
    assert cookie_name("demo") == "pwa_session_demo"


def test_tampered_cookie_rejected(tenant) -> None:
    signer = SessionSigner("secret", max_age_sec=3600)
    value = signer.issue(tenant)
    body, signature = value.split(".")
    assert not signer.verify(tenant, f"{body}x.{signature}")
    assert not signer.verify(tenant, "garbage")
    assert not signer.verify(tenant, "")


def test_another_app_secret_rejected(tenant) -> None:
    value = SessionSigner("secret-a", max_age_sec=3600).issue(tenant)
    assert not SessionSigner("secret-b", max_age_sec=3600).verify(tenant, value)


def test_tenant_token_rotation_revokes_sessions(tenant, monkeypatch) -> None:
    signer = SessionSigner("secret", max_age_sec=3600)
    value = signer.issue(tenant)
    monkeypatch.setenv("TENANT_DEMO_PWA_TOKEN", "rotated-token")
    assert not signer.verify(tenant, value)


def test_token_check(tenant) -> None:
    check_tenant_token(tenant, tenant.pwa_token())
    with pytest.raises(AuthError):
        check_tenant_token(tenant, "wrong")


def test_rate_limiter_blocks_after_limit() -> None:
    limiter = LoginRateLimiter(limit_per_min=2)
    limiter.check("1.2.3.4")
    limiter.check("1.2.3.4")
    with pytest.raises(RateLimitError):
        limiter.check("1.2.3.4")
    limiter.check("5.6.7.8")
