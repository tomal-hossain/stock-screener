"""Signal rules shared by the backtester and the live job.

Entry setups (chosen from a forward-return study on 2016-2021, confirmed on 2022-2026):
  * momentum  - RSI > 60, 20-day return > 6%, close in the top 10% of its Bollinger band, above EMA50
  * breakout  - close above the 55-day high on >= 2x average volume with a strong close
  * oversold  - deep-oversold bounce: down > 20% over 63 days and RSI(14) < 30
  * composite - multi-factor score crosses 70 (kept for comparison)
All are gated by liquidity / data-quality filters and an optional DSEX trend (regime) filter.
Exits (exit_mode):
  bracket: stop = entry - stop_atr*ATR, target = entry + target_r*(entry - stop), review after max_hold days.
  trail:   hard stop-loss order at entry - stop_atr*ATR; SELL signal on holdings when the close falls below
           (highest close since entry - trail_atr*ATR), when Supertrend turns down (st_exit), or after max_hold days.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict

import numpy as np
import pandas as pd

from . import db, indicators

EXCLUDED_SECTOR_WORDS = ("mutual", "bond", "debenture", "treasury")


@dataclass
class Params:
    setup: str = "momentum"           # momentum | breakout | oversold | composite
    min_score: float = 0.0            # entries need composite score >= this
    regime: str = "dsex_ema50"        # none | dsex_ema50 | dsex_ema20_50 | calendar | dsex_ema50_cal
    stop_atr: float = 2.0
    target_r: float = 2.0             # target distance as a multiple of stop distance (reward:risk)
    max_hold: int = 40
    exit_mode: str = "bracket"        # bracket | trail
    trail_atr: float = 3.0
    st_exit: bool = False
    max_positions: int = 8
    min_turnover: float = 5e6         # BDT, 20-day average (50 lakh)
    min_price: float = 10.0
    min_hold: int = 2                 # settlement: cannot sell before T+2
    cost: float = 0.005               # per side: commission+fees ~0.4% + slippage 0.1%

    def to_dict(self):
        return asdict(self)


# ---------------------------------------------------------------- universe / panel
def universe(categories=("A", "B")) -> pd.DataFrame:
    inst = db.read_df("SELECT code, name, sector, category FROM instruments WHERE category = ANY(%s) AND NOT sme", (list(categories),))
    sec = inst["sector"].fillna("").str.lower()
    mask = ~sec.apply(lambda s: any(w in s for w in EXCLUDED_SECTOR_WORDS))
    return inst[mask].reset_index(drop=True)


def build_panel(prices: pd.DataFrame, index_code="DSEX") -> tuple[dict[str, pd.DataFrame], pd.DataFrame]:
    """prices: long df (code,d,ohlcv). Returns ({code: features}, index_features)."""
    idx = prices[prices.code == index_code].set_index("d")[["open", "high", "low", "close", "volume"]]
    idx_f = pd.DataFrame(index=idx.index)
    idx_f["close"] = idx["close"]
    idx_f["ema20"] = indicators.ema(idx["close"], 20)
    idx_f["ema50"] = indicators.ema(idx["close"], 50)
    idx_f["ema200"] = indicators.ema(idx["close"], 200)
    feats = {}
    for code, g in prices[prices.code != index_code].groupby("code"):
        g = indicators.adjust_gaps(g.set_index("d").sort_index())
        if len(g) < 60:
            continue
        feats[code] = indicators.compute(g, idx["close"])
    # cross-sectional relative-strength rank (0..1) per day
    rs = pd.DataFrame({c: f["rs63"] for c, f in feats.items() if "rs63" in f})
    rank = rs.rank(axis=1, pct=True)
    add_seasonality(feats, idx_f)
    for c, f in feats.items():
        f["rs_rank"] = rank[c].reindex(f.index) if c in rank else np.nan
        f["score"] = composite_score(f)
        add_entries(f)
    return feats, idx_f


def _prior_month_stats(monthly: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """monthly: month-end indexed returns (columns = series). For each (year, month) cell, stats of the
    same calendar month in EARLIER years only: mean, hit rate, count."""
    out = {"mean": [], "hit": [], "n": []}
    for mo in range(1, 13):
        sub = monthly[monthly.index.month == mo]
        prev = sub.shift(1)  # rows are consecutive years for this month
        out["mean"].append(prev.expanding().mean())
        out["hit"].append((prev > 0).astype(float).where(prev.notna()).expanding().mean())
        out["n"].append(prev.notna().astype(int).cumsum())
    return {k: pd.concat(v).sort_index() for k, v in out.items()}


def _to_daily(month_end_df: pd.DataFrame, col: str, daily_index: pd.DatetimeIndex) -> pd.Series:
    s = month_end_df[col] if col in month_end_df else pd.Series(dtype=float)
    key = daily_index.to_period("M")
    m = pd.Series(s.values, index=s.index.to_period("M"))
    m = m[~m.index.duplicated()]
    return pd.Series(m.reindex(key).values, index=daily_index)


def add_seasonality(feats: dict[str, pd.DataFrame], idx_f: pd.DataFrame):
    """Month-of-year stats from prior years only (no look-ahead):
    seas_mean/hit/n: the stock's past excess return vs the equal-weight universe in this calendar month.
    idx_f.cal_mean/cal_n: DSEX's past average return in this calendar month."""
    monthly = pd.DataFrame({c: f.close.resample("ME").last().pct_change() for c, f in feats.items()})
    uavg = monthly.mean(axis=1)
    stats = _prior_month_stats(monthly.sub(uavg, axis=0))
    for c, f in feats.items():
        for k in ("mean", "hit", "n"):
            f[f"seas_{k}"] = _to_daily(stats[k], c, f.index)
        f["dom_idx"] = f.groupby(f.index.to_period("M")).cumcount()  # trading day number within month (0-based)
    im = idx_f.close.resample("ME").last().pct_change().to_frame("DSEX")
    ist = _prior_month_stats(im)
    idx_f["cal_mean"] = _to_daily(ist["mean"], "DSEX", idx_f.index)
    idx_f["cal_n"] = _to_daily(ist["n"], "DSEX", idx_f.index)


