"""Контракты ядра: всё внешнее подключается через эти `Protocol` (ADR-0001)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from app.core.models import (
    CatalogItem,
    DocumentArtifact,
    ExtractedProposalDraft,
    JobRecord,
    PricedProposal,
)

if TYPE_CHECKING:
    from app.core.tenants import TenantConfig


class STTProvider(Protocol):
    async def transcribe(
        self, audio_path: str, language: str = "ru", prompt_hint: str = ""
    ) -> str: ...


class CatalogProvider(Protocol):
    async def get_items(self, tenant_id: str) -> list[CatalogItem]: ...

    async def get_vocabulary_hint(
        self, tenant_id: str, max_chars: int = 400
    ) -> str: ...


class LLMExtractor(Protocol):
    async def extract_proposal(
        self,
        transcript: str,
        candidate_items: list[CatalogItem],
        system_override: str | None = None,
    ) -> ExtractedProposalDraft: ...


class DocumentRenderer(Protocol):
    async def render_proposal(self, tenant: TenantConfig, proposal: PricedProposal) -> DocumentArtifact: ...


class JobStore(Protocol):
    async def init(self) -> None: ...

    async def create_or_get(self, job: JobRecord) -> tuple[JobRecord, bool]: ...

    async def get(self, job_id: str) -> JobRecord | None: ...

    async def set_stage(self, job_id: str, stage: str) -> None: ...

    async def complete(
        self,
        job_id: str,
        *,
        transcript: str,
        summary_text: str,
        warnings: list[str],
        artifact_filename: str,
        artifact_path: str,
        expires_at,
    ) -> None: ...

    async def fail(self, job_id: str, *, error: str, error_code: str) -> None: ...

    async def fail_interrupted(self) -> int: ...

    async def expire_before(self, cutoff) -> list[JobRecord]: ...
