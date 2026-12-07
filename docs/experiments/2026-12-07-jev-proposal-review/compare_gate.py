"""Replay the ordinary review on cases accepted by the frozen Luna gate."""
import argparse
import asyncio
import json
import math
import statistics
import time
from pathlib import Path

import httpx
from dotenv import dotenv_values

from run import HERE, ROOT, errors, save

SOURCE = HERE / "openai-expanded"
OUTPUT = HERE / "openai-gate-comparison"


def read_rows(path):
    if path.exists():
        return [json.loads(line) for line in path.read_text().splitlines()]
    return []


def successful(rows, arm):
    return {row["id"]: row for row in rows if row["arm"] == arm and row["status"] == 200}


def review_request(case, decisions, template):
    state = json.loads(decisions[case["id"]]["request"]["input"])
    state["исходный черновик"] = state.pop("черновик")
    assert state["исходный черновик"] == case["actual"]
    return template | {"input": "Ответ в JSON.\n" + json.dumps(state, ensure_ascii=False)}


async def collect(requests, log):
    previous = successful(read_rows(log), "B")
    key = dotenv_values(ROOT / ".env")["OPEN_AI_API_KEY"]
    limit = asyncio.Semaphore(3)
    async with httpx.AsyncClient(base_url="https://api.openai.com/v1", timeout=70,
                                 headers={"Authorization": f"Bearer {key}"}) as client:
        async def submit(case_id, body):
            if case_id in previous:
                assert previous[case_id]["request"] == body
                return
            async with limit:
                started = time.monotonic()
                row = {"id": case_id, "arm": "B", "request": body}
                try:
                    response = await client.post("/responses", json=body)
                    row["status"] = response.status_code
                    row["response"] = json.loads(response.text.replace(key, "[redacted]"))
                except (httpx.HTTPError, ValueError) as exc:
                    row.update(status=0, response={"error": type(exc).__name__})
                row["seconds"] = round(time.monotonic() - started, 3)
                with log.open("a", encoding="utf-8") as file:
                    file.write(json.dumps(row, ensure_ascii=False) + "\n")
                print(case_id, row["status"], row["seconds"], flush=True)

        await asyncio.gather(*(submit(case_id, body) for case_id, body in requests.items()))


def read_review(row, expected):
    response = row["response"]
    if response["status"] != "completed":
        raise ValueError(f'Incomplete review for {row["id"]}')
    content = next(part["text"] for msg in response["output"] if msg["type"] == "message"
                   for part in msg["content"] if part["type"] == "output_text")
    candidate = json.loads(content)
    return candidate, errors(candidate, expected)


def summarize(cases, decisions, prior, extra, destination):
    details = []
    time_samples = {"with_gate": [], "always_review": []}
    for case in cases:
        case_id = case["id"]
        routed = case_id in prior
        review = (prior if routed else extra)[case_id]
        initial = errors(case["actual"], case["expected"])
        if review.get("fallback"):
            candidate, residual = case["actual"], initial
        else:
            candidate, residual = read_review(review, case["expected"])
        time_samples["with_gate"].append(decisions[case_id]["seconds"] + (review["seconds"] if routed else 0))
        time_samples["always_review"].append(review["seconds"])
        details.append(dict(id=case_id, routed=routed, initial_errors=initial, review_errors=residual,
                            candidate=candidate, review_seconds=review["seconds"],
                            review_fallback=review.get("fallback", False),
                            errors_with_gate=residual if routed else initial))

    def tokens(rows):
        return {key: sum(row["response"]["usage"][key] for row in rows)
                for key in ("input_tokens", "output_tokens")}

    summary = {
        "cases": len(cases),
        "correct_initial": sum(not row["initial_errors"] for row in details),
        "correct_with_gate": sum(not row["errors_with_gate"] for row in details),
        "correct_always_review": sum(not row["review_errors"] for row in details),
        "skipped_corrected": [r["id"] for r in details if not r["routed"] and r["initial_errors"] and not r["review_errors"]],
        "skipped_spoiled": [r["id"] for r in details if not r["routed"] and not r["initial_errors"] and r["review_errors"]],
        "sol_calls_with_gate": len(prior),
        "sol_calls_always_review": len(prior) + len(extra),
        "luna_calls_with_gate": len(decisions),
        "tokens": {"luna": tokens(decisions.values()), "sol_with_gate": tokens(prior.values()),
                   "sol_always": tokens([*prior.values(), *extra.values()]), "sol_extra": tokens(extra.values())},
        "seconds": {key: {"p50": round(statistics.median(values), 3),
                          "p95": sorted(values)[math.ceil(.95 * len(values)) - 1]}
                    for key, values in time_samples.items()},
    }
    save(destination / "scored.json", details)
    save(destination / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--score-only", action="store_true")
    args = parser.parse_args()
    cases = json.loads((SOURCE / "corpus.json").read_text())
    gate = json.loads((SOURCE / "gate.json").read_text())
    rows = read_rows(SOURCE / "attempts.jsonl")
    decisions = successful(rows, "decision")
    prior = successful(rows, "B")
    template = next(iter(prior.values()))["request"]
    all_requests = {case["id"]: review_request(case, decisions, template) for case in cases}
    for case_id, previous in prior.items():
        assert all_requests[case_id] == previous["request"], case_id
    routed = {case_id for case_id, scores in gate["scores"].items() if min(scores.values()) < gate["threshold"]}
    assert routed == set(prior)
    extra_requests = {case_id: request for case_id, request in all_requests.items() if case_id not in routed}
    OUTPUT.mkdir(exist_ok=True)
    save(OUTPUT / "requests.json", extra_requests)
    log = OUTPUT / "attempts.jsonl"
    if not args.score_only:
        asyncio.run(collect(extra_requests, log))
    extra = successful(read_rows(log), "B")
    if set(extra) != set(extra_requests):
        raise SystemExit(f"Completed {len(extra)} of {len(extra_requests)} extra reviews")
    summarize(cases, decisions, prior, extra, OUTPUT)


if __name__ == "__main__":
    main()
