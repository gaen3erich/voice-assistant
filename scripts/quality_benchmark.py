"""Reproducible synthetic audio benchmark; no production data or application edits.

python -m scripts.quality_benchmark prepare
python -m scripts.quality_benchmark run --live --limit 1
python -m scripts.quality_benchmark run --live
python -m scripts.quality_benchmark report

Extra evaluation dependencies: edge-tts, numpy. Application dependencies include
WeasyPrint and its system libraries. Preparation calls Microsoft Edge TTS;
--live calls the configured STT/LLM and may incur provider charges.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
import hashlib
import html
import importlib.metadata
import json
import logging
from pathlib import Path
import re
import subprocess
import time
import wave

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "tests/fixtures/voice_quality_cases.json"
DEFAULT_OUTPUT = ROOT / ".tmp/quality-benchmark"
VOICES = ("ru-RU-SvetlanaNeural", "ru-RU-DmitryNeural")
PROFILES = ("clean", "quiet_24db", "noise_20db", "noise_5db", "pauses", "dropouts")
RATE = 16000


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def load_cases():
    return json.loads(CASES.read_text(encoding="utf-8"))


def read_wave(path: Path):
    import numpy as np
    with wave.open(str(path), "rb") as source:
        assert source.getframerate() == RATE and source.getnchannels() == 1
        return np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").astype(float) / 32768


def write_wave(path: Path, samples) -> None:
    import numpy as np
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as target:
        target.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        target.writeframes((np.clip(samples, -1, 0.9999) * 32768).astype("<i2").tobytes())


def degrade(samples, profile: str, seed: int):
    import numpy as np
    result = samples.copy()
    if profile == "quiet_24db":
        result *= 10 ** (-24 / 20)
    elif profile.startswith("noise_"):
        snr = int(profile.removeprefix("noise_").removesuffix("db"))
        rng = np.random.default_rng(seed)
        noise = rng.normal(size=len(result))
        # Broadband background plus low-frequency hum; synthetic, not an office recording.
        noise += 0.5 * np.sin(2 * np.pi * 100 * np.arange(len(result)) / RATE)
        signal_rms = np.sqrt(np.mean(result ** 2))
        noise *= signal_rms / (10 ** (snr / 20) * np.sqrt(np.mean(noise ** 2)))
        result += noise
        result /= max(1, float(np.max(np.abs(result))) / 0.95)
    elif profile == "pauses":
        # Insert 0.7 seconds at low-energy boundaries near thirds; retain all speech.
        cuts = []
        for fraction in (1 / 3, 2 / 3):
            center = int(len(result) * fraction)
            candidates = range(max(RATE // 10, center - RATE), min(len(result) - RATE // 10, center + RATE), RATE // 100)
            cut = min(candidates, key=lambda i: float(np.mean(result[i - 160:i + 160] ** 2)))
            cuts.append(cut)
        result = np.concatenate([result[:cuts[0]], np.zeros(int(RATE * .7)), result[cuts[0]:cuts[1]], np.zeros(int(RATE * .7)), result[cuts[1]:]])
    elif profile == "dropouts":
        # Destructive stress case: mask 180 ms every 3 seconds, potentially erasing meaning.
        for offset in range(RATE, len(result), RATE * 3):
            result[offset:offset + int(RATE * .18)] = 0
    elif profile != "clean":
        raise ValueError(profile)
    return result


async def prepare(output: Path, voices=VOICES) -> None:
    import edge_tts
    from app.core.audio import resolve_ffmpeg_binary
    ffmpeg = resolve_ffmpeg_binary()
    cases = load_cases()
    manifest_path = output / "manifest.json"
    old = json.loads(manifest_path.read_text()) if manifest_path.exists() else None
    if old and old["cases_sha256"] != digest(CASES.read_bytes()):
        raise SystemExit("Corpus changed: choose a new --output directory.")
    preparation = {"cases_sha256": digest(CASES.read_bytes()), "voices": list(voices), "profiles": list(PROFILES)}
    preparation_path = output / "preparation.json"
    if preparation_path.exists() and json.loads(preparation_path.read_text()) != preparation:
        raise SystemExit("Preparation inputs changed: choose a new output directory.")
    write_json(preparation_path, preparation)
    samples = []
    for case in cases:
        for voice in voices:
            key = f"{case['id']}__{voice}"
            base = output / "audio" / f"{key}__source.wav"
            base.parent.mkdir(parents=True, exist_ok=True)
            if not base.exists():
                mp3 = base.with_suffix(".mp3")
                for attempt in range(3):
                    try:
                        await asyncio.wait_for(edge_tts.Communicate(case["text"], voice).save(str(mp3)), 45)
                        break
                    except Exception as exc:
                        mp3.unlink(missing_ok=True)
                        print(f"TTS retry {key}: {type(exc).__name__}", flush=True)
                        if attempt == 2:
                            raise SystemExit("TTS unavailable; preparation incomplete. Rerun prepare to resume.") from None
                        await asyncio.sleep(2 * (attempt + 1))
                subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(mp3), "-ac", "1", "-ar", str(RATE), "-c:a", "pcm_s16le", str(base)], check=True, capture_output=True)
            clean = read_wave(base)
            for profile in PROFILES:
                sample_id = f"{key}__{profile}"
                target = output / "audio" / f"{sample_id}.wav"
                seed = int(digest(sample_id.encode())[:8], 16)
                write_wave(target, degrade(clean, profile, seed))
                samples.append({"id": sample_id, "case_id": case["id"], "voice": voice, "profile": profile, "audio": str(target.relative_to(output)), "duration_sec": len(read_wave(target)) / RATE, "sha256": digest(target.read_bytes()), "seed": seed, "destructive": profile == "dropouts"})
            print(f"prepared {key}", flush=True)
    write_json(manifest_path, {"cases_sha256": digest(CASES.read_bytes()), "cases": cases, "voices": voices, "profiles": PROFILES, "samples": samples, "edge_tts_version": importlib.metadata.version("edge-tts"), "created_at": datetime.now(UTC).isoformat()})
    print(f"Prepared {len(samples)} audio variants, {sum(s['duration_sec'] for s in samples)/60:.1f} audio minutes.", flush=True)


def score(case: dict, proposal: dict) -> dict:
    """Exact financial oracle; wording matches only flag manual review, never prove semantics."""
    def normalized_row(row):
        return (row[0] or "<missing>", *(str(Decimal(str(value)).normalize()) for value in row[1:]))
    expected = Counter(normalized_row(row) for row in case["items"])
    actual = Counter(normalized_row([row["sku"], row["quantity"], row["unit_price"], row["discount_percent"]]) for row in proposal["items"])
    errors = []
    if expected != actual:
        errors.append({"field": "items(sku,quantity,price,discount)", "expected": list(expected.elements()), "actual": list(actual.elements())})
    for field, want, got in (
        ("global_discount", case["global_discount"], proposal["draft"]["global_discount_percent"]),
        ("grand_total", case["total"], proposal["grand_total"]),
    ):
        if Decimal(want) != Decimal(got):
            errors.append({"field": field, "expected": want, "actual": got})
    terms_review = [field for field, pattern in case["terms"].items() if not re.search(pattern, str(proposal["draft"].get(field) or ""), re.I)]
    return {"financial_ok": not errors, "financial_errors": errors, "terms_review": terms_review, "warnings": proposal["warnings"], "silent_financial_error": bool(errors) and not proposal["warnings"]}


class RecordingSTT:
    def __init__(self, inner):
        self.inner = inner
        self.transcript = None
        self.seconds = 0.0

    async def transcribe(self, *args, **kwargs):
        started = time.perf_counter()
        try:
            self.transcript = await self.inner.transcribe(*args, **kwargs)
            return self.transcript
        finally:
            self.seconds = time.perf_counter() - started


async def run_live(output: Path, limit: int | None, text_only: bool = False) -> None:
    from app.config import Settings
    from app.core.audio import AudioNormalizer, resolve_ffmpeg_binary
    from app.core.models import IncomingRequest
    from app.core.pipeline import Pipeline
    from app.core.tenants import TenantRegistry
    from app.adapters.catalog.csv_loader import CsvCatalogProvider
    from app.adapters.llm.openai_compat import OpenAICompatibleExtractor
    from app.adapters.stt.nexara import NexaraSTTProvider
    from app.adapters.renderer.pdf_weasy import WeasyPdfRenderer
    if (output / "manifest.json").exists():
        manifest = json.loads((output / "manifest.json").read_text())
    elif text_only:
        preparation = json.loads((output / "preparation.json").read_text())
        manifest = {**preparation, "cases": load_cases(), "samples": []}
    else:
        raise SystemExit("Audio preparation incomplete; use --text-only or finish prepare.")
    if manifest["cases_sha256"] != digest(CASES.read_bytes()):
        raise SystemExit("Corpus changed: prepare in a new output directory.")
    settings = Settings()
    tenant = TenantRegistry(ROOT / "tenants").load("demo")
    fingerprint = {
        "cases_sha256": manifest["cases_sha256"],
        "voices": manifest["voices"], "profiles": manifest["profiles"],
        "source_sha256": {str(p.relative_to(ROOT)): digest(p.read_bytes()) for p in sorted((ROOT / "app").rglob("*.py"))},
        "tenant_sha256": {str(p.relative_to(ROOT)): digest(p.read_bytes()) for p in sorted(tenant.base_dir.rglob("*")) if p.is_file()},
        "evaluator_sha256": digest(Path(__file__).read_bytes()),
        "llm_model": settings.llm_model, "stt_model": settings.nexara_model,
        "llm_endpoint_sha256": digest(settings.llm_base_url.encode()),
        "stt_endpoint_sha256": digest(settings.nexara_api_url.encode()),
        "audio_silence_peak": settings.audio_silence_peak,
        "max_audio_mb": settings.max_audio_mb, "max_audio_duration_sec": settings.max_audio_duration_sec,
        "versions": {name: importlib.metadata.version(name) for name in ["httpx", "pydantic", "weasyprint", "rapidfuzz"]},
    }
    meta_path = output / "run_metadata.json"
    if meta_path.exists() and json.loads(meta_path.read_text()) != fingerprint:
        raise SystemExit("Code, models or corpus changed: choose a new output directory; refusing mixed results.")
    write_json(meta_path, fingerprint)
    results_path = output / "results.jsonl"
    prior = [json.loads(line) for line in results_path.read_text().splitlines()] if results_path.exists() else []
    completed = {row["id"] for row in prior}
    cases = {case["id"]: case for case in manifest["cases"]}
    tasks = [{"id": f"{case}__text", "case_id": case, "profile": "text", "voice": None} for case in cases] + ([] if text_only else manifest["samples"])
    prior_by_id = {row["id"]: row for row in prior}
    for sample in tasks:
        if sample["id"] in prior_by_id and sample.get("sha256") != prior_by_id[sample["id"]].get("sha256"):
            raise SystemExit("Previously evaluated audio changed: choose a new output directory.")
    todo = [sample for sample in tasks if sample["id"] not in completed]
    if limit is not None:
        todo = todo[:limit]
    # Limit provider calls to two concurrent jobs. No HTTP endpoints, MAX delivery or production DB.
    sem = asyncio.Semaphore(2)
    stop = asyncio.Event()
    renderer = WeasyPdfRenderer(settings.render_timeout_sec)
    catalog = CsvCatalogProvider(tenant.catalog_path())
    normalizer = AudioNormalizer(ffmpeg_bin=resolve_ffmpeg_binary(), max_bytes=settings.max_audio_mb*1024*1024, max_duration_sec=settings.max_audio_duration_sec, timeout_sec=settings.ffmpeg_timeout_sec, tmp_root=output / "tmp")

    async def one(sample):
        async with sem:
            if stop.is_set():
                return
            case = cases[sample["case_id"]]
            audio_path = output / sample["audio"] if sample.get("audio") else None
            if audio_path and digest(audio_path.read_bytes()) != sample["sha256"]:
                stop.set()
                raise RuntimeError("Audio checksum mismatch")
            stt = NexaraSTTProvider(api_key=settings.require_secret("nexara_api_key"), api_url=settings.nexara_api_url, model=settings.nexara_model, language=settings.nexara_language, timeout_sec=settings.stt_timeout_sec, retries=settings.stt_retries)
            captured = RecordingSTT(stt)
            llm = OpenAICompatibleExtractor(api_key=settings.require_secret("llm_api_key"), base_url=settings.llm_base_url, model=settings.llm_model, timeout_sec=settings.llm_timeout_sec, retries=settings.llm_retries)
            usage = []
            fatal_http = []
            async def observe(response):
                if response.status_code in (401, 402, 403):
                    fatal_http.append(response.status_code)
                    stop.set()
                if response.status_code == 200:
                    await response.aread()
                    try:
                        raw = response.json().get("usage", {})
                        usage.append({k: v for k, v in raw.items() if isinstance(v, (int, float))})
                    except (ValueError, AttributeError):
                        pass
            llm._client.event_hooks["response"] = [observe]
            stt._client.event_hooks["response"] = [observe]
            pipeline = Pipeline(stt=captured, llm=llm, renderer=renderer, catalog=catalog, audio_normalizer=normalizer, silence_peak=settings.audio_silence_peak)
            row = {**sample, "expected": case, "started_at": datetime.now(UTC).isoformat()}
            started = time.perf_counter()
            try:
                result = await pipeline.run(tenant=tenant, request=IncomingRequest(request_id=sample["id"], tenant_id="demo", text_input=case["text"] if sample["profile"] == "text" else None), job_id=digest(sample["id"].encode())[:32], audio_path=audio_path)
                proposal = result.proposal.model_dump(mode="json")
                artifact = output / "pdf" / f"{sample['id']}.pdf"
                artifact.parent.mkdir(parents=True, exist_ok=True)
                artifact.write_bytes(result.artifact.content_bytes)
                row.update(status="completed", transcript=result.transcript, proposal=proposal, artifact=str(artifact.relative_to(output)), **score(case, proposal))
            except Exception as exc:
                # Do not persist raw HTTP exceptions: URLs or provider messages may contain secrets.
                row.update(status="failed", error_type=type(exc).__name__, error_code=getattr(exc, "code", "unexpected"), transcript=captured.transcript)
                if fatal_http:
                    row["provider_http_status"] = fatal_http
            finally:
                await stt.aclose()
                await llm.aclose()
            row.update(elapsed_sec=round(time.perf_counter()-started, 3), stt_sec=round(captured.seconds, 3), usage=usage)
            with results_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            verdict = "pass" if row.get("financial_ok") else row.get("error_code", "financial_mismatch")
            print(f"{sample['id']}: {verdict}, {row['elapsed_sec']}s", flush=True)
    await asyncio.gather(*(one(sample) for sample in todo))
    if stop.is_set():
        print("Stopped remaining calls: provider authorization/quota error. See sanitized result codes.", flush=True)


def report(output: Path) -> None:
    rows = [json.loads(line) for line in (output / "results.jsonl").read_text().splitlines()]
    baseline = {row["case_id"]: row for row in rows if row["profile"] == "text"}
    summary = []
    for profile in ("text", *PROFILES):
        group = [row for row in rows if row["profile"] == profile]
        if not group:
            continue
        summary.append({"profile": profile, "attempts": len(group), "completed": sum(r["status"] == "completed" for r in group), "financial_errors": sum(r["status"] == "completed" and not r["financial_ok"] for r in group), "pipeline_failures": sum(r["status"] != "completed" for r in group), "silent_financial_errors": sum(r.get("silent_financial_error", False) for r in group), "terms_review": sum(bool(r.get("terms_review")) for r in group), "mean_seconds": round(sum(r["elapsed_sec"] for r in group)/len(group), 2)})
    for row in rows:
        base = baseline.get(row["case_id"], {})
        row["comparison"] = "text_control" if row["profile"] == "text" else "audio_failure_with_passing_text" if base.get("financial_ok") and not row.get("financial_ok") else "text_control_also_failed" if not base.get("financial_ok") else "no_financial_difference"
    write_json(output / "summary.json", {"groups": summary, "total_attempts": len(rows), "audio_minutes_attempted": round(sum(r.get("duration_sec", 0) for r in rows)/60, 2), "llm_total_tokens": sum(u.get("total_tokens", 0) for r in rows for u in r["usage"]), "limits": ["Synthetic screening, not a production error-rate estimate.", "Audio variants share source texts and synthetic voices; observations are dependent. Actual voice count is in manifest.json.", "Dropouts erase information and must be interpreted separately.", "Financial oracle is exact; client identity, units, wording, payment/delivery semantics and PDF layout require manual review.", "Audio versus text differences do not prove STT causality: inspect transcript and repeat if needed.", "No mobile browser, microphone, queue or delivery testing."]})
    headers = list(summary[0]) if summary else []
    table = "<table><tr>" + "".join(f"<th>{html.escape(h)}</th>" for h in headers) + "</tr>"
    for group in summary:
        table += "<tr>" + "".join(f"<td>{html.escape(str(group[h]))}</td>" for h in headers) + "</tr>"
    table += "</table>"
    detail = []
    for row in rows:
        verdict = "финансовые поля совпали" if row.get("financial_ok") else "ОШИБКА / требует разбора"
        links = f'<a href="{html.escape(row["artifact"])}">PDF</a>' if row.get("artifact") else ""
        player = f'<audio controls preload="none" src="{html.escape(row["audio"])}"></audio>' if row.get("audio") else ""
        details = {key: row.get(key) for key in ["comparison", "error_code", "financial_errors", "terms_review", "warnings", "proposal"]}
        detail.append(f'<details><summary>{html.escape(row["id"])} — {verdict}</summary>{links}{player}<h3>Эталон</h3><p>{html.escape(row["expected"]["text"])}</p><h3>Распознано</h3><p>{html.escape(row.get("transcript") or "—")}</p><pre>{html.escape(json.dumps(details, ensure_ascii=False, indent=2))}</pre></details>')
    document = '<!doctype html><meta charset="utf-8"><title>Voice-to-Doc: проверка качества</title><style>body{font:16px system-ui;max-width:1200px;margin:30px auto;padding:20px}table{border-collapse:collapse}td,th{border:1px solid #bbb;padding:8px}details{margin:12px 0;padding:12px;background:#f4f5f7}pre{white-space:pre-wrap}audio{display:block;margin:12px 0}</style><h1>Синтетическая проверка текущего пайплайна</h1><p>Финансовые ошибки проверены по заранее заданным значениям. Условия и PDF требуют отдельной проверки. Это не оценка частоты ошибок реальных менеджеров. Dropouts содержит утрату речи. Сбой пайплайна считается отдельно от неверного документа.</p>' + table + ''.join(detail)
    (output / "report.html").write_text(document, encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["prepare", "run", "report"])
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--live", action="store_true", help="Allow paid STT/LLM calls")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--voices", nargs="+", default=list(VOICES), help="TTS voices for preparation")
    parser.add_argument("--text-only", action="store_true", help="Run text controls while audio preparation is incomplete")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    if args.command == "prepare":
        asyncio.run(prepare(args.output, args.voices))
    elif args.command == "run":
        if not args.live:
            parser.error("run requires --live; provider calls may incur charges")
        asyncio.run(run_live(args.output, args.limit, args.text_only))
    else:
        report(args.output)


if __name__ == "__main__":
    main()
