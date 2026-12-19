"""REST API for the Android app. Run: uvicorn stockscreener.api:app --host 127.0.0.1 --port 5080
Every /api route except /api/health needs header X-Api-Key: <API_KEY from .env>.
"""
from __future__ import annotations

import json
import secrets
import subprocess
import sys
import threading
from pathlib import Path
from datetime import date, timedelta

import numpy as np
import pandas as pd
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from . import config, db, indicators, strategy
from .daily import load_params, load_strategy

app = FastAPI(title="DSE Stock Screener", docs_url=None, redoc_url=None)


def auth(x_api_key: str | None = Header(default=None)):
    if not config.API_KEY or not x_api_key or not secrets.compare_digest(x_api_key, config.API_KEY):
        raise HTTPException(401, "invalid api key")


def _records(df: pd.DataFrame) -> list[dict]:
    df = df.replace({np.nan: None})
    out = []
    for r in df.to_dict("records"):
        for k, v in r.items():
            if hasattr(v, "isoformat"):
                r[k] = v.isoformat()
            elif v is not None and not isinstance(v, (str, int, float, bool, dict, list)):
                r[k] = float(v)
        out.append(r)
    return out


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/signals/latest", dependencies=[Depends(auth)])
def latest_signals():
    d = db.read_df("SELECT max(trade_date) AS d FROM signals")["d"].iloc[0]
    if d is None:
        return {"trade_date": None, "signals": []}
    return signals_for(d)


_run_lock = threading.Lock()


@app.post("/api/signals/run", dependencies=[Depends(auth)])
def run_signals_now():
    """On-demand analysis with live prices (the app's "Get suggestions" button). If the market is
    closed, uses the last trading day's data. Results are saved and returned like /signals/latest."""
    if not _run_lock.acquire(blocking=False):
        raise HTTPException(409, "An analysis is already running, try again in a minute")
    try:
        # separate process: the analysis loads ~10 years of prices; memory is returned when it exits
        r = subprocess.run([sys.executable, "-m", "stockscreener.cli", "signals", "--force"],
                           capture_output=True, text=True, timeout=300, cwd=str(Path(__file__).resolve().parents[1]))
        if r.returncode != 0:
            raise HTTPException(500, "Analysis failed: " + (r.stderr or r.stdout)[-400:])
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "Analysis took too long")
    finally:
        _run_lock.release()
    return latest_signals()


@app.get("/api/signals/{trade_date}", dependencies=[Depends(auth)])
def signals_for(trade_date: date):
    df = db.read_df(
        """SELECT id, trade_date, run_at, code, action, score, price, stop_loss, target, strategy, reasons
           FROM signals WHERE trade_date = %s
           ORDER BY array_position(ARRAY['SELL','BUY','HOLD','WATCH'], action), score DESC NULLS LAST""",
        (trade_date,),
    )
    regime = None
    if len(df):
        r = next((x for x in df.reasons if isinstance(x, dict) and "regime_ok" in x), None)
        regime = r.get("regime_ok") if r else None
    return {"trade_date": str(trade_date), "run_at": str(df.run_at.max()) if len(df) else None,
            "regime_ok": regime, "signals": _records(df.drop(columns=["run_at"]))}


