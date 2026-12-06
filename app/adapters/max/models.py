"""Модели событий MAX Bot API, которые нам нужны (ADR-0017)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class MaxUser(BaseModel):
    model_config = ConfigDict(extra="ignore")

    user_id: int | None = None
    name: str | None = None
    username: str | None = None
    is_bot: bool = False


class MaxRecipient(BaseModel):
    model_config = ConfigDict(extra="ignore")

    chat_id: int | None = None
    chat_type: str | None = None
    user_id: int | None = None


class MaxAttachment(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: str
    payload: dict[str, Any] = Field(default_factory=dict)


class MaxBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mid: str | None = None
    seq: int | None = None
    text: str | None = None
    attachments: list[MaxAttachment] = Field(default_factory=list)


class MaxMessage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    sender: MaxUser | None = None
    recipient: MaxRecipient | None = None
    body: MaxBody | None = None
    timestamp: int | None = None


class MaxUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    update_type: str
    timestamp: int | None = None
    chat_id: int | None = None
    message: MaxMessage | None = None
    user: MaxUser | None = None