# ---------------------------------------------------------------- scoring
SCORE_PARTS = {
    # name: (weight, description)
    "above_ema20": (5, "Price above EMA20"),
    "ema20_gt_50": (5, "EMA20 above EMA50"),
    "ema50_gt_200": (5, "EMA50 above EMA200 (long-term uptrend)"),
    "above_ema200": (5, "Price above EMA200"),
    "supertrend_up": (5, "Supertrend is bullish"),
    "adx_trend": (5, "ADX > 20 with +DI > -DI (trend has strength)"),
    "macd_pos": (6, "MACD histogram positive"),
    "macd_rising": (4, "MACD histogram rising"),
    "rsi_zone": (8, "RSI in bullish zone 50-70"),
    "roc_pos": (4, "20-day return positive"),
    "stoch_up": (3, "Stochastic RSI %K above %D"),
    "volume_surge": (8, "Volume above 20-day average"),
    "obv_up": (6, "OBV above its EMA20 (accumulation)"),
    "mfi_zone": (6, "Money Flow Index 50-80"),
    "rel_strength": (15, "Relative strength vs DSEX (63-day, ranked)"),
    "breakout20": (5, "Close above 20-day high"),
    "strong_close": (3, "Closed in top 30% of day's range"),
    "bull_candle": (2, "Bullish engulfing / hammer"),
}


def score_parts(f: pd.DataFrame) -> pd.DataFrame:
    p = pd.DataFrame(index=f.index)
    p["above_ema20"] = f.close > f.ema20
    p["ema20_gt_50"] = f.ema20 > f.ema50
    p["ema50_gt_200"] = f.ema50 > f.ema200
    p["above_ema200"] = f.close > f.ema200
    p["supertrend_up"] = f.st_dir == 1
    p["adx_trend"] = (f.adx > 20) & (f.pdi > f.mdi)
    p["macd_pos"] = f.macd_hist > 0
    p["macd_rising"] = f.macd_hist > f.macd_hist.shift()
    p["rsi_zone"] = np.where((f.rsi >= 50) & (f.rsi <= 70), 1.0, np.where((f.rsi > 70) & (f.rsi <= 80), 0.5, 0.0))
    p["roc_pos"] = f.roc20 > 0
    p["stoch_up"] = f.stoch_k > f.stoch_d
    p["volume_surge"] = np.where(f.vol_ratio >= 1.5, 1.0, np.where(f.vol_ratio >= 1.0, 0.5, 0.0))
    p["obv_up"] = f.obv > f.obv_ema
    p["mfi_zone"] = (f.mfi >= 50) & (f.mfi <= 80)
    p["rel_strength"] = f.get("rs_rank", pd.Series(0.5, index=f.index)).fillna(0.5)
    p["breakout20"] = f.close > f.hi20
    p["strong_close"] = f.close_pos >= 0.7
    p["bull_candle"] = f.bull_engulf | f.hammer
    return p.astype(float)


def composite_score(f: pd.DataFrame) -> pd.Series:
    p = score_parts(f)
    w = pd.Series({k: v[0] for k, v in SCORE_PARTS.items()})
    s = (p[w.index] * w).sum(axis=1) / w.sum() * 100
    return s.where(f.ema200.notna())


def explain(f_row: pd.Series, parts_row: pd.Series) -> list[str]:
    return [SCORE_PARTS[k][1] for k in SCORE_PARTS if parts_row.get(k, 0) > 0]


