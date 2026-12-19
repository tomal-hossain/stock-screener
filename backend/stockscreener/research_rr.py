"""Study: stop-loss under 10%, reward:risk >= 3, and which extra filters raise the win rate.

Rules are chosen on TRAIN (2016-2021) only and then checked once on TEST (2022-2026).
Signal-level stats trade every signal independently (one open trade per stock at a time), which gives far
more trades than the 8-slot portfolio and so a fairer read on each filter. Finalists then go through the
portfolio backtest (backtest.run).

    python -m stockscreener.research_rr [--local]
Writes reports/rr_study_<date>.md and .json.
"""
from __future__ import annotations

import json
import logging
import sys
import time
from dataclasses import replace
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from . import backtest, config, strategy
from .strategy import FILTERS, Params, bracket, entry_mask, exit_check, new_position_state, regime_ok, update_stop

log = logging.getLogger(__name__)
TRAIN = ("2016-01-01", "2021-12-31")
TEST = ("2022-01-01", "2026-12-31")
REPORTS = Path(__file__).resolve().parents[2] / "reports"
SETUPS = ["momentum", "breakout", "pullback", "base_breakout", "composite", "oversold"]


class Study:
    def __init__(self):
        uni = strategy.universe(config.CATEGORIES)
        from . import db
        prices = db.load_prices(list(uni.code) + [config.INDEX_CODE], start=config.HISTORY_START)
        t = time.time()
        self.feats, self.idx_f = strategy.build_panel(prices, config.INDEX_CODE)
        log.info("features for %d stocks in %.0fs", len(self.feats), time.time() - t)
        self.arr = backtest.to_arrays(self.feats, self.idx_f)
        self.codes = self.arr.codes
        a = self.arr
        self.cols = dict(o=a.open, h=a.high, l=a.low, c=a.close, atr=a.atr, st=a.st_dir, swing=a.swing_lo, lock=a.lower_lock)

    # ------------------------------------------------------------ signal-level simulation
    def signals(self, p: Params) -> np.ndarray:
        e = pd.DataFrame({c: entry_mask(self.feats[c], p) for c in self.codes}).reindex(self.arr.dates)
        reg = regime_ok(self.idx_f, p).reindex(self.arr.dates).fillna(False).to_numpy(bool)
        return e.fillna(False).astype(bool).to_numpy() & reg[:, None]

    def trades(self, p: Params, sig: np.ndarray | None = None) -> pd.DataFrame:
        sig = self.signals(p) if sig is None else sig
        C = self.cols
        n_t = len(self.arr.dates)
        rows = []
        for j in range(len(self.codes)):
            t_free = 0
            for t in np.flatnonzero(sig[:, j]):
                if t < t_free or np.isnan(C["atr"][t, j]):
                    continue
                entry = C["c"][t, j]
                stop, target = bracket(entry, C["atr"][t, j], p, C["swing"][t, j])
                ps = new_position_state(entry, stop, target)
                exit_px, reason, k, last = None, None, t, entry
                for k in range(t + 1, n_t):
                    c = C["c"][k, j]
                    if np.isnan(c):
                        continue
                    last = c
                    ps["highest"] = max(ps["highest"], c)
                    ex = exit_check(ps, C["o"][k, j], C["h"][k, j], C["l"][k, j], c, C["atr"][k, j], C["st"][k, j], k - t, p)
                    if ex and not (C["lock"][k, j] and ex[1] != "Target"):
                        exit_px, reason = ex
                        break
                    update_stop(ps, C["h"][k, j], c, C["atr"][k, j], p)
                if exit_px is None:  # still open at the end of data: mark to market
                    exit_px, reason = last, "Open"
                risk = 1 - stop / entry
                ret = exit_px * (1 - p.cost) / (entry * (1 + p.cost)) - 1
                rows.append((self.arr.dates[t], self.codes[j], entry, stop, target, exit_px, reason, k - t, risk, ret))
                t_free = k + 1
        return pd.DataFrame(rows, columns=["d", "code", "entry", "stop", "target", "exit", "reason", "days", "risk", "ret"])

    # ------------------------------------------------------------ portfolio
    def portfolio(self, p: Params, start, end):
        leg = backtest.Leg(self.feats, self.arr, self.idx_f, p)
        return backtest.run(self.arr, leg, start, end)


