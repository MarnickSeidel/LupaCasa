#!/usr/bin/env python3
"""
Evaluate the listing review agent on labeled cases (no database needed).

Cases live in listing_review/eval/cases.jsonl (synthetic, written from error
patterns seen in real data) and optionally listing_review/eval/real_cases.jsonl
(exported from your approve/reject decisions with export_review_labels.py; kept
out of git). Each case carries the listing, the context the tools would return,
and the expected label.

Metrics: "flagged" means verdict suspect or exclude.
- precision: of the listings it flagged, how many were really wrong
- recall:    of the really wrong listings, how many it flagged
- reason accuracy: on correctly flagged listings, how often the reason matches

Usage:
  python eval_listing_review.py                       # needs ANTHROPIC_API_KEY
  python eval_listing_review.py --model claude-sonnet-5-5 --out eval.json
  python eval_listing_review.py --min-recall 0.8 --min-precision 0.8   # CI gate
  python eval_listing_review.py --plumbing            # no API: checks the harness only
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from listing_review.agent import DEFAULT_MODEL, review_listing  # noqa: E402
from listing_review.signals import compute_signals  # noqa: E402

EVAL_DIR = ROOT / "listing_review" / "eval"


class FixtureBackend:
    def __init__(self, ctx):
        self.ctx = ctx

    def comparables(self):
        return self.ctx.get("comparables", [])

    def price_history(self):
        return self.ctx.get("price_history", [])

    def possible_duplicates(self):
        return self.ctx.get("duplicates", [])


class PlumbingClient:
    """Always answers ok. Only proves the harness runs; metrics are meaningless."""

    def __init__(self):
        self.messages = self

    def create(self, **_):
        block = SimpleNamespace(type="tool_use", id="t", name="submit_review", input={
            "verdict": "ok", "reason": "none", "evidence": "", "evidence_source": "listing_text",
            "explanation": "plumbing"})
        return SimpleNamespace(content=[block], usage=SimpleNamespace(input_tokens=0, output_tokens=0))


def load_cases() -> list[dict]:
    cases = []
    for name in ("cases.jsonl", "real_cases.jsonl"):
        path = EVAL_DIR / name
        if path.exists():
            cases += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return cases


def main() -> int:
    ap = argparse.ArgumentParser(description="Evaluate the listing review agent.")
    ap.add_argument("--model", default=os.environ.get("REVIEW_MODEL", DEFAULT_MODEL))
    ap.add_argument("--out", help="Write per-case results as JSON")
    ap.add_argument("--min-recall", type=float, default=0.0)
    ap.add_argument("--min-precision", type=float, default=0.0)
    ap.add_argument("--plumbing", action="store_true", help="Use a fake model (no API key)")
    args = ap.parse_args()

    if args.plumbing:
        client = PlumbingClient()
    else:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            print("ANTHROPIC_API_KEY not set (use --plumbing to test the harness).")
            return 2
        import anthropic

        client = anthropic.Anthropic()

    cases = load_cases()
    tp = fp = fn = tn = reason_hits = errors = 0
    tokens = {"input_tokens": 0, "output_tokens": 0}
    results = []
    for case in cases:
        listing, ctx, label = case["listing"], case["context"], case["label"]
        center = ctx.get("barrio_center")
        signals = compute_signals(
            listing,
            city_median_ppm2=ctx.get("city_median_ppm2"),
            barrio_center=tuple(center) if center else None,
            shared_coordinate_count=ctx.get("shared_coordinate_count", 1),
            duplicate_candidates=len(ctx.get("duplicates", [])),
        )
        try:
            run = review_listing(client, listing, signals, FixtureBackend(ctx),
                                 city_median_ppm2=ctx.get("city_median_ppm2"), model=args.model)
        except Exception as exc:  # one API error must not hide the other results
            errors += 1
            print(f"! {case['id']:<34} ERROR {type(exc).__name__}: {str(exc)[:160]}")
            results.append({"id": case["id"], "label": label, "error": str(exc)[:300]})
            continue
        for k in tokens:
            tokens[k] += run.usage.get(k, 0)
        res = run.result
        flagged = res.verdict != "ok"
        if flagged and label["flag"]:
            tp += 1
            reason_hits += res.reason == label["reason"]
        elif flagged:
            fp += 1
        elif label["flag"]:
            fn += 1
        else:
            tn += 1
        mark = "✓" if flagged == label["flag"] else "✗"
        print(f"{mark} {case['id']:<34} expected {('flag/' + label['reason']) if label['flag'] else 'ok':<30} "
              f"got {res.verdict}/{res.reason}  tools={','.join(run.tool_calls) or '-'}")
        results.append({"id": case["id"], "label": label, "verdict": res.verdict, "reason": res.reason,
                        "evidence": res.evidence, "notes": res.validation_notes, "tools": run.tool_calls})

    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    reason_acc = reason_hits / tp if tp else 0.0
    summary = {
        "model": args.model, "cases": len(cases), "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "precision": round(precision, 3), "recall": round(recall, 3),
        "reason_accuracy": round(reason_acc, 3), "errors": errors, **tokens, "plumbing": args.plumbing,
    }
    print("\nEVAL_SUMMARY " + " ".join(f"{k}={v}" for k, v in summary.items()))
    if args.out:
        Path(args.out).write_text(json.dumps({"summary": summary, "cases": results}, indent=1, ensure_ascii=False))
    if errors:
        print(f"{errors} case(s) failed with an API error; metrics cover the rest.")
        return 1
    if precision < args.min_precision or recall < args.min_recall:
        print(f"Below threshold (precision >= {args.min_precision}, recall >= {args.min_recall}).")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