# ---------------------------------------------------------------- entries
SETUPS = {
    "momentum": "Momentum: RSI > 60, 20-day gain > 6%, at upper Bollinger band",
    "breakout": "Breakout: new 55-day high on 2x+ volume",
    "oversold": "Oversold bounce: down > 20% in 3 months, RSI < 30",
    "composite": "Composite score crossed 70",
    "seasonal": "Seasonal: historically strong in this month (beat the market most past years)",
}


def add_entries(f: pd.DataFrame):
    tradable = (f.flat_days20 <= 6) & f.atr.notna() & f.ema200.notna()
    upper_lock = (f.ret1 >= 0.095) & (f.close_pos >= 0.98)  # stuck at upper circuit: no sellers
    ok = tradable & ~upper_lock
    f["e_momentum"] = ok & (f.rsi > 60) & (f.roc20 > 0.06) & (f.bb_pctb > 0.9) & (f.close > f.ema50)
    f["e_breakout"] = ok & (f.close > f.hi55) & (f.vol_ratio >= 2.0) & (f.close_pos >= 0.6)
    f["e_oversold"] = ok & (f.roc63 < -0.20) & (f.rsi < 30)
    f["e_composite"] = ok & (f.st_dir == 1) & (f.score >= 70) & (f.score.shift() < 70)
    if "dom_idx" in f:
        f["e_seasonal"] = ok & (f.dom_idx <= 2) & (f.seas_mean > 0.03) & (f.seas_hit >= 0.75) & (f.seas_n >= 4)
    else:  # single-stock view without panel-level seasonality
        f["e_seasonal"] = False
    f["tradable"] = tradable
    f["upper_lock"] = upper_lock
    f["lower_lock"] = (f.ret1 <= -0.095) & (f.close_pos <= 0.02)


def entry_mask(f: pd.DataFrame, p: Params) -> pd.Series:
    e = f[f"e_{p.setup}"]
    liquid = (f.turnover_avg20 >= p.min_turnover) & (f.close >= p.min_price)
    return e & liquid & (f.score.fillna(0) >= p.min_score)


def rank_key(f: pd.DataFrame, p: Params) -> pd.Series:
    """Higher = preferred when more candidates than free slots."""
    if p.setup == "oversold":
        return -f.rsi
    if p.setup == "seasonal":
        return f.seas_mean
    return f.score


def calendar_ok(idx_f: pd.DataFrame) -> pd.Series:
    """False in calendar months where DSEX fell on average in earlier years (< -1%, at least 3 years)."""
    return ~((idx_f.cal_mean < -0.01) & (idx_f.cal_n >= 3))


def regime_ok(idx_f: pd.DataFrame, p: Params) -> pd.Series:
    if p.regime == "dsex_ema50":
        return idx_f.close > idx_f.ema50
    if p.regime == "dsex_ema20_50":
        return idx_f.ema20 > idx_f.ema50
    if p.regime == "calendar":
        return calendar_ok(idx_f)
    if p.regime == "dsex_ema50_cal":
        return (idx_f.close > idx_f.ema50) & calendar_ok(idx_f)
    return pd.Series(True, index=idx_f.index)


def setup_name(p: Params) -> str:
    return SETUPS.get(p.setup, p.setup)


# ---------------------------------------------------------------- exits
def bracket(entry_price: float, entry_atr: float, p: Params) -> tuple[float, float]:
    """(stop_loss, target) for a new BUY."""
    stop = entry_price - p.stop_atr * entry_atr
    return stop, entry_price + p.target_r * (entry_price - stop)


def bracket_exit(o, h, l, c, stop, target, days_held, p: Params):
    """Exit check for one day. Returns (fill_price, reason) or None.
    Stop checked before target on the same day (conservative). Gaps fill at the open."""
    if days_held < p.min_hold:
        return None
    if l <= stop:
        return min(o, stop), "Stop-loss"
    if h >= target:
        return max(o, target), "Target"
    if days_held >= p.max_hold:
        return c, f"Time exit ({p.max_hold} days)"
    return None


def trail_exit(o, h, l, c, stop, highest, atr_now, st_dir, days_held, p: Params):
    """Exit check for trail mode. `highest` = highest close since entry (including today).
    Returns (fill_price, reason) or None."""
    if days_held < p.min_hold:
        return None
    if l <= stop:
        return min(o, stop), "Stop-loss"
    if c <= highest - p.trail_atr * atr_now:
        return c, f"Trailing stop (highest close - {p.trail_atr:g} ATR)"
    if p.st_exit and st_dir == -1:
        return c, "Supertrend turned down"
    if days_held >= p.max_hold:
        return c, f"Time exit ({p.max_hold} days)"
    return None


def exit_check(ps: dict, o, h, l, c, atr_now, st_dir, days_held, p: Params):
    """Dispatch on exit_mode. ps holds stop, target, highest."""
    if p.exit_mode == "trail":
        return trail_exit(o, h, l, c, ps["stop"], ps["highest"], atr_now, st_dir, days_held, p)
    return bracket_exit(o, h, l, c, ps["stop"], ps["target"], days_held, p)