def stats(tr: pd.DataFrame, lo, hi) -> dict:
    t = tr[(tr.d >= pd.Timestamp(lo)) & (tr.d <= pd.Timestamp(hi)) & (tr.reason != "Open")]
    if len(t) == 0:
        return dict(n=0)
    years = (pd.Timestamp(hi) - pd.Timestamp(lo)).days / 365.25
    r = t.ret / t.risk
    wins = t[t.ret > 0]
    loss = t[t.ret <= 0]
    yearly = t.groupby(t.d.dt.year).apply(lambda g: (g.ret / g.risk).mean())
    return dict(n=len(t), per_year=len(t) / years, win=len(wins) / len(t), target=(t.reason == "Target").mean(),
                stop=(t.reason == "Stop-loss").mean(), avg_ret=t.ret.mean(), avg_r=r.mean(),
                pf=wins.ret.sum() / -loss.ret.sum() if loss.ret.sum() < 0 else np.inf,
                avg_risk=t.risk.mean(), max_risk=t.risk.max(), days=t.days.mean(),
                worst_year_r=yearly.min(), pos_years=(yearly > 0).mean())


def score(s: dict, min_per_year=12) -> float:
    """Selection objective on TRAIN: expectancy in R, but only if there are enough trades and no awful year."""
    if s.get("n", 0) == 0 or s["per_year"] < min_per_year:
        return -9
    return s["avg_r"] + 0.5 * min(s["worst_year_r"], 0)


def fmt(s: dict) -> str:
    if not s.get("n"):
        return "no trades"
    return (f"n={s['n']} ({s['per_year']:.0f}/yr) win {s['win']*100:.0f}% target {s['target']*100:.0f}% "
            f"avgR {s['avg_r']:+.2f} avg {s['avg_ret']*100:+.2f}% PF {s['pf']:.2f} risk {s['avg_risk']*100:.1f}% "
            f"(max {s['max_risk']*100:.1f}%) {s['days']:.0f}d")


