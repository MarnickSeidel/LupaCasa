#!/usr/bin/env python3
"""
Turn your approve/reject decisions into evaluation cases.

Approved reviews become "should flag" cases with the agent's reason; rejected
reviews become "should be ok" cases. The listing is taken from the snapshot the
agent saw; comparables and duplicates are re-queried now (close enough).

Writes listing_review/eval/real_cases.jsonl, which is git-ignored: it contains
real listing text, and the repo is public.

Usage:
  python export_review_labels.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

from psycopg2.extras import RealDictCursor  # noqa: E402

from db import connect  # noqa: E402
from listing_review import data  # noqa: E402

OUT = ROOT / "listing_review" / "eval" / "real_cases.jsonl"


def main() -> int:
    conn = connect()
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """
            SELECT id::text, listing_id::text, status, reason, input_snapshot
            FROM listing_reviews
            WHERE status IN ('approved', 'rejected') AND input_snapshot IS NOT NULL
            ORDER BY decided_at
            """
        )
        rows = cur.fetchall()
    n = 0
    with OUT.open("w", encoding="utf-8") as f:
        for r in rows:
            listing = dict(r["input_snapshot"])
            listing.setdefault("id", r["listing_id"])
            city = listing.get("city")
            center = data.barrio_center(conn, city, listing.get("neighborhood")) if city else None
            case = {
                "id": f"real-{r['id'][:8]}",
                "synthetic": False,
                "label": {"flag": r["status"] == "approved",
                          "reason": r["reason"] if r["status"] == "approved" else "none"},
                "listing": listing,
                "context": {
                    "city_median_ppm2": data.city_median_ppm2(conn, city, listing.get("property_type")) if city else None,
                    "barrio_center": list(center) if center else None,
                    "shared_coordinate_count": data.shared_coordinate_count(
                        conn, city, listing.get("latitude"), listing.get("longitude")) if city else 1,
                    "comparables": data.comparables(conn, listing) if city else [],
                    "price_history": data.price_history(conn, r["listing_id"]),
                    "duplicates": data.possible_duplicates(conn, listing) if city else [],
                },
            }
            f.write(json.dumps(case, ensure_ascii=False, default=str) + "\n")
            n += 1
    conn.close()
    print(f"Wrote {n} labeled cases to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
