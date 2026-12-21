#!/usr/bin/env python3
"""
LLM review of the top-scored listings per city (see docs/LISTING_REVIEW.md).

For each city, takes the top N listings by deal score that haven't been reviewed
in their current version, runs the deterministic checks, then the review agent.
Proposals (suspect / exclude, area corrections) are stored in listing_reviews as
`pending`. Nothing is hidden or changed until a human approves with
apply_reviews.py.

Usage:
  python review_top_listings.py                    # top 10 per city
  python review_top_listings.py --city Pereira --per-city 5
  python review_top_listings.py --dry-run          # don't store anything
  python review_top_listings.py --force            # re-review unchanged listings

Needs DATABASE_URL and ANTHROPIC_API_KEY. Without the API key it prints
REVIEW_SKIPPED and exits 0, so the monthly pipeline never fails on it.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

from db import connect  # noqa: E402
from listing_review import data  # noqa: E402
from listing_review.agent import DEFAULT_MODEL, review_listing  # noqa: E402
from listing_review.signals import compute_signals  # noqa: E402


class DbBackend:
    def __init__(self, conn, listing):
        self.conn, self.listing = conn, listing

    def comparables(self):
        return data.comparables(self.conn, self.listing)

    def price_history(self):
        return data.price_history(self.conn, self.listing["id"])

    def possible_duplicates(self):
        return data.possible_duplicates(self.conn, self.listing)


def signals_for(conn, listing, median_cache):
    key = (listing["city"], listing.get("property_type"))
    if key not in median_cache:
        median_cache[key] = data.city_median_ppm2(conn, *key)
    median = median_cache[key]
    sig = compute_signals(
        listing,
        city_median_ppm2=median,
        barrio_center=data.barrio_center(conn, listing["city"], listing.get("neighborhood")),
        shared_coordinate_count=data.shared_coordinate_count(
            conn, listing["city"], listing.get("latitude"), listing.get("longitude")
        ),
        duplicate_candidates=len(data.possible_duplicates(conn, listing)),
    )
    return sig, median


def write_report(path: Path | None, rows: list[dict], usage: Counter, model: str, skipped: int) -> str:
    verdicts = Counter(r["verdict"] for r in rows)
    by_city: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        by_city[r["city"]][r["verdict"]] += 1
    lines = [
        "## Listing review (LLM)",
        f"Reviewed **{len(rows)}** listings with `{model}` "
        f"({verdicts['ok']} ok, {verdicts['suspect']} suspect, {verdicts['exclude']} exclude); "
        f"{skipped} skipped as already reviewed. "
        f"Tokens: {usage['input_tokens']:,} in / {usage['output_tokens']:,} out.",
        "",
    ]
    if by_city:
        lines += ["| City | ok | suspect | exclude |", "|---|---|---|---|"]
        for city in sorted(by_city):
            c = by_city[city]
            lines.append(f"| {city} | {c['ok']} | {c['suspect']} | {c['exclude']} |")
        lines.append("")
    flagged = [r for r in rows if r["verdict"] != "ok"]
    if flagged:
        lines += ["**Waiting for approval** (`python apply_reviews.py list`):", ""]
        for r in flagged:
            change = f" → {r['changes']}" if r["changes"] else ""
            ev = (r["evidence"] or "").replace("\n", " ")[:120]
            lines.append(
                f"- `{r['review_id'][:8]}` {r['city']} · **{r['verdict']}** · {r['reason']}{change} · "
                f"{r['title'][:60]} · “{ev}”"
            )
    text = "\n".join(lines) + "\n"
    if path:
        path.write_text(text, encoding="utf-8")
    return text


def main() -> int:
    ap = argparse.ArgumentParser(description="LLM review of top-scored listings per city.")
    ap.add_argument("--per-city", type=int, default=10)
    ap.add_argument("--city", help="Only this city (ILIKE match)")
    ap.add_argument("--max-listings", type=int, default=250, help="Hard cap per run (cost guard)")
    ap.add_argument("--model", default=os.environ.get("REVIEW_MODEL", DEFAULT_MODEL))
    ap.add_argument("--dry-run", action="store_true", help="Run the agent but store nothing")
    ap.add_argument("--force", action="store_true", help="Also re-review unchanged listings")
    ap.add_argument("--report", help="Write a markdown report to this path")
    args = ap.parse_args()

    if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        print("REVIEW_SKIPPED reason=ANTHROPIC_API_KEY not set", flush=True)
        return 0

    import anthropic

    client = anthropic.Anthropic()
    conn = connect()
    run_id = os.environ.get("GITHUB_RUN_ID") or time.strftime("local-%Y%m%d-%H%M%S")
    candidates = data.select_candidates(conn, per_city=args.per_city, city=args.city, force=args.force)
    total_ranked = len(candidates)
    skipped = 0
    if not args.force:
        top_all = data.select_candidates(conn, per_city=args.per_city, city=args.city, force=True)
        skipped = len(top_all) - total_ranked
    candidates = candidates[: args.max_listings]
    print(f"Reviewing {len(candidates)} listings (model {args.model}, run {run_id}).", flush=True)

    usage: Counter = Counter()
    rows: list[dict] = []
    medians: dict = {}
    failures = 0
    for cand in candidates:
        listing = data.load_listing(conn, cand["id"])
        try:
            sig, median = signals_for(conn, listing, medians)
            run = review_listing(
                client, listing, sig, DbBackend(conn, listing),
                city_median_ppm2=median, model=args.model,
            )
        except Exception as exc:  # one bad listing or API hiccup must not stop the run
            failures += 1
            print(f"  ! {listing['external_id']}: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
            conn.rollback()
            continue
        usage.update(run.usage)
        res = run.result
        review_id = "dry-run"
        if not args.dry_run:
            review_id = data.save_review(
                conn, listing, res, signals=sig, model=args.model, run_id=run_id, usage=run.usage
            )
        rows.append({
            "review_id": review_id, "city": listing["city"], "title": listing.get("title") or "",
            "verdict": res.verdict, "reason": res.reason, "evidence": res.evidence,
            "changes": res.suggested_changes,
        })
        tools = ",".join(run.tool_calls) or "-"
        print(
            f"  {listing['city']:<14} #{cand['rank']:<2} {res.verdict:<8} {res.reason:<22} "
            f"tools={tools} {listing['external_id']}",
            flush=True,
        )

    report = write_report(
        Path(args.report) if args.report else None, rows, usage, args.model, skipped=skipped,
    )
    print(report)
    verdicts = Counter(r["verdict"] for r in rows)
    print(
        f"REVIEW_SUMMARY reviewed={len(rows)} ok={verdicts['ok']} suspect={verdicts['suspect']} "
        f"exclude={verdicts['exclude']} failed={failures} capped={max(0, total_ranked - len(candidates))} "
        f"input_tokens={usage['input_tokens']} output_tokens={usage['output_tokens']}",
        flush=True,
    )
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