@app.get("/api/history", dependencies=[Depends(auth)])
def history(days: int = 90):
    """Past BUY signals with their outcome so far (target hit / stop hit / expired / open)."""
    sig = db.read_df(
        """SELECT trade_date, code, action, score, price, stop_loss, target, strategy, reasons FROM signals
           WHERE trade_date >= %s AND action = 'BUY' AND price IS NOT NULL ORDER BY trade_date DESC, score DESC""",
        (date.today() - timedelta(days=days),))
    if sig.empty:
        return []
    legs, _ = load_strategy()
    by_setup = {p.setup: p for p in legs}
    px = db.load_prices(sig.code.unique().tolist(), start=sig.trade_date.min() - timedelta(days=60))
    out = []
    for r in sig.itertuples():
        reasons = r.reasons or {}
        p = by_setup.get(reasons.get("setup_key")) or by_setup.get(r.strategy if hasattr(r, "strategy") else None) or legs[0]
        allg = indicators.adjust_gaps(px[px.code == r.code].set_index("d"))
        atr = indicators.atr(allg, 14)
        g = allg[allg.index > pd.Timestamp(r.trade_date)]
        entry = float(r.price)
        stop = float(r.stop_loss)
        target = float(r.target) if pd.notna(r.target) else float("inf")
        ps = strategy.new_position_state(entry, stop, target)
        status, exit_px, exit_d = "Open", None, None
        for held, (d, b) in enumerate(g.iterrows(), start=1):
            ps["highest"] = max(ps["highest"], b.close)
            ex = strategy.exit_check(ps, b.open, b.high, b.low, b.close, atr.loc[d], 1, held, p)
            if ex:
                exit_px, reason = ex
                if reason == "Stop-loss" and ps["stop"] > ps["init_stop"]:
                    reason = "Breakeven/trailing stop"
                status = "Target hit" if reason == "Target" else "Stop hit" if reason == "Stop-loss" else reason
                exit_d = d
                break
            strategy.update_stop(ps, b.high, b.close, atr.loc[d], p)
        last = float(g.close.iloc[-1]) if len(g) else entry
        ref = exit_px if exit_px is not None else last
        out.append(dict(trade_date=str(r.trade_date), code=r.code, action=r.action, score=_f(r.score), price=entry,
                        stop_loss=stop, target=None if target == float("inf") else target, reasons=r.reasons, status=status,
                        exit_date=str(exit_d.date()) if exit_d is not None else None,
                        result_pct=round((ref / entry - 1) * 100, 2)))
    return out


def _f(x):
    return None if x is None else float(x)


@app.get("/api/stocks", dependencies=[Depends(auth)])
def stocks(q: str = ""):
    df = db.read_df(
        """SELECT i.code, i.name, i.sector, i.category, p.close, p.d
           FROM instruments i LEFT JOIN LATERAL (SELECT close, d FROM daily_prices WHERE code=i.code ORDER BY d DESC LIMIT 1) p ON true
           WHERE i.category IN ('A','B') AND NOT i.sme AND coalesce(i.sector,'') !~* '(mutual|bond|debenture|treasury)'
             AND (i.code ILIKE %s OR i.name ILIKE %s) ORDER BY i.code""",
        (f"%{q}%", f"%{q}%"),
    )
    return _records(df)


@app.get("/api/stocks/{code}", dependencies=[Depends(auth)])
def stock(code: str, days: int = 250):
    code = code.upper()
    inst = db.read_df("SELECT * FROM instruments WHERE code = %s", (code,))
    if inst.empty:
        raise HTTPException(404, "unknown code")
    px = db.load_prices([code, config.INDEX_CODE], start=date.today() - timedelta(days=days * 2 + 400))
    g = indicators.adjust_gaps(px[px.code == code].set_index("d"))
    if g.empty:
        raise HTTPException(404, "no price data")
    idx = px[px.code == config.INDEX_CODE].set_index("d")["close"]
    f = indicators.compute(g, idx)
    f["rs_rank"] = np.nan
    f["score"] = strategy.composite_score(f)
    strategy.add_entries(f)
    parts = strategy.score_parts(f).iloc[-1]
    last = f.iloc[-1]
    cols = ["open", "high", "low", "close", "volume", "ema20", "ema50", "ema200", "rsi", "macd", "macd_sig", "macd_hist",
            "st_line", "st_dir", "bb_up", "bb_lo", "score"]
    bars = f[cols].tail(days).reset_index()
    sig = db.read_df("SELECT trade_date, action, price, score FROM signals WHERE code = %s AND action IN ('BUY','SELL') ORDER BY trade_date DESC LIMIT 30", (code,))
    return {
        "instrument": _records(inst)[0],
        "latest": {k: (None if pd.isna(last[k]) else float(last[k])) for k in
                   ["close", "rsi", "adx", "atr", "macd_hist", "vol_ratio", "score", "ema20", "ema50", "ema200", "st_line", "st_dir"]},
        "factors": [{"name": strategy.SCORE_PARTS[k][1], "weight": strategy.SCORE_PARTS[k][0], "value": float(parts[k])}
                    for k in strategy.SCORE_PARTS if k != "rel_strength"],
        "bars": _records(bars),
        "signals": _records(sig),
    }


