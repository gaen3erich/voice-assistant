"""Generate mode-blind review data and first-attempt pair statistics offline."""
import argparse
import hashlib
import json
import math
import re
import statistics
from collections import Counter
from pathlib import Path


def tokens(text):
    return re.findall(r"\d+(?:[.,]\d+)?|[^\W\d_]+", text.lower().replace("ё", "е"))


def distance(a, b):
    row = list(range(len(b) + 1))
    for index, left in enumerate(a, 1):
        next_row = [index]
        for j, right in enumerate(b, 1):
            next_row.append(min(row[j] + 1, next_row[-1] + 1, row[j - 1] + (left != right)))
        row = next_row
    return row[-1]


def review_id(case, text):
    return hashlib.sha256(f"{case}\0{text}".encode()).hexdigest()[:12]


def transcript(row):
    payload = row.get("payload")
    return payload.get("text", "").strip() if isinstance(payload, dict) else ""


def timing(rows, duration, key):
    valid = []
    previous_start = -1
    for row in rows:
        start, end = row.get("start"), row.get("end")
        valid.append(isinstance(row.get(key), str) and all(
            isinstance(value, (float, int)) and math.isfinite(value) for value in (start, end)
        ) and 0 <= start <= end <= duration + .025 and previous_start <= start)
        if isinstance(start, (int, float)):
            previous_start = start
    return {"count": len(rows), "invalid": len(rows) - sum(valid)}


