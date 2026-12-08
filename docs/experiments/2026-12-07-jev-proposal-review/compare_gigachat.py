"""Repeat the 36-case review with a model from the official GigaChat API."""
import argparse
import asyncio
import json
import re
import ssl
import time
from uuid import uuid4

import httpx
from dotenv import dotenv_values

from compare_gate import SOURCE, read_rows, review_request, successful, summarize
from run import HERE, ROOT, errors, save

OUTPUT = HERE / "gigachat-gate-comparison"


def parse_candidate(content, expected):
    candidate = json.loads(re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", content))
    errors(candidate, expected)
    return candidate


async def run(model, probe):
    cases = json.loads((SOURCE / "corpus.json").read_text())
    source = read_rows(SOURCE / "attempts.jsonl")
    decisions = successful(source, "decision")
    prior = successful(source, "B")
    routed = set(prior)
    template = next(iter(prior.values()))["request"]
    original = {case["id"]: review_request(case, decisions, template) for case in cases}
    assert all(original[case_id] == row["request"] for case_id, row in prior.items())
    if probe:
        cases = [next(case for case in cases if case["id"] == "platon")]
    elif model not in {"GigaChat-3-Ultra", "GigaChat-3-Pro", "GigaChat-3-Lightning", "GigaChat-2-Max"}:
        raise SystemExit("Use --probe for an unlisted model.")
    output = OUTPUT / (model + ("-probe" if probe else ""))
    output.mkdir(parents=True, exist_ok=True)
    log = output / "attempts.jsonl"
    cached = {}
    for row in read_rows(log):
        if row["status"] == 200:
            cached[row["id"], row["request"]["max_tokens"]] = row
    if all((case["id"], 2000) in cached and
           (cached[case["id"], 2000].get("candidate") is not None or (case["id"], 8192) in cached)
           for case in cases):
        if not probe:
            score(cases, decisions, routed, output, cached)
        return
    config = dotenv_values(ROOT / ".env")
    key = config["GIGACHAT_API_KEY"].removeprefix("Basic ").strip()
    tls = ssl.create_default_context()
    tls.load_verify_locations(ROOT / "deploy/certs/russian_trusted_root_ca.pem")
    async with httpx.AsyncClient(timeout=90, verify=tls) as client:
        auth = await client.post("https://ngw.devices.sberbank.ru:9443/api/v2/oauth",
                                 headers={"Accept": "application/json", "RqUID": str(uuid4()),
                                          "Authorization": "Basic " + key},
                                 data={"scope": "GIGACHAT_API_PERS"})
        auth.raise_for_status()
        token = auth.json()["access_token"]
        headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
        semaphore = asyncio.Semaphore(1)

        async def submit(case, limit):
            case_id = case["id"]
            body = original[case_id]
            request = {"model": model, "messages": [
                {"role": "system", "content": body["instructions"]},
                {"role": "user", "content": body["input"]}],
                "temperature": 0.01, "max_tokens": limit}
            if (case_id, limit) in cached:
                assert cached[case_id, limit]["request"] == request
                return cached[case_id, limit]
            async with semaphore:
                started = time.monotonic()
                row = {"id": case_id, "request": request}
                try:
                    response = await client.post("https://api.giga.chat/v1/chat/completions",
                                                 headers=headers, json=request)
                    row["status"] = response.status_code
                    if response.status_code == 429:
                        row["retry_after"] = response.headers.get("Retry-After")
                    raw = json.loads(response.text.replace(token, "[redacted]").replace(key, "[redacted]"))
                    if response.is_success:
                        choice = raw["choices"][0]
                        message = choice["message"]
                        row["response"] = {"model": raw.get("model"), "usage": raw["usage"],
                                           "finish_reason": choice["finish_reason"], "content": message.get("content"),
                                           "reasoning_observed": bool(message.get("reasoning_content") or message.get("reasoning"))}
                        if choice["finish_reason"] == "stop":
                            try:
                                row["candidate"] = parse_candidate(message["content"], case["expected"])
                            except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
                                row["parse_error"] = True
                    else:
                        row["response"] = {k: raw[k] for k in ("code", "message", "error") if k in raw}
                except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
                    row.update(status=0, response={"error": type(exc).__name__})
                row["seconds"] = round(time.monotonic() - started, 3)
                with log.open("a", encoding="utf-8") as file:
                    file.write(json.dumps(row, ensure_ascii=False) + "\n")
                if row["status"] == 200:
                    cached[case_id, limit] = row
                print(model, case_id, row["status"], row["seconds"],
                      row["response"].get("finish_reason", row["response"]), flush=True)
                return row

        async def request_with_backoff(case, limit):
            for delay in (1, 3, 8, None):
                row = await submit(case, limit)
                if row["status"] not in {0, 429, 500, 502, 503, 504} or delay is None:
                    return row
                retry_after = row.get("retry_after") or ""
                await asyncio.sleep(min(60, max(delay, int(retry_after))) if retry_after.isdecimal() else delay)

        async def review(case):
            row = await request_with_backoff(case, 2000)
            if row["status"] == 200 and "candidate" not in row:
                await request_with_backoff(case, 8192)
            return row

        first = await (submit(cases[0], 2000) if probe else review(cases[0]))
        if probe:
            return
        if first["status"] != 200:
            raise SystemExit(f"{model} first request returned {first['status']}")
        for case in cases[1:]:
            await review(case)
    score(cases, decisions, routed, output, cached)


def score(cases, decisions, routed, output, cached):
    normalized = {}
    models = set()
    retries = []
    rejected = []
    for case in cases:
        case_id = case["id"]
        attempts = [cached.get((case_id, 2000)), cached.get((case_id, 8192))]
        attempts = [row for row in attempts if row]
        if not attempts:
            raise SystemExit(f"Retry missing API case {case_id}")
        finale = attempts[-1]
        models.update(row["response"]["model"] for row in attempts)
        if len(attempts) > 1:
            retries.append(case_id)
        if "candidate" not in finale:
            rejected.append(case_id)
        normalized[case_id] = {"id": case_id, "fallback": "candidate" not in finale,
                               "seconds": round(sum(row["seconds"] for row in attempts), 3),
                               "response": {
                                   "status": "completed",
                                   "output": [{"type": "message", "content": [{"type": "output_text",
                                               "text": json.dumps(finale.get("candidate"), ensure_ascii=False)}]}],
                                   "usage": {out: sum(row["response"]["usage"][input_key] for row in attempts)
                                             for out, input_key in (("input_tokens", "prompt_tokens"),
                                                                    ("output_tokens", "completion_tokens"))},
                               }}
    summarize(cases, decisions, {k: v for k, v in normalized.items() if k in routed},
              {k: v for k, v in normalized.items() if k not in routed}, output)
    summary = json.loads((output / "summary.json").read_text())
    summary.update(returned_models=sorted(models), retries=retries, fallback_to_original=rejected)
    for key in ("sol_calls_with_gate", "sol_calls_always_review"):
        summary[key.replace("sol_", "gigachat_")] = summary.pop(key)
    for key in ("sol_with_gate", "sol_always", "sol_extra"):
        summary["tokens"][key.replace("sol_", "gigachat_")] = summary["tokens"].pop(key)
    save(output / "summary.json", summary)

def measure_json_extraction(model):
    """Check how often a syntactically valid JSON draft was followed by prose."""
    output = OUTPUT / model
    cases = json.loads((SOURCE / "corpus.json").read_text())
    details = json.loads((output / "scored.json").read_text())
    routed = {row["id"] for row in details if row["routed"]}
    attempts = read_rows(output / "attempts.jsonl")
    manual = {}
    wrapped_cases = []
    for case in cases:
        candidates = [row for row in attempts if row["id"] == case["id"] and row["status"] == 200]
        seen_limits = {}
        for row in candidates:
            seen_limits.setdefault(row["request"]["max_tokens"], row)
        for row in seen_limits.values():
            if row["response"]["finish_reason"] != "stop":
                continue
            content = (row["response"]["content"] or "").strip()
            if "candidate" in row:
                manual[case["id"]] = row["candidate"]
                break
            try:
                match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", content, re.DOTALL)
                if match:
                    candidate = json.loads(match[1])
                else:
                    candidate, _ = json.JSONDecoder().raw_decode(content)
                errors(candidate, case["expected"])
            except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
                continue
            manual[case["id"]] = candidate
            wrapped_cases.append(case["id"])
            break

    results = []
    for case in cases:
        candidate = manual.get(case["id"], case["actual"])
        results.append({"id": case["id"], "routed": case["id"] in routed,
                        "usable": case["id"] in manual,
                        "initial_errors": errors(case["actual"], case["expected"]),
                        "review_errors": errors(candidate, case["expected"])})
    save(output / "json-extraction.json", {
        "usable_outputs": len(manual), "recovered_from_surrounding_text": wrapped_cases,
        "correct_with_gate": sum(not (r["review_errors"] if r["routed"] else r["initial_errors"]) for r in results),
        "correct_always_review": sum(not r["review_errors"] for r in results),
        "results": results,
    })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", nargs="+")
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--measure-json-extraction", action="store_true")
    args = parser.parse_args()
    for model in args.models:
        if args.measure_json_extraction:
            measure_json_extraction(model)
        else:
            asyncio.run(run(model, args.probe))
