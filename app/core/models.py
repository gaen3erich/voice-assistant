"""Доменные модели (DTO) Voice-to-Doc.

Суммы и цены — только `Decimal`: финансовые значения не проходят через float
ни на одном шаге (ADR-0004).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class DocumentType(str, Enum):
    PROPOSAL = "proposal"
    PRODUCT_CARD = "product_card"


class Channel(str, Enum):
    PWA = "pwa"
    MAX = "max"
    TELEGRAM = "telegram"
    TELEMOST = "telemost"


class IncomingRequest(BaseModel):
    """Нормализованный запрос из любого канала."""

    request_id: str
    tenant_id: str
    channel: Channel = Channel.PWA
    user_id: str = "anonymous"
    chat_id: str = "pwa"
    doc_type: DocumentType = DocumentType.PROPOSAL
    text_input: str | None = None


class CatalogItem(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    sku: str
    name: str
    unit: str = "шт"
    price: Decimal
    price_missing: bool = False
    aliases: list[str] = Field(default_factory=list)


class ExtractedLineItem(BaseModel):
    """Позиция, как её поняла модель; цена из прайса здесь ещё не подставлена."""

    model_config = ConfigDict(str_strip_whitespace=True)

    raw_mention: str
    matched_sku: str | None = None
    name: str
    quantity: Decimal = Field(gt=0)
    unit: str = "шт"
    override_price: Decimal | None = None
    discount_percent: Decimal = Field(default=Decimal("0"), ge=0, le=100)


class ExtractedProposalDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")

    client_name: str | None = None
    client_company: str | None = None
    delivery_city: str | None = None
    delivery_terms: str | None = None
    payment_terms: str | None = None
    global_discount_percent: Decimal = Field(default=Decimal("0"), ge=0, le=100)
    notes: str | None = None
    items: list[ExtractedLineItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class PricedLineItem(BaseModel):
    sku: str | None
    name: str
    quantity: Decimal
    unit: str
    unit_price: Decimal
    discount_percent: Decimal
    line_total: Decimal
    price_source: str


class PricedProposal(BaseModel):
    proposal_number: str
    date_str: str
    draft: ExtractedProposalDraft
    items: list[PricedLineItem]
    subtotal: Decimal
    discount_total: Decimal
    vat_rate: Decimal
    vat_mode: str
    vat_amount: Decimal
    grand_total: Decimal
    pricing_complete: bool = True
    missing_price_count: int = 0
    currency: str = "RUB"
    warnings: list[str] = Field(default_factory=list)


class DocumentArtifact(BaseModel):
    summary_text: str
    filename: str | None = None
    content_bytes: bytes | None = None
    mime_type: str | None = None


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    EXPIRED = "expired"


class JobStage(str, Enum):
    QUEUED = "queued"
    NORMALIZING_AUDIO = "normalizing_audio"
    TRANSCRIBING = "transcribing"
    EXTRACTING = "extracting"
    PRICING = "pricing"
    RENDERING = "rendering"
    DONE = "done"


class JobRecord(BaseModel):
    job_id: str
    tenant_id: str
    idempotency_key: str | None = None
    channel: Channel = Channel.PWA
    chat_id: str | None = None
    doc_type: DocumentType = DocumentType.PROPOSAL
    status: JobStatus = JobStatus.QUEUED
    stage: JobStage = JobStage.QUEUED
    transcript: str | None = None
    summary_text: str | None = None
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None
    error_code: str | None = None
    artifact_filename: str | None = None
    artifact_path: str | None = None
    created_at: datetime
    updated_at: datetime
    expires_at: datetime | None = None


class PipelineResult(BaseModel):
    transcript: str
    proposal: PricedProposal
    artifact: DocumentArtifact
