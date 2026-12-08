"""Repeat the frozen-gate comparison with the configured DeepSeek as reviewer."""
import asyncio
import json
import sys
import time
from urllib.parse import urlsplit

import httpx

from compare_gate import SOURCE, read_rows, review_request, successful, summarize
from run import HERE, ROOT, save

sys.path.insert(0, str(ROOT))
from app.config import Settings

OUTPUT = HERE / "deepseek-gate-comparison"


async def main():
    settings = Settings()
    key = settings.require_secret("llm_api_key")
    cases = json.loads((SOURCE / "corpus.json").read_text())
    gate = json.loads((SOURCE / "gate.json").read_text())
    source = read_rows(SOURCE / "attempts.jsonl")
    decisions = successful(source, "decision")
    sol = successful(source, "B")
    template = next(iter(sol.values()))["request"]
    routed = {case_id for case_id, scores in gate["scores"].items() if min(scores.values()) < gate["threshold"]}
    assert routed == set(sol)
    original = {case["id"]: review_request(case, decisions, template) for case in cases}
    assert all(original[case_id] == row["request"] for case_id, row in sol.items())
    requests = {
        case_id: {"model": settings.llm_model,
                  "messages": [{"role": "system", "content": body["instructions"]},
                               {"role": "user", "content": body["input"]}],
                  "thinking": {"type": "enabled"}, "reasoning_effort": "high",
                  "response_format": {"type": "json_object"}, "max_tokens": 2000}
        for case_id, body in original.items()
    }
    OUTPUT.mkdir(exist_ok=True)
    save(OUTPUT / "requests.json", requests)
    save(OUTPUT / "metadata.json", {"endpoint_host": urlsplit(settings.llm_base_url).hostname,
                                   "requested_model": settings.llm_model, "thinking": "enabled",
                                   "reasoning_effort": "high", "retry_on_length_max_tokens": 8192})
    log = OUTPUT / "attempts.jsonl"
    previous = read_rows(log)
    complete = successful([r for r in previous if r["request"]["max_tokens"] == 2000], "B")
    recovered = successful([r for r in previous if r["request"]["max_tokens"] == 8192], "B")
    semaphore = asyncio.Semaphore(3)
    url = settings.llm_base_url.rstrip("/") + "/chat/completions"
    async with httpx.AsyncClient(timeout=90, headers={"Authorization": f"Bearer {key}"}) as client:
        async def submit(case_id, body):
            prior = complete if body["max_tokens"] == 2000 else recovered
            if case_id in prior:
                assert prior[case_id]["request"] == body
                return
            async with semaphore:
                started = time.monotonic()
                row = {"id": case_id, "arm": "B", "request": body}
                try:
                    response = await client.post(url, json=body)
                    row["status"] = response.status_code
                    raw = json.loads(response.text.replace(key, "[redacted]"))
                    if response.is_success:
                        choice = raw["choices"][0]
                        message = choice["message"]
                        row["response"] = {"id": raw.get("id"), "model": raw.get("model"),
                                           "usage": raw["usage"], "finish_reason": choice["finish_reason"],
                                           "content": message.get("content"),
                                           "thinking_observed": bool(message.get("reasoning_content"))}
                    else:
                        row["response"] = {"error": raw.get("error")}
                except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
                    row.update(status=0, response={"error": type(exc).__name__})
                row["seconds"] = round(time.monotonic() - started, 3)
                with log.open("a", encoding="utf-8") as file:
                    file.write(json.dumps(row, ensure_ascii=False) + "\n")
                print(case_id, row["status"], row["seconds"],
                      row["response"].get("finish_reason", row["response"].get("error")), flush=True)

        first = next(iter(requests))
        await submit(first, requests[first])
        if first not in successful(read_rows(log), "B"):
            raise SystemExit("DeepSeek connectivity probe failed")
        await asyncio.gather(*(submit(case_id, body) for case_id, body in requests.items() if case_id != first))

        first_pass = successful([r for r in read_rows(log) if r["request"]["max_tokens"] == 2000], "B")
        if set(first_pass) != set(requests):
            raise SystemExit(f"Completed {len(first_pass)} of {len(requests)} first requests")
        truncated = [case_id for case_id, row in first_pass.items()
                     if row["response"]["finish_reason"] == "length"]
        await asyncio.gather(*(submit(case_id, requests[case_id] | {"max_tokens": 8192})
                               for case_id in truncated))

    rows = successful(read_rows(log), "B")
    normalized = {}
    for case_id, row in rows.items():
        raw = row["response"]
        attempts = [first_pass[case_id], row] if row["request"]["max_tokens"] == 8192 else [row]
        normalized[case_id] = row | {"fallback": raw["finish_reason"] != "stop", "seconds": round(sum(r["seconds"] for r in attempts), 3), "response": {
            "status": "completed" if raw["finish_reason"] == "stop" else raw["finish_reason"],
            "output": [{"type": "message", "content": [{"type": "output_text", "text": raw["content"]}]}],
            "usage": {"input_tokens": sum(r["response"]["usage"]["prompt_tokens"] for r in attempts),
                      "output_tokens": sum(r["response"]["usage"]["completion_tokens"] for r in attempts)},
        }}

    summarize(cases, decisions, {k: v for k, v in normalized.items() if k in routed},
              {k: v for k, v in normalized.items() if k not in routed}, OUTPUT)

    result_file = OUTPUT / "summary.json"
    result = json.loads(result_file.read_text())
    for name in ("sol_calls_with_gate", "sol_calls_always_review"):
        result[name.replace("sol_", "deepseek_")] = result.pop(name)
    for name in ("sol_with_gate", "sol_always", "sol_extra"):
        result["tokens"][name.replace("sol_", "deepseek_")] = result["tokens"].pop(name)
    result["first_pass_truncated"] = truncated
    result["fallback_to_original"] = [case_id for case_id, row in normalized.items() if row["fallback"]]
    result["returned_models"] = sorted({row["response"]["model"] for row in rows.values()})
    result["deepseek_usage"] = {}
    all_attempts = read_rows(log)
    for mode, ids in (("with_gate", routed), ("always_review", set(requests))):
        usages = [row["response"]["usage"] for row in all_attempts
                  if row["id"] in ids and row["status"] == 200]
        result["deepseek_usage"][mode] = {
            "calls": len(usages),
            **{name: sum(usage[name] for usage in usages)
               for name in ("prompt_cache_hit_tokens", "prompt_cache_miss_tokens", "completion_tokens")},
            "reasoning_tokens": sum(usage.get("completion_tokens_details", {}).get("reasoning_tokens", 0)
                                    for usage in usages),
        }
    save(result_file, result)


if __name__ == "__main__":
    asyncio.run(main())
