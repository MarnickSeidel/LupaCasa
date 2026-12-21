#!/usr/bin/env python3
"""
Wait until the database accepts connections, then exit 0.

Supabase Free projects pause after ~7 days without activity and take a while to
come back after a restart. Run this before anything that needs the database so
a cold or restarting project gets time to wake up instead of crashing the run.

Retries only errors that mean "database not available yet". A wrong password or
unknown tenant fails immediately: retrying won't fix it.

Prints one machine-readable line at the end:
  DB_OK attempts=N waited=Ss
  DB_UNAVAILABLE attempts=N waited=Ss reason=<short reason>   (exit 4)
  DB_AUTH_FAILED reason=<short reason>                        (exit 5)

With --restore-if-paused, a DB_UNAVAILABLE result triggers supabase_restore.py
(restores the project only if Supabase reports it as paused) and then waits again.

Usage:
  python wait_for_db.py                       # wait up to 300 s
  python wait_for_db.py --timeout 60
  python wait_for_db.py --restore-if-paused   # monthly scrape and keep-alive
"""

from __future__ import annotations

import argparse
import os
import sys
import time

import psycopg2
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# Substrings (lower-case) of errors that mean "credentials are wrong", not "down".
_AUTH_ERRORS = (
    "password authentication failed",
    "tenant or user not found",
    "invalid password",
    "no pg_hba.conf entry",
)


def _short(exc: Exception) -> str:
    """One line, no connection details (the DSN must never reach the logs)."""
    msg = str(exc).strip().splitlines()
    text = msg[-1] if msg else type(exc).__name__
    if "FATAL:" in text:
        text = text.split("FATAL:", 1)[1]
    return " ".join(text.split())[:160]


def wait(timeout: int) -> int:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        print("DB_AUTH_FAILED reason=DATABASE_URL is not set")
        return 5

    start = time.monotonic()
    delay = 5.0
    attempt = 0
    last = "unknown"
    while True:
        attempt += 1
        try:
            conn = psycopg2.connect(url, connect_timeout=10)
            try:
                cur = conn.cursor()
                cur.execute("SELECT 1")
                cur.fetchone()
            finally:
                conn.close()
            waited = time.monotonic() - start
            print(f"DB_OK attempts={attempt} waited={waited:.0f}s", flush=True)
            return 0
        except psycopg2.OperationalError as exc:
            last = _short(exc)
            if any(s in last.lower() for s in _AUTH_ERRORS):
                print(f"DB_AUTH_FAILED reason={last}", flush=True)
                return 5

        waited = time.monotonic() - start
        if waited + delay > timeout:
            print(
                f"DB_UNAVAILABLE attempts={attempt} waited={waited:.0f}s reason={last}",
                flush=True,
            )
            return 4
        print(f"Database not available yet (attempt {attempt}: {last}); retrying in {delay:.0f}s", flush=True)
        time.sleep(delay)
        delay = min(delay * 2, 60.0)


def main() -> int:
    ap = argparse.ArgumentParser(description="Wait for the database to accept connections.")
    ap.add_argument("--timeout", type=int, default=300, help="Max seconds to wait (default 300)")
    ap.add_argument(
        "--restore-if-paused",
        action="store_true",
        help="If still unavailable, restore the Supabase project when it is paused, then wait again",
    )
    args = ap.parse_args()

    rc = wait(args.timeout)
    if rc != 4 or not args.restore_if_paused:
        return rc

    from supabase_restore import ensure_restored

    if ensure_restored() != 0:
        print("DB_UNAVAILABLE reason=database down and not restored (see lines above)", flush=True)
        return 4
    return wait(600)


if __name__ == "__main__":
    sys.exit(main())
