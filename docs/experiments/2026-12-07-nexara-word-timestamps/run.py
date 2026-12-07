"""Run from the repository root with python -m ... or python path/to/run.py."""
import argparse
import asyncio
import hashlib
import json
import random
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from app.config import Settings

ARCHIVE = HERE.parent / "2026-12-07-voice-to-doc-quality" / "audio-pilot"
MODES = ("baseline", "words")
KEYS = ("text", "words", "segments", "language", "duration", "task", "model")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def now():
    return datetime.now(UTC).isoformat()


def selected_corpus():
    archive = read_json(ARCHIVE / "manifest.json")
    with (ARCHIVE / "results.jsonl").open(encoding="utf-8") as file:
        ids = {row["id"] for line in file if (row := json.loads(line))["profile"] != "text"}
    cases = {case["id"]: case["text"] for case in archive["cases"]}
    samples = [sample for sample in archive["samples"] if sample["id"] in ids]
    if len(samples) != 48 or len({sample["sha256"] for sample in samples}) != len(samples):
        raise SystemExit("Expected 48 unique archive samples")
    random.Random(20261207).shuffle(samples)
    for index, sample in enumerate(samples):
        audio = ARCHIVE / sample["audio"]
        if hashlib.sha256(audio.read_bytes()).hexdigest() != sample["sha256"]:
            raise SystemExit(f"Audio hash mismatch for {audio.name}")
        sample["audio"] = str(audio.relative_to(ROOT))
        sample["reference"] = cases[sample["case_id"]]
        sample["order"] = list(MODES[::1 if index % 2 == 0 else -1])
    return samples


async def run(output, samples):
    config = Settings()
    key = config.require_secret("nexara_api_key")
    url = urlsplit(config.nexara_api_url)
    write_json(output / "metadata.json", {
        "started_at": now(),
        "provider_host": url.hostname,
        "endpoint_path": url.path,
        "requested_model": config.nexara_model,
        "language": config.nexara_language,
        "timeout_sec": config.stt_timeout_sec,
        "pair_concurrency": 2,
        "retry_budget": 4,
        "fields": {"response_format": "verbose_json", "words_extra": {"timestamp_granularities[]": "word"}},
    })
    write_json(output / "corpus.json", samples)
    pending = iter(samples)
    retry_budget = 4
    stop = False
    headers = {"Authorization": f"Bearer {key}"}
    common = {"model": config.nexara_model, "language": config.nexara_language,
              "response_format": "verbose_json"}
    async with httpx.AsyncClient(timeout=config.stt_timeout_sec) as client:
        with (output / "attempts.jsonl").open("x", encoding="utf-8") as log:
            async def post(sample, mode, attempt):
                audio = ROOT / sample["audio"]
                fields = common.copy()
                if mode == "words":
                    fields["timestamp_granularities[]"] = "word"
                started = time.monotonic()
                row = {"id": sample["id"], "mode": mode, "attempt": attempt, "sent_at": now()}
                try:
                    with audio.open("rb") as file:
                        response = await client.post(config.nexara_api_url, headers=headers,
                            files={"file": (audio.name, file, "audio/wav")}, data=fields)
                    row["status"] = response.status_code
                    row["response_bytes"] = len(response.content)
                    if response.status_code == 200:
                        try:
                            payload = json.loads(response.text.replace(key, "[redacted]"))
                        except ValueError:
                            row["error"] = "InvalidJSON"
                        else:
                            row["payload"] = ({k: payload[k] for k in KEYS if k in payload}
                                              if isinstance(payload, dict) else payload)
                except httpx.TransportError as error:
                    row["error"] = type(error).__name__
                row["elapsed_sec"] = round(time.monotonic() - started, 4)
                log.write(json.dumps(row, ensure_ascii=False) + "\n")
                log.flush()
                return row

            async def worker():
                nonlocal stop, retry_budget
                for sample in pending:
                    if stop:
                        return
                    for mode in sample["order"]:
                        if stop:
                            return
                        row = await post(sample, mode, 1)
                        code = row.get("status", 0)
                        if code in {401, 402, 403}:
                            stop = True
                            print(f"Stopping after HTTP {code}", flush=True)
                            return
                        if (not stop and retry_budget and
                                (code in {0, 429} or 500 <= code < 600)):
                            retry_budget -= 1
                            await asyncio.sleep(1)
                            if stop:
                                return
                            retry = await post(sample, mode, 2)
                            if retry.get("status") in {401, 402, 403}:
                                stop = True
                                return
                    print(f"Pair complete {sample['id']}", flush=True)
            await asyncio.gather(worker(), worker())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=HERE / "run")
    parser.add_argument("--freeze-only", action="store_true")
    args = parser.parse_args()
    samples = selected_corpus()
    args.output.mkdir(parents=True, exist_ok=True)
    if args.freeze_only:
        write_json(args.output / "corpus.json", samples)
        return
    if (args.output / "attempts.jsonl").exists():
        raise SystemExit("Choose an unused output directory to preserve previous attempts")
    asyncio.run(run(args.output, samples))


if __name__ == "__main__":
    main()
