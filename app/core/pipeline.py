"""Оркестратор пайплайна «голос → документ» (§3 спецификации).

Ядро не знает, откуда пришёл запрос: канал передаёт нормализованный
`IncomingRequest`, а провайдеры — только через контракты из `ports.py`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date
from pathlib import Path

from app.core.audio import AudioNormalizer
from app.core.errors import EmptyTranscriptError, ExtractionError, ValidationError
from app.core.formatting import format_date_ru
from app.core.grounding import select_candidates
from app.core.models import (
    IncomingRequest,
    JobStage,
    PipelineResult,
)
from app.core.ports import CatalogProvider, DocumentRenderer, LLMExtractor, STTProvider
from app.core.pricing import make_proposal_number, price_proposal
from app.core.tenants import TenantConfig

StageCallback = Callable[[JobStage], Awaitable[None]]


async def _noop_stage(_: JobStage) -> None:
    return None


class Pipeline:
    def __init__(
        self,
        *,
        stt: STTProvider,
        llm: LLMExtractor,
        renderer: DocumentRenderer,
        catalog: CatalogProvider,
        audio_normalizer: AudioNormalizer,
        silence_peak: int = 500,
    ) -> None:
        self.stt = stt
        self.llm = llm
        self.renderer = renderer
        self.catalog = catalog
        self.audio_normalizer = audio_normalizer
        self.silence_peak = silence_peak

    async def run(
        self,
        *,
        tenant: TenantConfig,
        request: IncomingRequest,
        job_id: str,
        audio_path: Path | None = None,
        on_stage: StageCallback = _noop_stage,
    ) -> PipelineResult:
        transcript = await self._transcribe(request, audio_path, on_stage)

        await on_stage(JobStage.EXTRACTING)
        catalog_items = await self.catalog.get_items(tenant.tenant_id)
        candidates = select_candidates(transcript, catalog_items)
        draft = await self.llm.extract_proposal(
            transcript, candidates, tenant.load_prompt_override()
        )
        if not draft.items:
            raise ExtractionError(
                "В сообщении не нашлось ни одной позиции для коммерческого предложения."
            )

        await on_stage(JobStage.PRICING)
        today = date.today()
        proposal = price_proposal(
            draft,
            {item.sku: item for item in catalog_items},
            proposal_number=make_proposal_number(today, job_id),
            date_str=format_date_ru(today),
            vat_mode=tenant.pricing.vat_mode,
            vat_rate=tenant.pricing.vat_rate,
            currency=tenant.pricing.currency,
        )

        await on_stage(JobStage.RENDERING)
        artifact = await self.renderer.render_proposal(tenant, proposal)
        return PipelineResult(transcript=transcript, proposal=proposal, artifact=artifact)

    async def _transcribe(
        self, request: IncomingRequest, audio_path: Path | None, on_stage: StageCallback
    ) -> str:
        if request.text_input:
            text = request.text_input.strip()
            if not text:
                raise ValidationError("Пустой текст запроса")
            return text

        if audio_path is None:
            raise ValidationError("Нужен аудиофайл или текст")

        await on_stage(JobStage.NORMALIZING_AUDIO)
        async with self.audio_normalizer.prepare(audio_path) as normalized:
            if normalized.peak_amplitude < self.silence_peak:
                raise EmptyTranscriptError("В записи нет речи: слишком тихо.")
            await on_stage(JobStage.TRANSCRIBING)
            hint = await self.catalog.get_vocabulary_hint(request.tenant_id)
            transcript = await self.stt.transcribe(str(normalized.path), prompt_hint=hint)
        if not transcript.strip():
            raise EmptyTranscriptError("Распознавание вернуло пустой текст")
        # Сырой транскрипт не переписывается: LLM и валидация работают с текстом как есть.
        return transcript
