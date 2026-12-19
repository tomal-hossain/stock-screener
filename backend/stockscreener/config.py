"""Settings, read from environment variables or a .env file.

Search order for .env: $STOCKSCREENER_ENV, /opt/stockscreener/.env, repo root .env.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

_REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (os.environ.get("STOCKSCREENER_ENV"), "/opt/stockscreener/.env", _REPO_ROOT / ".env"):
    if _p and Path(_p).is_file():
        load_dotenv(_p, override=False)


def _get(name: str, default=None, required=False):
    v = os.environ.get(name, default)
    if required and not v:
        raise RuntimeError(f"Missing setting {name}; add it to .env")
    return v


DATABASE_URL = _get("DATABASE_URL", "postgresql://stockscreener@127.0.0.1:5432/stockscreener")
STOCKNOW_BASE = _get("STOCKNOW_BASE", "https://stocknow.com.bd/api/v1")
STOCKNOW_USER = _get("STOCKNOW_USER")
STOCKNOW_PASS = _get("STOCKNOW_PASS")
STATE_DIR = Path(_get("STATE_DIR", str(_REPO_ROOT / "state")))
REQUEST_DELAY_SEC = float(_get("REQUEST_DELAY_SEC", "0.8"))

# Categories we trade. Z and SME are ignored (user decision 2026-12-19).
CATEGORIES = tuple(c.strip() for c in _get("CATEGORIES", "A,B").split(",") if c.strip())
INDEX_CODE = "DSEX"
HISTORY_START = _get("HISTORY_START", "2015-01-01")

# Market session (Asia/Dhaka). Used to scale intraday volume at signal time.
MARKET_OPEN = _get("MARKET_OPEN", "10:00")
MARKET_CLOSE = _get("MARKET_CLOSE", "14:30")

API_KEY = _get("API_KEY")  # shared secret the Android app sends as X-Api-Key
FCM_CREDENTIALS = _get("FCM_CREDENTIALS")  # path to Firebase service-account JSON (optional)
