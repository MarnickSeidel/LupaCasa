#!/usr/bin/env python3
"""
Print city ids (from CITIES) not refreshed within the last N days, stalest first.

Used by the monthly GitHub Actions scrape to resume partial runs.

A city counts as refreshed when its typical active listing (the median
last_seen_at) is recent. MAX(last_seen_at) is not enough: the 20-listing
Pereira smoke test would make Pereira look fresh. Stalest cities go first so
the time budget isn't always spent on the same big cities.

Usage:
  python cities_due.py              # cities not seen in the last 7 days
  python cities_due.py --days 0     # every city
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import psycopg2
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

from run_all_cities_venta_refresh import CITIES


def main() -> int:
    ap = argparse.ArgumentParser(description="List cities due for a refresh.")
    ap.add_argument("--days", type=int, default=7, metavar="N")
    args = ap.parse_args()

    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        print("DATABASE_URL is not set.", file=sys.stderr)
        return 1

    conn = psycopg2.connect(url)
    try:
        cur = conn.cursor()
        due: list[tuple[float, int, str]] = []
        for order, (cid, _slug, _cdef, _ddef, dblike) in enumerate(CITIES):
            cur.execute(
                """
                SELECT EXTRACT(EPOCH FROM percentile_disc(0.5) WITHIN GROUP (ORDER BY last_seen_at)),
                       percentile_disc(0.5) WITHIN GROUP (ORDER BY last_seen_at)
                         > NOW() - (%s * interval '1 day')
                FROM listings
                WHERE city ILIKE %s AND is_active AND last_seen_at IS NOT NULL
                """,
                (max(0, args.days), dblike),
            )
            median_epoch, fresh = cur.fetchone()
            if not fresh:
                # No active listings yet -> 0, i.e. first in line.
                due.append((float(median_epoch or 0), order, cid))
    finally:
        conn.close()

    print(" ".join(cid for _age, _order, cid in sorted(due)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
