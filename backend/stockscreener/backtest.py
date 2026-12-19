"""Portfolio backtester.

Assumptions (matching how the app is used: signal ~14:10, buy placed before close, then a
stop-loss and a target limit order):
  * Entry fills at that day's close + `cost`. Exits: stop-loss if the day's low touches it, target if the
    high touches it (stop first if both), gaps fill at the open; time exit at close after max_hold days.
    Every exit pays `cost`.
  * No sale before `min_hold` trading days (T+2 settlement).
  * Cannot buy a stock locked at upper circuit; cannot sell one locked at lower circuit (exit postponed).
  * Equal-weight slots: each new position gets equity / max_positions, limited by available cash.
  * Several setups ("legs") can share the slots; candidates are taken leg by leg, best rank first.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .strategy import Params, bracket, entry_mask, exit_check, new_position_state, rank_key, regime_ok, update_stop


@dataclass
class Arrays:
    dates: pd.DatetimeIndex
    codes: list[str]
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    atr: np.ndarray
    st_dir: np.ndarray
    score: np.ndarray
    lower_lock: np.ndarray
    idx_close: np.ndarray
    swing_lo: np.ndarray


def to_arrays(feats: dict[str, pd.DataFrame], idx_f: pd.DataFrame) -> Arrays:
    dates = idx_f.index
    codes = sorted(feats)

    def wide(col, fill=np.nan):
        return pd.DataFrame({c: feats[c][col] for c in codes}).reindex(dates).to_numpy(dtype=float)

    return Arrays(
        dates, codes, wide("open"), wide("high"), wide("low"), wide("close"), wide("atr"), wide("st_dir"), wide("score"),
        np.nan_to_num(wide("lower_lock"), nan=0).astype(bool), idx_f["close"].to_numpy(float), wide("swing_lo"),
    )


class Leg:
    """One setup with its own parameters: entry signals, ranking and stop/target rules."""

    def __init__(self, feats, arr: Arrays, idx_f, p: Params):
        self.p = p
        e = pd.DataFrame({c: entry_mask(feats[c], p) for c in arr.codes}).reindex(arr.dates)
        reg = regime_ok(idx_f, p).reindex(arr.dates).fillna(False).to_numpy(bool)
        self.entries = e.fillna(False).astype(bool).to_numpy() & reg[:, None]
        self.rank = pd.DataFrame({c: rank_key(feats[c], p) for c in arr.codes}).reindex(arr.dates).to_numpy(float)


def run(arr: Arrays, legs: list[Leg] | Leg, start=None, end=None, capital=1_000_000.0, max_positions=None,
        sectors: dict[str, str] | None = None):
    legs = [legs] if isinstance(legs, Leg) else legs
    max_pos = max_positions or legs[0].p.max_positions
    dates = arr.dates
    t0 = 0 if start is None else int(dates.searchsorted(pd.Timestamp(start)))
    t1 = len(dates) if end is None else int(dates.searchsorted(pd.Timestamp(end), side="right"))
    cash = capital
    pos = {}  # j -> position dict
    last_px = np.full(len(arr.codes), np.nan)
    equity = np.empty(t1 - t0)
    trades = []
    sec = [(sectors or {}).get(c) or c for c in arr.codes]  # unknown sector: counts as its own
    for k, t in enumerate(range(t0, t1)):
        px = arr.close[t]
        has = ~np.isnan(px)
        last_px[has] = px[has]
        # ---- exits
        for j in list(pos):
            if not has[j]:
                continue
            ps = pos[j]
            p = ps["p"]
            held = t - ps["entry_t"]
            ps["highest"] = max(ps["highest"], px[j])
            ex = exit_check(ps, arr.open[t, j], arr.high[t, j], arr.low[t, j], px[j], arr.atr[t, j], arr.st_dir[t, j], held, p)
            if ex and not (arr.lower_lock[t, j] and ex[1] != "Target"):
                fill, reason = ex
                proceeds = ps["qty"] * fill * (1 - p.cost)
                cash += proceeds
                risk = 1 - ps["init_stop"] / ps["entry"]
                ret = proceeds / ps["cost_basis"] - 1
                trades.append(dict(code=arr.codes[j], setup=p.setup, entry_date=dates[ps["entry_t"]], exit_date=dates[t],
                                   entry=ps["entry_price"], exit=fill, days=held, reason=reason,
                                   ret=ret, risk=risk, r=ret / risk if risk > 0 else np.nan, score=ps["score"]))
                del pos[j]
            else:
                update_stop(ps, arr.high[t, j], px[j], arr.atr[t, j], p)
        # ---- entries
        if len(pos) < max_pos:
            eq = cash + sum(ps["qty"] * last_px[j] for j, ps in pos.items())
            new_today = 0
            for leg in legs:
                cand = [j for j in np.where(leg.entries[t] & has)[0] if j not in pos]
                cand.sort(key=lambda j: -np.nan_to_num(leg.rank[t, j], nan=-1e9))
                p = leg.p
                for j in cand:
                    if len(pos) >= max_pos or (p.max_new_per_day and new_today >= p.max_new_per_day):
                        break
                    if p.max_per_sector and sum(sec[i] == sec[j] for i in pos) >= p.max_per_sector:
                        continue
                    alloc = min(eq / max_pos, cash)
                    price = px[j] * (1 + p.cost)
                    qty = int(alloc // price)
                    if qty <= 0 or np.isnan(arr.atr[t, j]):
                        continue
                    cash -= qty * price
                    stop, target = bracket(px[j], arr.atr[t, j], p, arr.swing_lo[t, j])
                    new_today += 1
                    pos[j] = dict(new_position_state(px[j], stop, target), qty=qty, entry_price=px[j], entry_t=t, p=p,
                                  cost_basis=qty * price, score=arr.score[t, j])
        equity[k] = cash + sum(ps["qty"] * last_px[j] for j, ps in pos.items())
    eq = pd.Series(equity, index=dates[t0:t1])
    tr = pd.DataFrame(trades)
    return eq, tr, metrics(eq, tr, arr.idx_close[t0:t1])


def _max_dd(s: pd.Series | np.ndarray) -> float:
    s = np.asarray(s, float)
    peak = np.maximum.accumulate(s)
    return float(np.min(s / peak - 1)) if len(s) else 0.0


def metrics(eq: pd.Series, tr: pd.DataFrame, idx_close: np.ndarray) -> dict:
    if len(eq) < 2:
        return {}
    years = (eq.index[-1] - eq.index[0]).days / 365.25
    total = eq.iloc[-1] / eq.iloc[0] - 1
    cagr = (1 + total) ** (1 / years) - 1 if years > 0 else 0.0
    dr = eq.pct_change().dropna()
    sharpe = float(dr.mean() / dr.std() * np.sqrt(245)) if dr.std() > 0 else 0.0
    mdd = _max_dd(eq)
    ic = pd.Series(idx_close).ffill().to_numpy()
    bh_total = ic[-1] / ic[0] - 1
    bh_cagr = (1 + bh_total) ** (1 / years) - 1 if years > 0 else 0.0
    m = dict(
        start=str(eq.index[0].date()), end=str(eq.index[-1].date()), years=round(years, 2),
        total_return=total, cagr=cagr, max_drawdown=mdd, sharpe=sharpe,
        mar=cagr / abs(mdd) if mdd < 0 else 0.0,
        dsex_return=bh_total, dsex_cagr=bh_cagr, dsex_max_drawdown=_max_dd(ic),
        trades=int(len(tr)),
    )
    if len(tr):
        wins, losses = tr[tr.ret > 0], tr[tr.ret <= 0]
        m.update(
            exits={k: int(v) for k, v in tr.reason.value_counts().items()},
            win_rate=len(wins) / len(tr), avg_win=float(wins.ret.mean()) if len(wins) else 0.0,
            avg_loss=float(losses.ret.mean()) if len(losses) else 0.0,
            profit_factor=float(wins.ret.sum() / -losses.ret.sum()) if len(losses) and losses.ret.sum() < 0 else float("inf"),
            avg_days=float(tr.days.mean()), avg_trade=float(tr.ret.mean()),
            trades_per_year=len(tr) / years if years else 0.0,
        )
        if "r" in tr:
            m.update(avg_r=float(tr.r.mean()), avg_risk=float(tr.risk.mean()), max_risk=float(tr.risk.max()),
                     target_rate=float((tr.reason == "Target").mean()))
    return m
