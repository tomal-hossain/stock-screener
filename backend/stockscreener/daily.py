"""Live signal job. Runs ~20 minutes before DSE close (Sun-Thu).

1. Snapshot Stocknow data-matrix (live prices). Skip if the market did not trade today.
2. Append today's partial bar to stored history (volume scaled up to a full-day estimate).
3. Compute features with the parameters chosen by the backtest (state/strategy.json).
4. BUY: today's entry setups (ranked by score), each with stop-loss and target. No sell signals
   (user decision): exits are the stop-loss / target orders, or a review after max_hold days.
   If the DSEX trend filter is off, setups are listed as WATCH ("paused") instead of BUY.
5. Save to `signals`. The app reads them, or triggers this job on demand (POST /api/signals/run).
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from psycopg.types.json import Jsonb

from . import config, db, ingest, notify, strategy
from .stocknow import StocknowClient
from .strategy import Params

log = logging.getLogger(__name__)
DHAKA = ZoneInfo("Asia/Dhaka")
MAX_BUYS = 6  # per setup


# Chosen 2026-12-19 by research_rr (stop <= 10%, reward:risk >= 3): see README "Strategy in use".
DEFAULT_LEGS = [Params(setup="momentum", filters="trend", regime="dsex_ema50_breadth", stop_atr=2.0, target_r=5.0,
                       lock_r=2.0, trail_atr=3.0, max_hold=80, max_new_per_day=2)]


def load_strategy() -> tuple[list[Params], int]:
    """Setups chosen by the latest backtest (state/strategy.json)."""
    try:
        d = json.loads((config.STATE_DIR / "strategy.json").read_text())
        legs = [Params(**{k: v for k, v in x.items() if k in Params.__dataclass_fields__}) for x in d["legs"]]
        return legs, int(d.get("max_positions", legs[0].max_positions))
    except (OSError, KeyError, ValueError, IndexError):
        log.warning("state/strategy.json missing; using default setups")
        return DEFAULT_LEGS, DEFAULT_LEGS[0].max_positions


def exit_plan(p: Params) -> str:
    if p.exit_mode != "trail":
        extra = []
        if p.be_r:
            extra.append(f"move stop to breakeven at +{p.be_r:g}R")
        if p.lock_r:
            extra.append(f"trail {p.trail_atr:g}×ATR below the highest close after +{p.lock_r:g}R")
        return (f"Place stop-loss and a {p.target_r:g}R target" + ("; " + ", ".join(extra) if extra else "")
                + f"; review after {p.max_hold} trading days")
    if p.exit_mode == "trail":
        return (f"Place stop-loss; then hold until a SELL signal (trailing {p.trail_atr:g}×ATR"
                + (", Supertrend" if p.st_exit else "") + f", max {p.max_hold} days)")
    return f"Place stop-loss and target; review after {p.max_hold} trading days"


def load_params() -> Params:
    return load_strategy()[0][0]


def session_fraction(now: datetime) -> float:
    o = datetime.combine(now.date(), datetime.strptime(config.MARKET_OPEN, "%H:%M").time(), DHAKA)
    c = datetime.combine(now.date(), datetime.strptime(config.MARKET_CLOSE, "%H:%M").time(), DHAKA)
    return float(min(1.0, max(0.3, (now - o) / (c - o))))


def _num(x):
    return None if x is None or (isinstance(x, float) and not np.isfinite(x)) else round(float(x), 2)


def run(push: bool = False, force: bool = False, now: datetime | None = None):
    now = now or datetime.now(DHAKA)
    today = now.date()
    legs, max_positions = load_strategy()
    client = StocknowClient()
    with db.JobRun("signals") as job:
        taken, matrix = ingest.snapshot(client)
        last_upd = max((x.get("updated_at") or "") for x in matrix)
        traded_today = last_upd[:10] == today.isoformat()
        job.info.update(last_update=last_upd, traded_today=traded_today)
        if not traded_today and not force:
            log.info("Market did not trade today (last update %s); skipping", last_upd)
            job.info["skipped"] = True
            return None

        uni = strategy.universe(config.CATEGORIES)
        codes = set(uni.code)
        start = config.HISTORY_START  # full history: seasonality needs past years
        prices = db.load_prices(list(codes) + [config.INDEX_CODE], start=start)
        prices = prices[prices.d < pd.Timestamp(today)]

        # today's live bar
        frac = session_fraction(now) if traded_today else 1.0
        live = []
        for x in matrix:
            if x["code"] in codes and x.get("close") and float(x["close"]) > 0 and x.get("volume"):
                c = float(x["close"])
                live.append(dict(code=x["code"], d=pd.Timestamp(today), open=float(x.get("open") or c),
                                 high=float(x.get("high") or c), low=float(x.get("low") or c), close=c,
                                 volume=float(x["volume"]) / frac))
        idx_page = client.history_page(config.INDEX_CODE, 0)
        if idx_page and idx_page[-1][0] == today:
            dd, o, h, l, c, v = idx_page[-1]
            live.append(dict(code=config.INDEX_CODE, d=pd.Timestamp(today), open=o, high=h, low=l, close=c, volume=v / frac))
        if traded_today:
            prices = pd.concat([prices, pd.DataFrame(live)], ignore_index=True)

        feats, idx_f = strategy.build_panel(prices, config.INDEX_CODE)
        market_ok = bool((idx_f.close > idx_f.ema50).iloc[-1]) if len(idx_f) else True
        trade_date = today if traded_today else idx_f.index[-1].date()
        ts = pd.Timestamp(trade_date)
        inst = db.read_df("SELECT code, name, sector, category, circuit_up, circuit_down FROM instruments").set_index("code")

        out, seen = [], set()
        # spread entries out (max_new_per_day): buys already recorded today count toward the limit
        bought_today = int(db.read_df("SELECT count(*) AS n FROM holdings WHERE buy_date = %s", (trade_date,)).n.iloc[0])
        buys_left = {p.setup: (p.max_new_per_day - bought_today if p.max_new_per_day else None) for p in legs}
        for p in legs:
            regime = bool(strategy.regime_ok(idx_f, p).loc[ts]) if ts in idx_f.index else True
            cands = []
            for code in uni.code:
                f = feats.get(code)
                if f is None or ts not in f.index or code in seen:
                    continue
                if bool(strategy.entry_mask(f, p).loc[ts]):
                    cands.append((float(np.nan_to_num(strategy.rank_key(f, p).loc[ts], nan=-1e9)), code))
            cands.sort(reverse=True)
            for _, code in cands[:MAX_BUYS]:
                seen.add(code)
                f = feats[code]
                row = f.loc[ts]
                parts = strategy.score_parts(f).loc[ts]
                stop, target = strategy.bracket(row.close, row.atr, p, row.swing_lo)
                if p.exit_mode == "trail":
                    target = None
                reasons = dict(exit_plan=exit_plan(p), setup=strategy.setup_name(p), setup_key=p.setup, factors=strategy.explain(row, parts),
                               rsi=_num(row.rsi), adx=_num(row.adx), vol_ratio=_num(row.vol_ratio),
                               atr_pct=_num(row.atr_pct * 100), regime_ok=market_ok, max_hold=p.max_hold,
                               risk_pct=_num((row.close - stop) / row.close * 100),
                               reward_pct=_num((target - row.close) / row.close * 100) if target else None,
                               position_size_pct=round(100 / max_positions, 1),
                               reward_risk=round((target - row.close) / (row.close - stop), 1) if target else None,
                               filters=[strategy.FILTERS[x] for x in strategy.filter_names(p)])
                if np.isfinite(row.seas_n) and row.seas_n >= 3:
                    reasons["seasonal"] = (f"{ts:%B}: beat the market in {round(row.seas_hit * row.seas_n)} of "
                                           f"{int(row.seas_n)} past years (avg {row.seas_mean * 100:+.1f}%)")
                action = "BUY" if regime else "WATCH"
                left = buys_left[p.setup]
                if action == "BUY" and left is not None:
                    if left <= 0:
                        action = "WATCH"
                        reasons["note"] = (f"Daily limit: buy at most {p.max_new_per_day} new stocks a day, so entries are "
                                           "spread out. Use this one only if a BUY above does not fill.")
                    buys_left[p.setup] = left - 1
                if not regime:
                    why = []
                    if p.regime in ("dsex_ema50", "dsex_ema50_cal", "dsex_ema50_breadth") and not market_ok:
                        why.append("DSEX is below its 50-day average")
                    if p.regime in ("dsex_ema50_breadth", "breadth") and idx_f.breadth.loc[ts] < (0.40 if p.regime == "dsex_ema50_breadth" else 0.50):
                        why.append(f"only {idx_f.breadth.loc[ts] * 100:.0f}% of stocks are above their 50-day average")
                    if p.regime in ("calendar", "dsex_ema50_cal") and not bool(strategy.calendar_ok(idx_f).loc[ts]):
                        why.append(f"{ts:%B} has historically been a weak month for DSEX")
                    reasons["note"] = "Buying paused: " + ("; ".join(why) or "market filter off")
                out.append(dict(code=code, action=action, score=_num(row.score), price=_num(row.close),
                                stop_loss=_num(stop), target=_num(target), reasons=reasons, strategy=p.setup))
        # ---- your holdings: SELL / HOLD
        by_setup = {p.setup: p for p in legs}
        holdings = db.read_df("SELECT id, code, qty, avg_price, buy_date, setup FROM holdings WHERE NOT closed")
        for h in holdings.itertuples():
            f = feats.get(h.code)
            if f is None or ts not in f.index:
                continue
            p = by_setup.get(h.setup) or legs[0]
            since = f.loc[pd.Timestamp(h.buy_date):]
            if since.empty:
                continue
            entry = float(h.avg_price)
            entry_atr = float(since.atr.iloc[0]) if np.isfinite(since.atr.iloc[0]) else float(f.atr.loc[ts])
            stop, target = strategy.bracket(entry, entry_atr, p, float(since.swing_lo.iloc[0]))
            row = f.loc[ts]
            ps = strategy.replay_stop(entry, stop, target, since.iloc[1:-1], p)  # stop moves from bars before today
            ps["highest"] = max(entry, float(since.close.max()))
            days = len(since) - 1
            ex = strategy.exit_check(ps, row.open, row.high, row.low, row.close, row.atr, row.st_dir, days, p)
            trail = ps["highest"] - p.trail_atr * row.atr if p.exit_mode == "trail" else None
            stop = ps["stop"]
            reasons = dict(holding_id=int(h.id), qty=int(h.qty), days_held=days, setup_key=p.setup,
                           pnl_pct=_num((row.close / entry - 1) * 100), highest_close=_num(ps["highest"]),
                           exit_plan=exit_plan(p), regime_ok=market_ok)
            if ex:
                reasons["exit"] = ex[1]
                if bool(row.lower_lock):
                    reasons["note"] = "Locked at lower circuit: may not fill today"
            elif days < p.min_hold:
                reasons["note"] = f"Settlement: sellable from day {p.min_hold}"
            out.append(dict(code=h.code, action="SELL" if ex else "HOLD", score=_num(row.score), price=_num(row.close),
                            stop_loss=_num(max(stop, trail) if trail else stop),
                            target=None if p.exit_mode == "trail" else _num(target), reasons=reasons, strategy=p.setup))

        if not any(o["action"] in ("BUY", "WATCH") for o in out):
            out.append(dict(code="-", action="HOLD", score=None, price=None, stop_loss=None, target=None, strategy=None,
                            reasons=dict(setup="No buy setups today", regime_ok=market_ok)))

        for o in out:
            if o["code"] in inst.index:
                o["reasons"]["name"] = inst.loc[o["code"], "name"]
                o["reasons"]["sector"] = inst.loc[o["code"], "sector"]
                o["reasons"]["category"] = inst.loc[o["code"], "category"]

        with db.connect() as conn:
            conn.execute("DELETE FROM signals WHERE trade_date = %s AND is_live", (trade_date,))
            conn.cursor().executemany(
                """INSERT INTO signals (trade_date, code, action, score, price, stop_loss, target, strategy, reasons, is_live)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,true)""",
                [(trade_date, o["code"], o["action"], o["score"], o["price"], o["stop_loss"], o["target"], o["strategy"], Jsonb(o["reasons"])) for o in out],
            )
        counts = {a: [o["code"] for o in out if o["action"] == a] for a in ("BUY", "WATCH", "SELL")}
        job.info.update(trade_date=str(trade_date), regime_ok=market_ok, **{k.lower(): v for k, v in counts.items()})
        log.info("Signals %s market_ok=%s BUY=%s SELL=%s paused=%s", trade_date, market_ok, counts["BUY"], counts["SELL"], counts["WATCH"])

        if push:
            buys_out = [o for o in out if o["action"] == "BUY"]
            body = " | ".join(f"{o['code']} @{o['price']:g} SL {o['stop_loss']:g} T {o['target']:g}" for o in buys_out) or "No buy setups today"
            notify.send_all(f"DSE buy signals {trade_date:%d %b}", body, {"trade_date": str(trade_date)})
        return out
