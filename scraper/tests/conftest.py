import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# config.py requires DATABASE_URL at import time. Unit tests never connect;
# the integration test uses TEST_DATABASE_URL (a throwaway database) when set.
if os.environ.get("TEST_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
os.environ.setdefault("DATABASE_URL", "postgresql://unused@localhost:1/unused")
