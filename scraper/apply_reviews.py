#!/usr/bin/env python3
"""
Approve or reject listing review proposals (see docs/LISTING_REVIEW.md).

  python apply_reviews.py list                 # pending proposals
  python apply_reviews.py approve 3f9a1c2b ... # accept proposals (id prefixes)
  python apply_reviews.py reject 3f9a1c2b ...
  python apply_reviews.py unexclude <external_id>

Approving accepts what the agent proposed:
- with an area correction: the areas are updated and price/m2 recomputed;
- otherwise: the listing is excluded from deals (hidden from opportunities and
  from comparable pools; not deleted).
Deal scores for the affected cities are then refreshed (skip with --no-refresh).
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

from psycopg2.extras import RealDictCursor  # noqa: E402

from db import connect, refresh_deals_after_scrape  # noqa: E402

PPM2_FOR = {
    "area_m2": "price_per_m2",
    "area_built_m2": "price_per_m2_built",
    "area_private_m2": "price_per_m2_private",
}


def _resolve(cur, prefix: str) -> dict | None:
    cur.execute(
        """
        SELECT r.*, l.title, l.url, l.price_cop, l.area_m2 AS cur_area_m2,
               l.area_built_m2 AS cur_area_built_m2
        FROM listing_reviews r JOIN listings l ON l.id = r.listing_id
        WHERE r.id::text LIKE %s
        """,
        (prefix + "%",),
    )
    rows = cur.fetchall()
    if len(rows) != 1:
        print(f"  {prefix}: {'no match' if not rows else 'ambiguous, use more characters'}")
        return None
    return rows[0]


def cmd_list(conn, status: str) -> None:
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """
            SELECT r.id::text, r.city, r.verdict, r.reason, r.evidence, r.explanation,
                   r.suggested_changes, r.created_at, l.title, l.url, l.price_cop, l.area_m2
            FROM listing_reviews r JOIN listings l ON l.id = r.listing_id
            WHERE r.status = %s ORDER BY r.city, r.created_at
            """,
            (status,),
        )
        rows = cur.fetchall()
    if not rows:
        print(f"No {status} reviews.")
        return
    for r in rows:
        print(f"{r['id'][:8]}  {r['city']}  {r['verdict'].upper()}  {r['reason']}")
        print(f"   {r['title'][:90]}  ({r['price_cop']:,} COP, {r['area_m2']} m2)")
        if r["evidence"]:
            print(f"   evidence: “{r['evidence'][:200]}”")
        print(f"   why: {r['explanation']}")
        if r["suggested_changes"]:
            print(f"   proposed fix: {r['suggested_changes']}")
        print(f"   {r['url']}\n")


def _apply_correction(cur, review: dict, changes: dict) -> str:
    changes = dict(changes)
    # area_m2 is the scored area; if it mirrored the wrong built area, fix it too.
    if (
        "area_built_m2" in changes
        and "area_m2" not in changes
        and review["cur_area_m2"] == review["cur_area_built_m2"]
    ):
        changes["area_m2"] = changes["area_built_m2"]
    sets, params = [], []
    for col, value in changes.items():
        sets += [f"{col} = %s", f"{PPM2_FOR[col]} = %s"]
        params += [value, float(review["price_cop"]) / float(value)]
    params.append(review["listing_id"])
    cur.execute(f"UPDATE listings SET {', '.join(sets)} WHERE id = %s", params)
    return "corrected " + ", ".join(f"{k}={v}" for k, v in changes.items())


def cmd_decide(conn, prefixes: list[str], approve: bool, by: str, refresh: bool) -> None:
    cities = set()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        for prefix in prefixes:
            review = _resolve(cur, prefix)
            if not review:
                continue
            if review["status"] != "pending":
                print(f"  {prefix}: already {review['status']}, skipped")
                continue
            action = "rejected"
            if approve:
                changes = review["suggested_changes"] or {}
                if changes:
                    action = _apply_correction(cur, review, changes)
                else:
                    cur.execute(
                        """
                        UPDATE listings
                        SET excluded_from_deals = true, is_deal = false, deal_score = NULL
                        WHERE id = %s
                        """,
                        (review["listing_id"],),
                    )
                    action = "excluded from deals"
                cities.add(review["city"])
            cur.execute(
                """
                UPDATE listing_reviews
                SET status = %s, decided_at = now(), decided_by = %s
                WHERE id = %s
                """,
                ("approved" if approve else "rejected", by, review["id"]),
            )
            print(f"  {str(review['id'])[:8]} {review['title'][:60]}: {action}")
    conn.commit()
    if refresh and cities:
        for city in sorted(c for c in cities if c):
            print(f"Refreshing deal scores for {city}…", flush=True)
            refresh_deals_after_scrape(conn, city=city)


def cmd_unexclude(conn, external_id: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE listings SET excluded_from_deals = false WHERE external_id = %s",
            (external_id,),
        )
        n = cur.rowcount
    conn.commit()
    print(f"Un-excluded {n} listing(s). Run refresh_derived_data.py to score it again.")


def main() -> int:
    ap = argparse.ArgumentParser(description="Approve or reject listing review proposals.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_list = sub.add_parser("list")
    p_list.add_argument("--status", default="pending")
    for name in ("approve", "reject"):
        p = sub.add_parser(name)
        p.add_argument("ids", nargs="+", help="Review id prefixes (8 chars is enough)")
        p.add_argument("--by", default=os.environ.get("GITHUB_ACTOR") or getpass.getuser())
        p.add_argument("--no-refresh", action="store_true")
    p_un = sub.add_parser("unexclude")
    p_un.add_argument("external_id")
    args = ap.parse_args()

    conn = connect()
    try:
        if args.cmd == "list":
            cmd_list(conn, args.status)
        elif args.cmd in ("approve", "reject"):
            cmd_decide(conn, args.ids, args.cmd == "approve", args.by, not args.no_refresh)
        else:
            cmd_unexclude(conn, args.external_id)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