class HoldingIn(BaseModel):
    code: str
    qty: int = Field(gt=0)
    avg_price: float = Field(gt=0)
    buy_date: date
    notes: str | None = None
    setup: str | None = None


@app.get("/api/holdings", dependencies=[Depends(auth)])
def holdings():
    df = db.read_df(
        """SELECT h.id, h.code, h.qty, h.avg_price, h.buy_date, h.notes, h.setup, i.name, p.close AS last_close
           FROM holdings h LEFT JOIN instruments i ON i.code = h.code
           LEFT JOIN LATERAL (SELECT close FROM daily_prices WHERE code=h.code ORDER BY d DESC LIMIT 1) p ON true
           WHERE NOT h.closed ORDER BY h.buy_date DESC""")
    return _records(df)


@app.post("/api/holdings", dependencies=[Depends(auth)])
def add_holding(h: HoldingIn):
    code = h.code.upper().strip()
    if db.read_df("SELECT 1 FROM instruments WHERE code=%s", (code,)).empty:
        raise HTTPException(400, f"unknown code {code}")
    with db.connect() as conn:
        hid = conn.execute("INSERT INTO holdings (code, qty, avg_price, buy_date, notes, setup) VALUES (%s,%s,%s,%s,%s,%s) RETURNING id",
                           (code, h.qty, h.avg_price, h.buy_date, h.notes, h.setup)).fetchone()[0]
    return {"id": hid}


@app.put("/api/holdings/{hid}", dependencies=[Depends(auth)])
def update_holding(hid: int, h: HoldingIn):
    with db.connect() as conn:
        n = conn.execute("UPDATE holdings SET code=%s, qty=%s, avg_price=%s, buy_date=%s, notes=%s, setup=coalesce(%s, setup) WHERE id=%s",
                         (h.code.upper().strip(), h.qty, h.avg_price, h.buy_date, h.notes, h.setup, hid)).rowcount
    if not n:
        raise HTTPException(404)
    return {"ok": True}


@app.delete("/api/holdings/{hid}", dependencies=[Depends(auth)])
def close_holding(hid: int):
    with db.connect() as conn:
        conn.execute("UPDATE holdings SET closed = true WHERE id = %s", (hid,))
    return {"ok": True}


@app.get("/api/backtest", dependencies=[Depends(auth)])
def backtest_summary():
    reports = sorted((config.STATE_DIR.parent / "reports").glob("backtest_*.json"))
    if not reports:
        return {}
    o = json.loads(reports[-1].read_text())
    for r in o.get("per_setup", []):
        r.pop("trades", None)
    if o.get("chosen"):
        o["chosen"].pop("trades", None)
    o.pop("top_train", None)
    return o


@app.get("/api/status", dependencies=[Depends(auth)])
def status():
    jobs = db.read_df("SELECT DISTINCT ON (job) job, started_at, finished_at, status, info FROM job_runs ORDER BY job, started_at DESC")
    last = db.read_df("SELECT max(d) AS d FROM daily_prices")["d"].iloc[0]
    legs, mp = load_strategy()
    return {"last_price_date": str(last), "jobs": _records(jobs), "legs": [p.to_dict() for p in legs], "max_positions": mp}
