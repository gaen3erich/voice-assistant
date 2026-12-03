"""Нормализация аудио через ffmpeg и проверка лимитов (ADR-0002)."""

from __future__ import annotations

import math
import struct
import subprocess
import wave
from pathlib import Path

import pytest

from app.core.audio import AudioNormalizer, resolve_ffmpeg_binary
from app.core.errors import AudioConversionError, AudioTooLargeError, AudioTooLongError


def write_wav(path: Path, seconds: float = 1.0, rate: int = 44100, amplitude: int = 8000) -> None:
    frames = bytearray()
    for index in range(int(seconds * rate)):
        value = int(amplitude * math.sin(2 * math.pi * 440 * index / rate))
        frames += struct.pack("<h", value)
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(bytes(frames))


@pytest.fixture(scope="module")
def ffmpeg() -> str:
    try:
        return resolve_ffmpeg_binary(None)
    except AudioConversionError:
        pytest.skip("ffmpeg недоступен")


@pytest.fixture
def normalizer(tmp_path, ffmpeg) -> AudioNormalizer:
    return AudioNormalizer(
        ffmpeg_bin=ffmpeg,
        max_bytes=2 * 1024 * 1024,
        max_duration_sec=2.0,
        timeout_sec=30,
        tmp_root=tmp_path / "tmp",
    )


async def test_wav_normalized_to_16k_mono(normalizer, tmp_path) -> None:
    source = tmp_path / "input.wav"
    write_wav(source, seconds=1.0)

    async with normalizer.prepare(source) as audio:
        assert audio.path.exists()
        assert 0.9 <= audio.duration_sec <= 1.1
        assert audio.peak_amplitude > 0
        with wave.open(str(audio.path), "rb") as reader:
            assert reader.getframerate() == 16000
            assert reader.getnchannels() == 1
            assert reader.getsampwidth() == 2


async def test_other_container_converted(normalizer, tmp_path, ffmpeg) -> None:
    source = tmp_path / "input.wav"
    write_wav(source, seconds=1.0)
    target = tmp_path / "input.ogg"
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-i", str(source), "-c:a", "libopus", str(target)],
        check=True,
    )

    async with normalizer.prepare(target) as audio:
        assert 0.9 <= audio.duration_sec <= 1.1


async def test_silence_has_zero_peak(normalizer, tmp_path) -> None:
    source = tmp_path / "silence.wav"
    write_wav(source, seconds=1.0, amplitude=0)

    async with normalizer.prepare(source) as audio:
        assert audio.peak_amplitude == 0


async def test_duration_limit_enforced(normalizer, tmp_path) -> None:
    source = tmp_path / "long.wav"
    write_wav(source, seconds=3.0)
    with pytest.raises(AudioTooLongError):
        async with normalizer.prepare(source):
            pass


async def test_size_limit_enforced(tmp_path, ffmpeg) -> None:
    normalizer = AudioNormalizer(
        ffmpeg_bin=ffmpeg,
        max_bytes=100,
        max_duration_sec=10,
        timeout_sec=30,
        tmp_root=tmp_path / "tmp",
    )
    source = tmp_path / "input.wav"
    write_wav(source, seconds=1.0)
    with pytest.raises(AudioTooLargeError):
        async with normalizer.prepare(source):
            pass


async def test_broken_file_rejected(normalizer, tmp_path) -> None:
    source = tmp_path / "broken.ogg"
    source.write_bytes(b"not an audio file at all")
    with pytest.raises(AudioConversionError):
        async with normalizer.prepare(source):
            pass


async def test_temp_dir_removed_after_use(normalizer, tmp_path) -> None:
    source = tmp_path / "input.wav"
    write_wav(source, seconds=0.5)
    tmp_root = normalizer.tmp_root
    async with normalizer.prepare(source) as audio:
        workdir = audio.path.parent
        assert workdir.exists()
    assert not workdir.exists()
    assert list(tmp_root.iterdir()) == []
