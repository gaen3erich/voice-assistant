"""Нормализация аудио через ffmpeg (ADR-0002) и проверка длительности.

Бинарь ищется в порядке: `FFMPEG_BIN` → `ffmpeg` в PATH → пакет
`imageio-ffmpeg` (локальная разработка, ADR-0012).
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import wave
from array import array
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.core.errors import (
    AudioConversionError,
    AudioTooLargeError,
    AudioTooLongError,
)

TEMP_PREFIX = "v2d-"


@dataclass(frozen=True)
class NormalizedAudio:
    path: Path
    duration_sec: float
    peak_amplitude: int


@lru_cache
def resolve_ffmpeg_binary(explicit: str | None = None) -> str:
    """Возвращает путь к ffmpeg или падает с понятной ошибкой конфигурации."""
    if explicit:
        direct = Path(explicit)
        if direct.is_file():
            return str(direct)
        found = shutil.which(explicit)
        if found:
            return found
        raise AudioConversionError(f"FFMPEG_BIN указывает на несуществующий файл: {explicit}")

    system = shutil.which("ffmpeg")
    if system:
        return system

    try:
        import imageio_ffmpeg  # noqa: PLC0415 - нужен только как dev-фолбэк

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # noqa: BLE001 - отсутствие пакета и битый бинарь равнозначны
        raise AudioConversionError(
            "ffmpeg не найден: установите системный ffmpeg или пакет imageio-ffmpeg"
        ) from exc


def _inspect_wav(path: Path) -> tuple[float, int]:
    """Длительность и пиковая амплитуда нормализованного PCM-файла."""
    with wave.open(str(path), "rb") as reader:
        frames = reader.getnframes()
        rate = reader.getframerate()
        raw = reader.readframes(frames)
    if rate <= 0:
        raise AudioConversionError("ffmpeg вернул файл с нулевой частотой дискретизации")

    samples = array("h")
    samples.frombytes(raw)
    peak = max(abs(min(samples)), abs(max(samples))) if samples else 0
    return len(samples) / float(rate), peak


class AudioNormalizer:
    """Приводит любой входной файл к 16 кГц mono PCM и проверяет лимиты."""

    def __init__(
        self,
        *,
        ffmpeg_bin: str,
        max_bytes: int,
        max_duration_sec: float,
        timeout_sec: float,
        tmp_root: Path,
    ) -> None:
        self.ffmpeg_bin = ffmpeg_bin
        self.max_bytes = max_bytes
        self.max_duration_sec = max_duration_sec
        self.timeout_sec = timeout_sec
        self.tmp_root = tmp_root

    @asynccontextmanager
    async def prepare(self, source: Path) -> AsyncIterator[NormalizedAudio]:
        """Конвертирует файл и удаляет временный каталог на выходе из контекста."""
        if not source.is_file():
            raise AudioConversionError("Аудиофайл не найден")
        size = source.stat().st_size
        if size == 0:
            raise AudioConversionError("Аудиофайл пустой")
        if size > self.max_bytes:
            raise AudioTooLargeError(f"Размер файла {size} больше лимита {self.max_bytes}")

        self.tmp_root.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix=TEMP_PREFIX, dir=self.tmp_root))
        output = workdir / "normalized.wav"

        try:
            await self._run_ffmpeg(source, output)
            duration, peak = _inspect_wav(output)
            if duration > self.max_duration_sec:
                raise AudioTooLongError(
                    f"Длительность {duration:.1f} с больше лимита {self.max_duration_sec:.0f} с"
                )
            yield NormalizedAudio(path=output, duration_sec=duration, peak_amplitude=peak)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    async def _run_ffmpeg(self, source: Path, output: Path) -> None:
        command = [
            self.ffmpeg_bin,
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(output),
        ]
        # stderr пишем в файл, а не в PIPE: на Windows именованные каналы
        # недоступны части процессов, а файл работает везде.
        log_path = output.parent / "ffmpeg.log"
        try:
            with log_path.open("wb") as log:
                process = await asyncio.create_subprocess_exec(
                    *command,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=log,
                )
                try:
                    await asyncio.wait_for(process.wait(), timeout=self.timeout_sec)
                except TimeoutError as exc:
                    process.kill()
                    await process.wait()
                    raise AudioConversionError(
                        f"ffmpeg не уложился в {self.timeout_sec:.0f} с"
                    ) from exc
        except OSError as exc:
            raise AudioConversionError(f"Не удалось запустить ffmpeg: {exc}") from exc

        if process.returncode != 0:
            details = log_path.read_text(encoding="utf-8", errors="replace").strip().splitlines()
            tail = details[-1] if details else f"код {process.returncode}"
            raise AudioConversionError(f"ffmpeg не смог обработать аудио: {tail}")
        if not output.is_file() or output.stat().st_size == 0:
            raise AudioConversionError("ffmpeg не создал выходной файл")
