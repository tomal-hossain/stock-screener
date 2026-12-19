"""Strategy B study: stop-loss at most 7%, target at least +20%.

Same method as research_rr: choose on TRAIN (2016-2021) only, check once on TEST (2022-2026).
  Stage 1: setup x stop style x trend filter, with a +20% target and no trade management.
  Stage 2: for the 2 best per setup, vary the target (20/25/30%) and trade management.
  Stage 3: portfolio backtest of the finalists (8 slots, at most 2 new buys a day).

    python -m stockscreener.research_b [--local]
Writes reports/strategy_b_<date>.md.
"""
from __future__ import annotations

import logging
import sys
import time
from dataclasses import replace
from datetime import date

import numpy as np
import pandas as pd

from . import backtest
from .research_rr import REPORTS, TEST, TRAIN, Study
from .strategy import Params

log = logging.getLogger(__name__)
SETUPS = ["vcp", "high52", "pocket_pivot", "base_breakout", "momentum", "breakout", "pullback"]
MAX_STOP = 0.07
MIN_TARGET = 0.20
STOPS = {
    "swing": dict(stop_mode="swing", stop_atr=3.0),   # under the 10-day low, skipped if > 7%
    "atr1.5": dict(stop_mode="atr", stop_atr=1.5),
    "pct7": dict(stop_mode="pct", stop_pct=0.07),
    "pct5": dict(stop_mode="pct", stop_pct=0.05),
}
MGMT = {
    "plain": dict(),
    "be": dict(be_r=1.5),                                  # stop to breakeven once up 1.5x the risk
    "fail10": dict(fail_days=10, fail_pct=0.02),           # out after 10 days if not up 2%
    "lock": dict(lock_r=2.0, trail_atr=3.0),               # trail 3 ATR under the highest close once up 2x the risk
    "fail10+lock": dict(fail_days=10, fail_pct=0.02, lock_r=2.0, trail_atr=3.0),
}


def base_params(**kw) -> Params:
    d = dict(regime="dsex_ema50_breadth", max_stop_pct=MAX_STOP, target_pct=MIN_TARGET, max_hold=100, max_new_per_day=2)
    d.update(kw)
    return Params(**d)


def stats(tr: pd.DataFrame, lo, hi) -> dict:
    t = tr[(tr.d >= pd.Timestamp(lo)) & (tr.d <= pd.Timestamp(hi)) & (tr.reason != "Open")]
    if len(t) == 0:
        return dict(n=0)
    years = (pd.Timestamp(hi) - pd.Timestamp(lo)).days / 365.25
    wins, loss = t[t.ret > 0], t[t.ret <= 0]
    yearly = t.groupby(t.d.dt.year).ret.mean()
    return dict(n=len(t), per_year=len(t) / years, win=len(wins) / len(t), target=(t.reason == "Target").mean(),
                avg_ret=t.ret.mean(), avg_win=wins.ret.mean() if len(wins) else 0.0, avg_loss=loss.ret.mean() if len(loss) else 0.0,
                pf=wins.ret.sum() / -loss.ret.sum() if loss.ret.sum() < 0 else np.inf,
                avg_risk=t.risk.mean(), max_risk=t.risk.max(), days=t.days.mean(), worst_year=yearly.min())


def score(s: dict, min_per_year=10) -> float:
    """TRAIN objective: average return per trade (%), penalising a bad year; needs enough trades."""
    if s.get("n", 0) == 0 or s["per_year"] < min_per_year:
        return -99
    return s["avg_ret"] * 100 + 0.5 * min(s["worst_year"] * 100, 0)


def fmt(s: dict) -> str:
    if not s.get("n"):
        return "no trades"
    return (f"n={s['n']} ({s['per_year']:.0f}/yr) win {s['win']*100:.0f}% target {s['target']*100:.0f}% "
            f"avg {s['avg_ret']*100:+.2f}% (W {s['avg_win']*100:+.1f}% / L {s['avg_loss']*100:+.1f}%) PF {s['pf']:.2f} "
            f"stop {s['avg_risk']*100:.1f}% (max {s['max_risk']*100:.1f}%) {s['days']:.0f}d")


def yearly_returns(eq: pd.Series) -> pd.Series:
    y = eq.resample("YE").last()
    return pd.concat([pd.Series([eq.iloc[0]], index=[eq.index[0]]), y]).pct_change().dropna()