def main():
    t0 = time.time()
    st = Study()
    out, lines = {}, []

    def both(p: Params, sig=None):
        tr = st.trades(p, sig)
        return stats(tr, *TRAIN), stats(tr, *TEST)

    # ---- stage 1: base setup x stop style x trade management, with the 10% stop cap and a 3R target
    exits = {
        "plain": dict(),
        "be1": dict(be_r=1.0),
        "lock2": dict(lock_r=2.0, trail_atr=2.0),
        "be1+lock2": dict(be_r=1.0, lock_r=2.0, trail_atr=2.0),
    }
    stops = {"atr2": dict(stop_mode="atr", stop_atr=2.0), "atr3": dict(stop_mode="atr", stop_atr=3.0),
             "swing": dict(stop_mode="swing", stop_atr=3.0)}
    regimes = ["dsex_ema50", "dsex_ema50_breadth"]
    stage1 = []
    for setup in SETUPS:
        for reg in regimes:
            for sk, sv in stops.items():
                base = Params(setup=setup, regime=reg, target_r=3.0, max_hold=60, max_stop_pct=0.10, **sv)
                sig = st.signals(base)
                for ek, ev in exits.items():
                    p = replace(base, **ev)
                    tr_s, te_s = both(p, sig)
                    stage1.append(dict(setup=setup, regime=reg, stop=sk, exit=ek, params=p, train=tr_s, test=te_s,
                                       score=score(tr_s)))
            log.info("stage1 %s done (%.0fs)", setup, time.time() - t0)
    lines += ["## Stage 1: setups with stop <= 10% and a 3R target (no extra filters)", "",
              "Best management per setup and stop style, chosen on TRAIN.", "",
              "| Setup | Regime | Stop | Mgmt | TRAIN | TEST |", "|---|---|---|---|---|---|"]
    best_base = {}
    for setup in SETUPS:
        rows = sorted([r for r in stage1 if r["setup"] == setup], key=lambda r: r["score"], reverse=True)
        best_base[setup] = rows[0]
        for r in rows[:3]:
            lines.append(f"| {setup} | {r['regime']} | {r['stop']} | {r['exit']} | {fmt(r['train'])} | {fmt(r['test'])} |")

    # ---- stage 2: filters, one at a time, then greedy forward selection on TRAIN
    lines += ["", "## Stage 2: effect of each filter (added alone to the best base of each setup)", "",
              "| Setup | Filter | TRAIN | TEST |", "|---|---|---|---|"]
    finalists = []
    for setup in SETUPS:
        b = best_base[setup]
        if b["score"] <= -9:
            continue
        lines.append(f"| {setup} | (none) | {fmt(b['train'])} | {fmt(b['test'])} |")
        for fk in FILTERS:
            p = replace(b["params"], filters=fk)
            tr_s, te_s = both(p)
            lines.append(f"| {setup} | {fk} | {fmt(tr_s)} | {fmt(te_s)} |")
        chosen, cur = [], b
        while True:
            cands = []
            for fk in FILTERS:
                if fk in chosen:
                    continue
                p = replace(b["params"], filters=",".join(chosen + [fk]))
                tr_s, te_s = both(p)
                cands.append(dict(params=p, train=tr_s, test=te_s, score=score(tr_s), add=fk))
            if not cands:
                break
            nxt = max(cands, key=lambda r: r["score"])
            if nxt["score"] <= cur["score"] + 0.02:  # must improve TRAIN expectancy clearly
                break
            chosen.append(nxt["add"])
            cur = nxt
            log.info("stage2 %s + %s: train %s", setup, chosen, fmt(cur["train"]))
        finalists.append(dict(setup=setup, filters=chosen, params=cur["params"], train=cur["train"], test=cur["test"],
                              score=cur["score"]))
        log.info("stage2 %s done (%.0fs)", setup, time.time() - t0)

    lines += ["", "## Stage 3: filters chosen on TRAIN, then tested", "",
              "| Setup | Filters (greedy, TRAIN only) | TRAIN | TEST |", "|---|---|---|---|"]
    for f in sorted(finalists, key=lambda r: r["score"], reverse=True):
        lines.append(f"| {f['setup']} | {', '.join(f['filters']) or '-'} | {fmt(f['train'])} | {fmt(f['test'])} |")

    # ---- stage 4: portfolio backtest for finalists (8 slots, 0.5% cost per side, T+2)
    lines += ["", "## Stage 4: portfolio backtest (8 slots)", "",
              "| Setup | Filters | Period | CAGR | Max DD | DSEX CAGR | Trades | Win | Avg R | Target hit |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    port = []
    for f in sorted(finalists, key=lambda r: r["score"], reverse=True):
        for lbl, (lo, hi) in (("TRAIN", TRAIN), ("TEST", TEST)):
            _, tr, m = st.portfolio(f["params"], lo, hi)
            port.append(dict(setup=f["setup"], period=lbl, m=m))
            lines.append(f"| {f['setup']} | {', '.join(f['filters']) or '-'} | {lbl} | {m['cagr']*100:.1f}% | "
                         f"{m['max_drawdown']*100:.0f}% | {m['dsex_cagr']*100:.1f}% | {m['trades']} | "
                         f"{m.get('win_rate', 0)*100:.0f}% | {m.get('avg_r', 0):+.2f} | {m.get('target_rate', 0)*100:.0f}% |")

    # reference: the current live rule (momentum, 3 ATR stop, trailing exit, no cap)
    cur_live = Params(setup="momentum", regime="dsex_ema50_cal", stop_atr=3.0, exit_mode="trail", trail_atr=3.0,
                      max_hold=80, max_stop_pct=1.0)
    ref = [f"| current live rule | {lbl} | {fmt(s)} |" for lbl, s in zip(("TRAIN", "TEST"), both(cur_live))]
    lines = ["| Rule | Period | Signal-level stats |", "|---|---|---|"] + ref + [""] + lines

    md = "# Study: stop <= 10%, reward:risk >= 3, win-rate filters\n\n" + "\n".join(lines) + "\n"
    REPORTS.mkdir(exist_ok=True)
    stamp = date.today().strftime("%Y%m%d")
    (REPORTS / f"rr_study_{stamp}.md").write_text(md, encoding="utf-8")
    (REPORTS / f"rr_study_{stamp}.json").write_text(json.dumps(dict(
        finalists=[dict(f, params=f["params"].to_dict()) for f in finalists], portfolio=port), default=float, indent=1))
    print(md)
    log.info("done in %.0fs", time.time() - t0)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", stream=sys.stdout)
    if "--local" in sys.argv:
        from . import localdata
        localdata.use_local()
    main()
