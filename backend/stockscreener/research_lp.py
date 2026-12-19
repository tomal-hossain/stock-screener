"""Launchpad study: long-term uptrend -> first move -> correction -> tightening base where the 10/20/30-day
averages bunch up under the price -> breakout on strong volume.

Rule (all measured on the base up to yesterday, breakout today):
  uptrend   Stage-2 trend template (price > 50 > 150 > 200-day averages, 200-day rising, near 52-week high)
  first     the base high is >= first_move above the low of the 100 days before the base
  correct   pulled back 8..max_depth from that high, and the high was >= 7 days ago
  squeeze   last 10 days span <= rng and < half the 60-day span; ATR lower than 20 days ago; volume drying up
  launchpad EMA10/20/30 within ma_spread of each other, price above all three, EMA10 > EMA30
  breakout  close above the 10-day high on >= vol x average volume, closing in the top 40% of the day

Variants are chosen on TRAIN (2016-2021) and checked on TEST (2022-2026), under both risk rule sets:
  A: stop <= 10%, target >= 3R (live rules)      B: stop <= 7%, target +20%
    python -m stockscreener.research_lp [--local]
"""
from __future__ import annotations

import itertools
import logging
import sys
import time
from dataclasses import replace
from datetime import date

import numpy as np
import pandas as pd

from . import backtest, strategy
from .research_b import fmt, stats, yearly_returns
from .research_rr import REPORTS, TEST, TRAIN, Study
from .strategy import Params

log = logging.getLogger(__name__)

DEFAULT = dict(first_move=0.30, max_depth=0.30, rng=0.12, ma_spread=0.04, vol=2.0, trend=True, dry=True)
GRID = dict(first_move=[0.20, 0.30, 0.50], max_depth=[0.25, 0.35], rng=[0.10, 0.15], ma_spread=[0.03, 0.05],
            vol=[1.5, 2.0], trend=[True, False], dry=[True, False])

RISK = {
    "A (stop<=10%, 5R, lock)": dict(stop_mode="swing", stop_atr=3.0, max_stop_pct=0.10, target_r=5.0, lock_r=2.0, trail_atr=3.0, max_hold=80),
    "A (stop<=10%, 3R)": dict(stop_mode="swing", stop_atr=3.0, max_stop_pct=0.10, target_r=3.0, max_hold=80),
    "B (stop<=7%, +20%, lock)": dict(stop_mode="swing", stop_atr=3.0, max_stop_pct=0.07, target_pct=0.20, lock_r=2.0, trail_atr=3.0, max_hold=100),
    "B (stop<=7%, +20%)": dict(stop_mode="swing", stop_atr=3.0, max_stop_pct=0.07, target_pct=0.20, max_hold=100),
    "B atr1.5 (+20%, lock)": dict(stop_mode="atr", stop_atr=1.5, max_stop_pct=0.07, target_pct=0.20, lock_r=2.0, trail_atr=3.0, max_hold=100),
}


def launchpad_mask(f: pd.DataFrame, first_move, max_depth, rng, ma_spread, vol, trend, dry) -> pd.Series:
    ok = f.tradable & ~f.upper_lock
    m = (ok & (f.first_move >= first_move) & (f.base_depth >= 0.08) & (f.base_depth <= max_depth) & (f.days_since_hi >= 7)
         & (f.rng10 <= rng) & (f.rng10 < 0.5 * f.rng60) & (f.atr_trend < 1.0)
         & (f.ma_spread.shift() <= ma_spread) & (f.close > f[["ema10", "ema20", "ema30"]].max(axis=1)) & (f.ema10 > f.ema30)
         & (f.close > f.pivot10) & (f.vol_ratio >= vol) & (f.close_pos >= 0.6))
    if trend:
        m &= f.f_trend
    if dry:
        m &= f.vol_dry < 1.0
    return m.fillna(False)


def key(v: dict) -> str:
    return (f"move{v['first_move']:.0%} depth<={v['max_depth']:.0%} rng<={v['rng']:.0%} ma<={v['ma_spread']:.0%} "
            f"vol{v['vol']:g}x{' trend' if v['trend'] else ''}{' dry' if v['dry'] else ''}")