def measure(row, sample):
    payload = row["payload"]
    text = transcript(row)
    ref = tokens(sample["reference"])
    segments = payload.get("segments") or []
    words = payload.get("words") or []
    joined = " ".join(segment.get("text", "") for segment in segments)
    st, tt = tokens(joined), tokens(text)
    word_text = " ".join(word.get("word", "") for word in words)
    return {
        "elapsed_sec": row["elapsed_sec"],
        "response_bytes": row["response_bytes"],
        "transcript": text,
        "review_id": review_id(sample["case_id"], text),
        "raw_reference_exact": text == sample["reference"],
        "reference_tokens": len(ref),
        "edits": distance(ref, tt),
        "segments": timing(segments, sample["duration_sec"], "text"),
        "words": timing(words, sample["duration_sec"], "word"),
        "segment_words": sum(len(segment.get("words") or []) for segment in segments),
        "segment_match": st == tt,
        "segment_text": joined,
        "strict_segment_prefix_missing_tail": bool(st) and len(st) < len(tt) and st == tt[:len(st)],
        "word_text_match": bool(words) and tokens(word_text) == tt,
    }


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def summarize(pairs, modes):
    summary = {"pairs": len(pairs)}
    for mode in modes:
        rows = [pair[mode] for pair in pairs]
        times = sorted(row["elapsed_sec"] for row in rows)
        summary[mode] = {
            "raw_reference_exact": sum(row["raw_reference_exact"] for row in rows),
            "normalized_reference_exact": sum(row["edits"] == 0 for row in rows),
            "edits": sum(row["edits"] for row in rows),
            "reference_tokens": sum(row["reference_tokens"] for row in rows),
            "median_sec": statistics.median(times),
            "p95_sec": times[math.ceil(0.95 * len(times)) - 1],
            "median_response_bytes": statistics.median(row["response_bytes"] for row in rows),
            "with_words": sum(row["words"]["count"] > 0 for row in rows),
            "with_segments": sum(row["segments"]["count"] > 0 for row in rows),
            "word_intervals": sum(row["words"]["count"] for row in rows),
            "invalid_word_intervals": sum(row["words"]["invalid"] for row in rows),
            "invalid_segment_intervals": sum(row["segments"]["invalid"] for row in rows),
            "segment_words": sum(row["segment_words"] for row in rows),
            "segment_mismatches": sum(not row["segment_match"] for row in rows),
            "strict_segment_prefix_missing_tail": sum(row["strict_segment_prefix_missing_tail"] for row in rows),
            "word_text_matches": sum(row["word_text_match"] for row in rows),
        }
    b, w = modes
    summary.update({
        "raw_text_identical": sum(p[b]["transcript"] == p[w]["transcript"] for p in pairs),
        "normalized_text_identical": sum(tokens(p[b]["transcript"]) == tokens(p[w]["transcript"]) for p in pairs),
        "words_fewer_edits": sum(p[w]["edits"] < p[b]["edits"] for p in pairs),
        "words_more_edits": sum(p[w]["edits"] > p[b]["edits"] for p in pairs),
        "median_paired_latency_delta_sec": round(statistics.median(
            p[w]["elapsed_sec"] - p[b]["elapsed_sec"] for p in pairs), 4),
    })
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--blind-only", action="store_true")
    args = parser.parse_args()
    directory = args.directory
    corpus = json.loads((directory / "corpus.json").read_text())
    rows = [json.loads(line) for line in (directory / "attempts.jsonl").read_text().splitlines()]
    first = {(row["id"], row["mode"]): row for row in rows if row["attempt"] == 1}
    modes = ("baseline", "words")
    blind = {}
    pairs = []
    recovered = []
    successful = {(row["id"], row["mode"]): row for row in rows if transcript(row)}
    for sample in corpus:
        attempt = [first.get((sample["id"], mode), {}) for mode in modes]
        final = [successful.get((sample["id"], mode), {}) for mode in modes]
        for row in final:
            text = transcript(row)
            if text:
                blind[review_id(sample["case_id"], text)] = {
                    "case": sample["case_id"], "reference": sample["reference"], "transcript": text}
        if all(transcript(row) for row in attempt):
            pairs.append({"id": sample["id"], "profile": sample["profile"], "case": sample["case_id"],
                          **{mode: measure(row, sample) for mode, row in zip(modes, attempt)}})
        elif all(transcript(row) for row in final):
            recovered.append({
                "id": sample["id"], "profile": sample["profile"], "case": sample["case_id"],
                **{mode: {"attempt": row["attempt"], **measure(row, sample)}
                   for mode, row in zip(modes, final)},
            })
    write_json(directory / "blind-review.json", {
        key: blind[key] for key in sorted(blind, key=lambda x: (blind[x]["case"], x))})
    if args.blind_only or not pairs:
        return
    labels_file = directory / "semantic-review.json"
    semantic = {}
    if labels_file.exists():
        fields = json.loads((Path(__file__).parent / "semantic-fields.json").read_text())
        labels = json.loads(labels_file.read_text())
        if set(labels) != set(blind):
            raise SystemExit("Semantic review must cover exactly the blinded transcripts")
        for mode in modes:
            counts = Counter()
            by_field = {}
            for pair in pairs:
                reading = labels[pair[mode]["review_id"]]
                exceptions = reading.get("exceptions", {})
                flags = fields[pair["case"]]
                if not set(exceptions) <= set(flags):
                    raise SystemExit(f"Unknown semantic fields for {pair['case']}")
                scores = {flag: exceptions.get(flag, "correct") for flag in flags}
                pair[mode]["semantic_fields"] = scores
                counts.update(scores.values())
                for flag, score in scores.items():
                    by_field.setdefault(flag, Counter())[score] += 1
            semantic[mode] = {"all_fields": dict(counts), "by_field": by_field}
    write_json(directory / "pairs.json", pairs)
    write_json(directory / "recovered-pairs.json", recovered)
    write_json(directory / "summary.json", {
        "planned_pairs": len(corpus),
        "attempt_outcomes": dict(Counter(f"{r['attempt']}:{r.get('status') or r.get('error')}" for r in rows)),
        "overall": summarize(pairs, modes),
        "semantic": semantic,
        "by_profile": {
            profile: summarize([p for p in pairs if p["profile"] == profile], modes)
            for profile in sorted({p["profile"] for p in pairs})
        },
    })


if __name__ == "__main__":
    main()
