#!/usr/bin/env python3
"""
Restore the Supabase project if (and only if) it is paused.

Deterministic, no LLM: a paused Free project stays offline until it is restored,
so waiting alone never fixes it. This asks the Supabase Management API for the
project status and:

  INACTIVE (paused)          -> POST /restore, then poll until ACTIVE_HEALTHY
  COMING_UP / RESTORING      -> poll until ACTIVE_HEALTHY
  ACTIVE_HEALTHY             -> nothing to do
  anything else              -> touch nothing, report the status

Needs SUPABASE_ACCESS_TOKEN (fine-grained token, project admin permission).
The project ref is taken from SUPABASE_PROJECT_REF or from the pooler user name
in DATABASE_URL (postgres.<ref>). Last line printed is machine-readable:

  PROJECT_HEALTHY | RESTORED waited=Ss | RESTORE_SKIPPED reason=...
  PROJECT_STATUS status=<X> (exit 7) | RESTORE_FAILED reason=... (exit 8)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Optional

API = os.environ.get("SUPABASE_API_URL", "https://api.supabase.com").rstrip("/")
WAKING = {"COMING_UP", "RESTORING", "UNKNOWN", "RESTARTING"}


def project_ref() -> Optional[str]:
    ref = os.environ.get("SUPABASE_PROJECT_REF", "").strip()
    if ref:
        return ref
    m = re.search(r"://postgres\.([a-z0-9]{20})[:@]", os.environ.get("DATABASE_URL", ""))
    return m.group(1) if m else None


def _call(method: str, path: str, token: str) -> dict:
    req = urllib.request.Request(
        f"{API}{path}",
        method=method,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = resp.read().decode() or "{}"
    return json.loads(body)


def status(ref: str, token: str) -> str:
    return str(_call("GET", f"/v1/projects/{ref}", token).get("status", "UNKNOWN"))


def ensure_restored(max_wait: int = 900, poll: int = 20) -> int:
    token = os.environ.get("SUPABASE_ACCESS_TOKEN", "").strip()
    ref = project_ref()
    if not token or not ref:
        missing = "SUPABASE_ACCESS_TOKEN" if not token else "project ref"
        print(f"RESTORE_SKIPPED reason={missing} not set", flush=True)
        return 6
    try:
        st = status(ref, token)
        print(f"Project status: {st}", flush=True)
        if st == "ACTIVE_HEALTHY":
            print("PROJECT_HEALTHY", flush=True)
            return 0
        if st == "INACTIVE":
            _call("POST", f"/v1/projects/{ref}/restore", token)
            print("Restore requested.", flush=True)
        elif st not in WAKING:
            print(f"PROJECT_STATUS status={st}", flush=True)
            return 7
        start = time.monotonic()
        while time.monotonic() - start < max_wait:
            time.sleep(poll)
            st = status(ref, token)
            print(f"  status={st} after {time.monotonic() - start:.0f}s", flush=True)
            if st == "ACTIVE_HEALTHY":
                print(f"RESTORED waited={time.monotonic() - start:.0f}s", flush=True)
                return 0
        print(f"RESTORE_FAILED reason=still {st} after {max_wait}s", flush=True)
        return 8
    except urllib.error.HTTPError as exc:
        print(f"RESTORE_FAILED reason=HTTP {exc.code} from Management API", flush=True)
        return 8
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        print(f"RESTORE_FAILED reason={type(exc).__name__}", flush=True)
        return 8


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Restore the Supabase project if paused.")
    ap.add_argument("--max-wait", type=int, default=900)
    sys.exit(ensure_restored(ap.parse_args().max_wait))