def main():
    t0 = time.time()
    st = Study()
    u = strategy.universe()
    sectors = dict(zip(u.code, u.sector))
    base = Params(setup="lp", regime="dsex_ema50_breadth", max_new_per_day=2)

    def set_variant(v):
        for f in st.feats.values():
            f["e_lp"] = launchpad_mask(f, **v)

    L = []
    # ---- 1. the rule as described, under each risk rule set
    set_variant(DEFAULT)
    L += [f"## 1. Rule as described: {key(DEFAULT)}", "", "| Risk rules | TRAIN | TEST |", "|---|---|---|"]
    for rk, rv in RISK.items():
        tr = st.trades(replace(base, **rv))
        L.append(f"| {rk} | {fmt(stats(tr, *TRAIN))} | {fmt(stats(tr, *TEST))} |")
    # also without the market filter (more signals)
    tr = st.trades(replace(base, regime="none", **RISK["A (stop<=10%, 5R, lock)"]))
    L.append(f"| A, no market filter | {fmt(stats(tr, *TRAIN))} | {fmt(stats(tr, *TEST))} |")
    log.info("default done (%.0fs)", time.time() - t0)

    # ---- 2. parameter grid, A and B lock rules, chosen on TRAIN
    rows = []
    names = list(GRID)
    for combo in itertools.product(*GRID.values()):
        v = dict(zip(names, combo))
        set_variant(v)
        sig = st.signals(replace(base, **RISK["A (stop<=10%, 5R, lock)"]))
        for rk in ("A (stop<=10%, 5R, lock)", "B (stop<=7%, +20%, lock)"):
            p = replace(base, **RISK[rk])
            tr = st.trades(p, sig if rk.startswith("A") else None)
            a, b = stats(tr, *TRAIN), stats(tr, *TEST)
            sc = a["avg_ret"] * 100 if a.get("n", 0) and a["per_year"] >= 8 else -99
            rows.append(dict(v=v, risk=rk, train=a, test=b, score=sc))
    log.info("grid %d done (%.0fs)", len(rows), time.time() - t0)
    rows.sort(key=lambda r: r["score"], reverse=True)
    valid = [r for r in rows if r["score"] > -99]
    tested = [r for r in valid if r["test"].get("n")]
    L += ["", f"## 2. Variants ({len(rows) // 2} rule variants x 2 risk sets), top 20 by TRAIN average return per trade", "",
          "| Variant | Risk | TRAIN | TEST |", "|---|---|---|---|"]
    for r in valid[:20]:
        L.append(f"| {key(r['v'])} | {r['risk']} | {fmt(r['train'])} | {fmt(r['test'])} |")
    if tested:
        tr_avg = np.array([r["train"]["avg_ret"] for r in tested])
        te_avg = np.array([r["test"]["avg_ret"] for r in tested])
        L += ["", f"Across all {len(tested)} variants with enough trades: TRAIN avg/trade {tr_avg.mean()*100:+.2f}%, "
                  f"TEST avg/trade {te_avg.mean()*100:+.2f}%, positive on TEST {np.mean(te_avg > 0)*100:.0f}%, "
                  f"rank correlation TRAIN vs TEST {pd.Series(tr_avg).rank().corr(pd.Series(te_avg).rank()):.2f}."]
        # effect of each switch: average TEST return with it on vs off
        L += ["", "Average TEST return per trade by setting (all variants):", ""]
        for n in names:
            g = pd.DataFrame([dict(val=r["v"][n], te=r["test"]["avg_ret"], tr=r["train"]["avg_ret"]) for r in tested]).groupby("val").mean()
            L.append(f"- {n}: " + ", ".join(f"{k}: TRAIN {row.tr*100:+.2f}% / TEST {row.te*100:+.2f}%" for k, row in g.iterrows()))

    # ---- 3. portfolio for the TRAIN-best variant of each risk set
    L += ["", "## 3. Portfolio (8 slots, max 2 new buys a day): TRAIN-best variant per risk set", "",
          "| Variant | Risk | TRAIN CAGR | TEST CAGR | Max DD | Trades | Win | By year 2016..2026 |", "|---|---|---|---|---|---|---|---|"]
    for rk in ("A (stop<=10%, 5R, lock)", "B (stop<=7%, +20%, lock)"):
        r = next((x for x in valid if x["risk"] == rk), None)
        if r is None:
            continue
        set_variant(r["v"])
        leg = backtest.Leg(st.feats, st.arr, st.idx_f, replace(base, **RISK[rk]))
        a = backtest.run(st.arr, leg, *TRAIN, sectors=sectors)[2]
        b = backtest.run(st.arr, leg, *TEST, sectors=sectors)[2]
        eq, _, m = backtest.run(st.arr, leg, TRAIN[0], None, sectors=sectors)
        L.append(f"| {key(r['v'])} | {rk} | {a['cagr']*100:.1f}% | {b['cagr']*100:.1f}% | {m['max_drawdown']*100:.0f}% | "
                 f"{m['trades']} | {m.get('win_rate', 0)*100:.0f}% | {' '.join(f'{x*100:+.0f}' for x in yearly_returns(eq).values)} |")

    md = "# Launchpad study\n\n" + "\n".join(L) + "\n"
    REPORTS.mkdir(exist_ok=True)
    (REPORTS / f"launchpad_{date.today():%Y%m%d}.md").write_text(md, encoding="utf-8")
    print(md)
    log.info("done in %.0fs", time.time() - t0)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", stream=sys.stdout)
    if "--local" in sys.argv:
        from . import localdata
        localdata.use_local()
    main()
