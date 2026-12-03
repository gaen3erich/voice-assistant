"""Сквозной пайплайн с поддельными STT/LLM/рендером: этапы, цены, ошибки."""

from __future__ import annotations

from contextlib import asynccontextmanager
from decimal import Decimal

import pytest

from app.config import PROJECT_ROOT
from app.core.audio import NormalizedAudio
from app.core.errors import EmptyTranscriptError, ExtractionError
from app.core.models import IncomingRequest, JobStage
from app.core.pipeline import Pipeline
from app.core.tenants import TenantRegistry
from tests.conftest import FakeLLM, FakeRenderer, FakeSTT, make_draft


class DummyNormalizer:
    def __init__(self, peak: int = 3000) -> None:
        self.peak = peak
        self.used = 0

    @asynccontextmanager
    async def prepare(self, source):
        self.used += 1
        yield NormalizedAudio(path=source, duration_sec=1.0, peak_amplitude=self.peak)


class FakeCatalog:
    def __init__(self, items) -> None:
        self.items = items

    async def get_items(self, tenant_id: str):
        return self.items

    async def get_vocabulary_hint(self, tenant_id: str, max_chars: int = 400) -> str:
        return "Стол письменный, Стул офисный"[:max_chars]


def build_pipeline(catalog, *, llm=None, stt=None, peak: int = 3000):
    normalizer = DummyNormalizer(peak=peak)
    renderer = FakeRenderer()
    pipeline = Pipeline(
        stt=stt or FakeSTT("Два стола"),
        llm=llm or FakeLLM(),
        renderer=renderer,
        catalog=FakeCatalog(catalog),
        audio_normalizer=normalizer,
        silence_peak=500,
    )
    return pipeline, normalizer, renderer


def request(text: str | None = None) -> IncomingRequest:
    return IncomingRequest(
        request_id="job-1",
        tenant_id="demo",
        text_input=text,
    )


@pytest.fixture
def tenant():
    return TenantRegistry(PROJECT_ROOT / "tenants").load("demo")


async def test_text_bypasses_stt(tenant, catalog) -> None:
    stt = FakeSTT("не должен вызываться")
    pipeline, normalizer, renderer = build_pipeline(catalog, stt=stt)
    stages: list[JobStage] = []

    async def on_stage(stage: JobStage) -> None:
        stages.append(stage)

    result = await pipeline.run(
        tenant=tenant,
        request=request("Два стола"),
        job_id="abc123",
        on_stage=on_stage,
    )

    assert stt.calls == 0
    assert normalizer.used == 0
    assert stages == [JobStage.EXTRACTING, JobStage.PRICING, JobStage.RENDERING]
    assert result.proposal.items[0].unit_price == Decimal("1000")
    assert result.proposal.grand_total == Decimal("2400.00")  # 2000 + НДС 20%
    assert renderer.rendered == 1


async def test_audio_goes_through_stt(tenant, catalog) -> None:
    stt = FakeSTT("Два стола")
    pipeline, normalizer, _ = build_pipeline(catalog, stt=stt)
    stages: list[JobStage] = []

    async def on_stage(stage: JobStage) -> None:
        stages.append(stage)

    result = await pipeline.run(
        tenant=tenant,
        request=request(),
        job_id="abc123",
        audio_path=PROJECT_ROOT / "does-not-matter.ogg",
        on_stage=on_stage,
    )

    assert normalizer.used == 1
    assert stt.calls == 1
    assert stt.hints == ["Стол письменный, Стул офисный"]
    assert stages[:2] == [JobStage.NORMALIZING_AUDIO, JobStage.TRANSCRIBING]
    assert result.transcript == "Два стола"


async def test_silence_rejected_before_stt(tenant, catalog) -> None:
    stt = FakeSTT()
    pipeline, _, _ = build_pipeline(catalog, stt=stt, peak=0)
    with pytest.raises(EmptyTranscriptError):
        await pipeline.run(
            tenant=tenant,
            request=request(),
            job_id="abc123",
            audio_path=PROJECT_ROOT / "voice.ogg",
        )
    assert stt.calls == 0


async def test_transcript_passed_to_llm_unchanged(tenant, catalog) -> None:
    """Сырой текст Nexara не переписывается перед LLM (ADR-0004)."""
    raw = "  Два стола СТ-100,   три стула; скидка 5%  "
    llm = FakeLLM()
    pipeline, _, _ = build_pipeline(catalog, stt=FakeSTT(raw), llm=llm)
    result = await pipeline.run(
        tenant=tenant,
        request=request(),
        job_id="abc123",
        audio_path=PROJECT_ROOT / "voice.ogg",
    )
    assert llm.calls == [raw]
    assert result.transcript == raw


async def test_no_items_raises(tenant, catalog) -> None:
    pipeline, _, _ = build_pipeline(catalog, llm=FakeLLM(make_draft(items=[])))
    with pytest.raises(ExtractionError):
        await pipeline.run(tenant=tenant, request=request("Привет"), job_id="abc123")


async def test_missing_sku_produces_warning(tenant, catalog) -> None:
    draft = make_draft(
        items=[
            {
                "raw_mention": "шкаф",
                "matched_sku": None,
                "name": "Шкаф",
                "quantity": "1",
            }
        ]
    )
    pipeline, _, _ = build_pipeline(catalog, llm=FakeLLM(draft))
    result = await pipeline.run(tenant=tenant, request=request("Шкаф"), job_id="abc123")
    assert result.proposal.items[0].price_source == "missing"
    assert any("не найдена" in warning for warning in result.proposal.warnings)
