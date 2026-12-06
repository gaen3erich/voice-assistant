"""HTTP-канал MAX: webhook с секретным заголовком (ADR-0017)."""

from __future__ import annotations

import hmac
import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError as PydanticValidationError

from app.adapters.max.models import MaxUpdate
from app.context import AppContext
from app.core.errors import (
    QueueFullError,
    TenantConfigError,
    TenantNotFoundError,
)

router = APIRouter()


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx


@router.post("/webhooks/max/{tenant_id}")
async def max_webhook(tenant_id: str, request: Request):
    ctx = get_ctx(request)
    tenant = ctx.registry.load(tenant_id)
    if not tenant.channels.max.enabled:
        raise TenantNotFoundError()

    secret = tenant.max_webhook_secret()
    if not secret:
        raise TenantConfigError(
            f"Не задан секрет webhook MAX: переменная {tenant.max_webhook_secret_env_name}"
        )
    provided = request.headers.get("X-Max-Bot-Api-Secret", "")
    if not hmac.compare_digest(secret, provided):
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)

    try:
        payload = await request.json()
    except (json.JSONDecodeError, ValueError):
        return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)

    try:
        update = MaxUpdate.model_validate(payload)
    except PydanticValidationError:
        return JSONResponse({"ok": False, "error": "invalid update"}, status_code=400)

    try:
        await ctx.max.handle_update(tenant, update)
    except QueueFullError:
        return JSONResponse({"ok": False, "error": "queue_full"}, status_code=503)
    return {"ok": True}
