"""Сессионные cookie PWA: подпись, проверка, ограничение попыток входа (ADR-0011).

Ключ подписи выводится из `SESSION_SECRET` и токена тенанта, поэтому смена
токена тенанта мгновенно отзывает его сессии без таблицы сессий.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from collections import deque

from app.core.errors import AuthError, RateLimitError, TenantConfigError
from app.core.tenants import TenantConfig

COOKIE_PREFIX = "pwa_session_"
MAX_CLOCK_SKEW_SEC = 60


def cookie_name(tenant_id: str) -> str:
    return f"{COOKIE_PREFIX}{tenant_id}"


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


class SessionSigner:
    def __init__(self, secret: str, max_age_sec: int) -> None:
        if not secret:
            raise TenantConfigError("SESSION_SECRET пуст")
        self.secret = secret.encode("utf-8")
        self.max_age_sec = max_age_sec

    def _key(self, tenant: TenantConfig) -> bytes:
        token = tenant.pwa_token()
        if not token:
            raise TenantConfigError(
                f"Не задан токен доступа PWA: переменная {tenant.pwa_token_env_name}"
            )
        message = f"{tenant.tenant_id}:{token}".encode()
        return hmac.new(self.secret, message, hashlib.sha256).digest()

    def issue(self, tenant: TenantConfig) -> str:
        payload = {"t": tenant.tenant_id, "iat": int(time.time())}
        body = _b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        signature = _b64encode(hmac.new(self._key(tenant), body.encode("ascii"), hashlib.sha256).digest())
        return f"{body}.{signature}"

    def verify(self, tenant: TenantConfig, value: str) -> bool:
        try:
            body, signature = value.split(".", 1)
        except ValueError:
            return False

        expected = hmac.new(self._key(tenant), body.encode("ascii"), hashlib.sha256).digest()
        try:
            provided = _b64decode(signature)
        except Exception:  # noqa: BLE001 - битая cookie равнозначна отсутствию
            return False
        if not hmac.compare_digest(expected, provided):
            return False

        try:
            payload = json.loads(_b64decode(body))
        except Exception:  # noqa: BLE001
            return False
        if payload.get("t") != tenant.tenant_id:
            return False

        issued_at = payload.get("iat")
        if not isinstance(issued_at, int):
            return False
        now = int(time.time())
        if issued_at > now + MAX_CLOCK_SKEW_SEC:
            return False
        return now - issued_at <= self.max_age_sec


class LoginRateLimiter:
    """10 попыток входа в минуту на IP; хранится в памяти процесса."""

    def __init__(self, limit_per_min: int) -> None:
        self.limit = limit_per_min
        self._hits: dict[str, deque[float]] = {}

    def check(self, key: str) -> None:
        now = time.monotonic()
        window_start = now - 60
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] < window_start:
            hits.popleft()
        if len(hits) >= self.limit:
            raise RateLimitError()
        hits.append(now)
        if len(self._hits) > 10_000:
            self._hits = {
                stored_key: stored
                for stored_key, stored in self._hits.items()
                if stored and stored[-1] >= window_start
            }


def check_tenant_token(tenant: TenantConfig, provided: str) -> None:
    expected = tenant.pwa_token()
    if not expected:
        raise TenantConfigError(
            f"Не задан токен доступа PWA: переменная {tenant.pwa_token_env_name}"
        )
    if not hmac.compare_digest(expected, provided):
        raise AuthError("Неверный код доступа")
