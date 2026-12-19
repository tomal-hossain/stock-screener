"""Client for the Stocknow API (user's paid subscription, personal use).

Endpoints discovered from the stocknow.com.bd web app:
  POST /auth/login {email: <mobile>, password}       -> {access_token, expires_in, ...}
  GET  /data-matrix                                  -> list of all instruments, updated intraday
  GET  /instruments/{code}/history?data2=true&resolution=1D&adjusted=true&skip=N
       -> [open[], high[], low[], close[], volume[], unix_ts[]], newest 400 bars after skipping N
"""
import base64
import json
import logging
import time
from datetime import datetime, timezone

import requests

from . import config

log = logging.getLogger(__name__)
PAGE = 400


class StocknowClient:
    def __init__(self, delay: float | None = None):
        self.base = config.STOCKNOW_BASE.rstrip("/")
        self.delay = config.REQUEST_DELAY_SEC if delay is None else delay
        self.s = requests.Session()
        self.s.headers.update({"Accept": "application/json", "User-Agent": "Mozilla/5.0 (personal screener)"})
        self._token_file = config.STATE_DIR / "token.json"
        self._last = 0.0
        self._load_token()

    # --- auth -------------------------------------------------------------
    def _load_token(self):
        try:
            tok = json.loads(self._token_file.read_text())["access_token"]
            if _jwt_exp(tok) > time.time() + 86400:
                self._set_token(tok)
        except (OSError, KeyError, ValueError):
            pass

    def _set_token(self, tok: str):
        self.s.headers["Authorization"] = f"Bearer {tok}"

    def login(self):
        if not (config.STOCKNOW_USER and config.STOCKNOW_PASS):
            raise RuntimeError("STOCKNOW_USER / STOCKNOW_PASS not set")
        r = self.s.post(f"{self.base}/auth/login", json={"email": config.STOCKNOW_USER, "password": config.STOCKNOW_PASS}, timeout=30)
        r.raise_for_status()
        tok = r.json()["access_token"]
        config.STATE_DIR.mkdir(parents=True, exist_ok=True)
        self._token_file.write_text(json.dumps({"access_token": tok}))
        try:
            self._token_file.chmod(0o600)
        except OSError:
            pass
        self._set_token(tok)
        log.info("Logged in to Stocknow; token valid until %s", datetime.fromtimestamp(_jwt_exp(tok), timezone.utc))

    # --- http -------------------------------------------------------------
    def _get(self, path: str, params=None):
        if "Authorization" not in self.s.headers:
            self.login()
        for attempt in range(5):
            wait = self.delay - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            try:
                r = self.s.get(f"{self.base}{path}", params=params, timeout=45)
            except requests.RequestException as e:
                log.warning("GET %s failed (%s), retry %d", path, e, attempt + 1)
                time.sleep(2 ** attempt * 2)
                continue
            if r.status_code == 401:
                self.login()
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                log.warning("GET %s -> %d, retry %d", path, r.status_code, attempt + 1)
                time.sleep(2 ** attempt * 5)
                continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"GET {path} failed after retries")

    # --- endpoints --------------------------------------------------------
    def data_matrix(self) -> list[dict]:
        return self._get("/data-matrix")

    def history_page(self, code: str, skip: int = 0) -> list[tuple]:
        """Returns rows (date, open, high, low, close, volume), oldest first."""
        d = self._get(f"/instruments/{code}/history", {"data2": "true", "resolution": "1D", "adjusted": "true", "skip": skip})
        if not d or len(d) < 6 or not d[5]:
            return []
        o, h, l, c, v, t = d[:6]
        return [
            (datetime.fromtimestamp(t[i], timezone.utc).date(), o[i], h[i], l[i], c[i], int(v[i] or 0))
            for i in range(len(t))
        ]

    def history(self, code: str, since=None) -> list[tuple]:
        """All bars back to `since` (a date) or the start of listing."""
        rows, skip = [], 0
        while True:
            page = self.history_page(code, skip)
            if not page:
                break
            rows = page + rows
            if since is not None and page[0][0] < since:
                break
            if len(page) < PAGE:
                break
            skip += PAGE
        if since is not None:
            rows = [r for r in rows if r[0] >= since]
        # de-duplicate by date (keep last)
        return list({r[0]: r for r in rows}.values())


def _jwt_exp(tok: str) -> float:
    p = tok.split(".")[1]
    p += "=" * (-len(p) % 4)
    return float(json.loads(base64.urlsafe_b64decode(p))["exp"])
