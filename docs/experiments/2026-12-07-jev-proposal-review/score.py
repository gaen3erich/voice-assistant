"""Summarize a completed run without calling OpenAI."""
import json
import math
import statistics
import sys
from collections import Counter
from pathlib import Path

from run import AXES, errors, normalize, save


def evaluate(directory):
    corpus = json.loads((directory / "corpus.json").read_text())
    gate = json.loads((directory / "gate.json").read_text())
    attempts = [json.loads(line) for line in (directory / "attempts.jsonl").read_text().splitlines()]
    responses = {(r["id"], r["arm"]): r for r in attempts if r["status"] == 200}
    details = []
    for case in corpus:
        scores = gate["scores"][case["id"]]
        flags = [axis for axis, p in scores.items() if p < gate["threshold"]]
        initial = None if case["id"].startswith("sever_ambiguous/") else errors(case["actual"], case["expected"])
        row = dict(id=case["id"], split=case["split"], source=case["source"], scores=scores,
                   flagged=flags, routed=bool(flags) or len(scores) != len(AXES), initial=initial, reviews={})
        for arm in "ABC":
            result = responses.get((case["id"], arm))
            if not result:
                continue
            response = result["response"]
            try:
                content = next(part["text"] for message in response["output"] if message["type"] == "message"
                               for part in message["content"] if part["type"] == "output_text")
                candidate = json.loads(content)
                defects = errors(candidate, case["expected"])
            except (KeyError, TypeError, ValueError, StopIteration, ArithmeticError):
                row["reviews"][arm] = {"status": "invalid", "seconds": result["seconds"]}
                continue
            row["reviews"][arm] = {"status": "ok", "errors": defects, "candidate": candidate,
                                  "seconds": result["seconds"]}
        details.append(row)
    summary = {"threshold": gate["threshold"], "calibration": gate["calibration"],
               "splits": dict(Counter(r["split"] for r in details)),
               "api_attempts": dict(Counter(f"{a['arm']}:{a['status']}" for a in attempts)), "groups": {}}
    holdout = [r for r in details if r["split"] == "holdout"]
    for name in ["all", "archive", "control", "mutation", "extractor"]:
        group = [r for r in holdout if name == "all" or r["source"] == name]
        stats = {"n": len(group), "initial_errors": sum(bool(r["initial"]) for r in group),
                 "routed": sum(r["routed"] for r in group),
                 "missed": sum(not r["routed"] and bool(r["initial"]) for r in group),
                 "false_alarms": sum(r["routed"] and not r["initial"] for r in group)}
        for arm in "ABC":
            reviewed = [(r, r["reviews"].get(arm)) for r in group if r["routed"]]
            valid = [(r, v) for r, v in reviewed if v and v["status"] == "ok"]
            stats[arm] = {"valid": len(valid), "corrected": sum(bool(r["initial"]) and not v["errors"] for r,v in valid),
                          "spoiled": sum(not r["initial"] and bool(v["errors"]) for r,v in valid),
                          "incorrect": sum(bool(v["errors"]) for _,v in valid),
                          "ambiguous": sum(v["candidate"].get("decision") == "ambiguous" for _,v in valid),
                          "median_seconds": statistics.median(v["seconds"] for _,v in valid) if valid else None}
        summary["groups"][name] = stats
    summary["flow"] = {}
    for arm in "ABC":
        times = []
        correct = 0
        for row in holdout:
            case_id = row["id"]
            decision = responses.get((case_id, "decision"))
            review = row["reviews"].get(arm)
            if decision and (not row["routed"] or review):
                times.append(decision["seconds"] + (review["seconds"] if review else 0))
            if row["routed"]:
                correct += bool(review and review["status"] == "ok" and not review["errors"])
            else:
                correct += not row["initial"]
        times.sort()
        summary["flow"][arm] = {
            "correct": correct, "measured": len(times),
            "p50_seconds": statistics.median(times) if times else None,
            "p95_seconds": times[math.ceil(0.95 * len(times)) - 1] if times else None,
        }
    if all("catalog_skus" in case for case in corpus):
        by_id = {case["id"]: case for case in corpus}
        sensitivity = {}
        for arm in "ABC":
            accepted = []
            for row in holdout:
                review = row["reviews"].get(arm)
                if not review or review["errors"] != ["recipient_accurate"]:
                    continue
                actual = review["candidate"]["recipient"] or ""
                expected = by_id[row["id"]]["expected"]["recipient"] or ""
                if normalize(actual) == "компания" + normalize(expected):
                    accepted.append(row["id"])
            sensitivity[arm] = {"accepted_company_prefix": accepted,
                                "correct": summary["flow"][arm]["correct"] + len(accepted)}
        summary["recipient_prefix_sensitivity"] = sensitivity
    summary["axes"] = {axis: dict(Counter(
        f'gold_{axis in r["initial"]}:flag_{axis in r["flagged"]}' for r in holdout
    )) for axis in AXES}
    summary["usage"] = {}
    for arm in ("decision", "A", "B", "C"):
        good = [r for r in responses.values() if r["arm"] == arm]
        if good:
            summary["usage"][arm] = {
                "models": sorted({r["response"].get("model", "unknown") for r in good}),
                "input_tokens": sum(r["response"].get("usage", {}).get("input_tokens", 0) for r in good),
                "output_tokens": sum(r["response"].get("usage", {}).get("output_tokens", 0) for r in good),
                "median_sec": statistics.median(r["seconds"] for r in good),
            }
    save(directory / "scored.json", details)
    save(directory / "summary.json", summary)


if __name__ == "__main__":
    evaluate(Path(sys.argv[1]))
