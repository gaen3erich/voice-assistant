"""Общие фикстуры и поддельные провайдеры для тестов."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from app.config import PROJECT_ROOT, Settings
from app.core.models import (
    CatalogItem,
    DocumentArtifact,
    ExtractedLineItem,
    ExtractedProposalDraft,
)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        app_env="test",
        log_level="WARNING",
        tenants_dir=PROJECT_ROOT / "tenants",
        state_db_path=tmp_path / "state.db",
        artifacts_dir=tmp_path / "artifacts",
        tmp_dir=tmp_path / "tmp",
        catalog_cache_dir=tmp_path / "catalog_cache",
        session_secret="test-session-secret",
        cookie_secure=False,
        nexara_api_key="test-nexara-key",
        llm_api_key="test-llm-key",
        stt_retries=0,
        llm_retries=0,
        max_audio_duration_sec=10,
        max_audio_mb=5,
    )


@pytest.fixture
def catalog() -> list[CatalogItem]:
    return [
        CatalogItem(sku="ST-100", name="Стол письменный", price=Decimal("1000"), aliases=["стол"]),
        CatalogItem(sku="CH-300", name="Стул офисный", price=Decimal("500"), aliases=["стул"]),
    ]


def make_draft(**overrides) -> ExtractedProposalDraft:
    payload = {
        "client_company": "ООО Ромашка",
        "items": [
            ExtractedLineItem(
                raw_mention="два стола",
                matched_sku="ST-100",
                name="Стол письменный",
                quantity=Decimal("2"),
            )
        ],
    }
    payload.update(overrides)
    return ExtractedProposalDraft(**payload)


class FakeSTT:
    def __init__(self, text: str = "Два стола") -> None:
        self.text = text
        self.calls = 0
        self.hints: list[str] = []

    async def transcribe(
        self, audio_path: str, language: str = "ru", prompt_hint: str = ""
    ) -> str:
        self.calls += 1
        self.hints.append(prompt_hint)
        return self.text


class FakeLLM:
    def __init__(self, draft: ExtractedProposalDraft | None = None) -> None:
        self.draft = draft or make_draft()
        self.calls: list[str] = []

    async def extract_proposal(self, transcript, candidate_items, system_override=None):
        self.calls.append(transcript)
        return self.draft


class FakeRenderer:
    def __init__(self) -> None:
        self.rendered = 0

    async def render_proposal(self, tenant, proposal) -> DocumentArtifact:
        self.rendered += 1
        return DocumentArtifact(
            summary_text=f"КП {proposal.proposal_number} на {proposal.grand_total}",
            filename="KP_test.pdf",
            content_bytes=b"%PDF-1.4 test",
            mime_type="application/pdf",
        )


def tenant_dir() -> Path:
    return PROJECT_ROOT / "tenants" / "demo"