def main():
    t0 = time.time()
    st = Study()
    from . import strategy
    sectors = None
    try:
        u = strategy.universe()
        sectors = dict(zip(u.code, u.sector))
    except Exception:
        pass

    def both(p, sig=None):
        tr = st.trades(p, sig)
        return stats(tr, *TRAIN), stats(tr, *TEST)

    # ---- stage 1
    s1 = []
    for setup in SETUPS:
        for filt in ("", "trend"):
            for sk, sv in STOPS.items():
                p = base_params(setup=setup, filters=filt, **sv)
                a, b = both(p)
                s1.append(dict(setup=setup, filt=filt or "-", stop=sk, p=p, train=a, test=b, score=score(a)))
        log.info("stage1 %s (%.0fs)", setup, time.time() - t0)
    L = ["## Stage 1: setup x stop style x trend filter (+20% target, no management)", "",
         "| Setup | Trend filter | Stop | TRAIN | TEST |", "|---|---|---|---|---|"]
    for r in sorted(s1, key=lambda r: r["score"], reverse=True):
        L.append(f"| {r['setup']} | {r['filt']} | {r['stop']} | {fmt(r['train'])} | {fmt(r['test'])} |")

    # ---- stage 2
    s2 = []
    for setup in SETUPS:
        top = sorted([r for r in s1 if r["setup"] == setup and r["score"] > -99], key=lambda r: r["score"], reverse=True)[:2]
        for r in top:
            sig = st.signals(r["p"])
            for tgt in (0.20, 0.25, 0.30):
                for mk, mv in MGMT.items():
                    p = replace(r["p"], target_pct=tgt, **mv)
                    a, b = both(p, sig)
                    s2.append(dict(setup=setup, filt=r["filt"], stop=r["stop"], tgt=tgt, mgmt=mk, p=p, train=a, test=b, score=score(a)))
        log.info("stage2 %s (%.0fs)", setup, time.time() - t0)
    L += ["", "## Stage 2: target and trade management (best 2 entry/stop combinations per setup)", "",
          "Top 25 by TRAIN score.", "",
          "| Setup | Trend | Stop | Target | Mgmt | TRAIN | TEST |", "|---|---|---|---|---|---|---|"]
    s2.sort(key=lambda r: r["score"], reverse=True)
    for r in s2[:25]:
        L.append(f"| {r['setup']} | {r['filt']} | {r['stop']} | +{r['tgt']*100:.0f}% | {r['mgmt']} | {fmt(r['train'])} | {fmt(r['test'])} |")

    # ---- stage 3: portfolio, best config per setup (by TRAIN), plus the overall TRAIN winner
    best = {}
    for r in s2:
        best.setdefault(r["setup"], r)
    L += ["", "## Stage 3: portfolio backtest (8 slots, max 2 new buys a day, 0.5% cost per side)", "",
          "| Setup | Config | TRAIN CAGR | TEST CAGR | ALL CAGR | Max DD | Trades | Win | Target hit | Avg stop | By year 2016..2026 |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    port = []
    for setup, r in sorted(best.items(), key=lambda kv: kv[1]["score"], reverse=True):
        leg = backtest.Leg(st.feats, st.arr, st.idx_f, r["p"])
        ms = [backtest.run(st.arr, leg, lo, hi, sectors=sectors)[2] for lo, hi in (TRAIN, TEST)]
        eq, tr, m = backtest.run(st.arr, leg, TRAIN[0], None, sectors=sectors)
        yr = " ".join(f"{v*100:+.0f}" for v in yearly_returns(eq).values)
        cfg = f"{r['filt']} trend, {r['stop']} stop, +{r['tgt']*100:.0f}%, {r['mgmt']}"
        port.append(dict(setup=setup, cfg=cfg, train=ms[0]["cagr"], test=ms[1]["cagr"], all=m["cagr"], p=r["p"]))
        L.append(f"| {setup} | {cfg} | {ms[0]['cagr']*100:.1f}% | {ms[1]['cagr']*100:.1f}% | {m['cagr']*100:.1f}% | "
                 f"{m['max_drawdown']*100:.0f}% | {m['trades']} | {m.get('win_rate', 0)*100:.0f}% | {m.get('target_rate', 0)*100:.0f}% | "
                 f"{m.get('avg_risk', 0)*100:.1f}% | {yr} |")
    dsex = st.idx_f.close
    L += ["", "DSEX by year: " + " ".join(f"{v*100:+.0f}" for v in yearly_returns(dsex.loc[TRAIN[0]:]).values)]

    md = "# Strategy B study: stop <= 7%, target >= +20%\n\n" + "\n".join(L) + "\n"
    REPORTS.mkdir(exist_ok=True)
    (REPORTS / f"strategy_b_{date.today():%Y%m%d}.md").write_text(md, encoding="utf-8")
    print(md)
    log.info("done in %.0fs", time.time() - t0)
    return s1, s2, port


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", stream=sys.stdout)
    if "--local" in sys.argv:
        from . import localdata
        localdata.use_local()
    main()
