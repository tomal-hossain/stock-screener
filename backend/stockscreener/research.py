"""Strategy research with walk-forward validation.

Selection procedure ("select"), applied to any training window:
  1. For each setup, try a grid of regime filters and exits (fixed stop/target, or stop + trailing SELL).
  2. Score each config by its WORSE half of the window (consistency over peak performance).
  3. Combine setups that score positive (sharing portfolio slots) and keep the best combination.

Walk-forward: for each year Y from 2019 on, run `select` on 2016..Y-1 only and trade year Y with the
result. Chaining those years gives an honest out-of-sample record of the whole process.
The live configuration is `select` on all data, saved to state/strategy.json.

Writes reports/backtest_<date>.json and .md.
"""
from __future__ import annotations

import itertools
import json
import logging
import time
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
from psycopg.types.json import Jsonb

from . import backtest, config, db, strategy
from .strategy import Params

log = logging.getLogger(__name__)
START = "2016-01-01"
WF_FIRST_YEAR = 2019
REPORTS = Path(config.STATE_DIR).parent / "reports"
SETUP_LIST = ["momentum", "breakout", "pullback", "base_breakout", "composite"]
SLOTS = 8


def load():
    uni = strategy.universe(config.CATEGORIES)
    prices = db.load_prices(list(uni.code) + [config.INDEX_CODE], start=config.HISTORY_START)
    t = time.time()
    feats, idx_f = strategy.build_panel(prices, config.INDEX_CODE)
    log.info("Features for %d stocks in %.0fs", len(feats), time.time() - t)
    return feats, idx_f, backtest.to_arrays(feats, idx_f)


def grid(setup: str, quick=False):
    """Only configurations that follow the user's risk rules: stop <= 10% (enforced in strategy), a target of
    at least 3R, optionally locking profit with a trailing stop once 2R up."""
    hold = 20 if setup == "seasonal" else 80
    regimes = ["dsex_ema50", "dsex_ema50_breadth"] if quick else ["none", "dsex_ema50", "dsex_ema50_cal", "dsex_ema50_breadth"]
    for reg in regimes:
        for filt in ("", "trend"):
            for st in ((2.0,) if quick else (2.0, 3.0)):
                for tr in ((3.0, 5.0) if quick else (3.0, 4.0, 5.0)):
                    for lock in (0.0, 2.0):
                        yield Params(setup=setup, regime=reg, filters=filt, stop_atr=st, target_r=tr, lock_r=lock,
                                     trail_atr=3.0, max_hold=hold, max_positions=SLOTS)


def objective(m: dict, min_trades=15) -> float:
    if m.get("trades", 0) < min_trades:
        return -9.0
    return m["mar"] + 0.25 * m["sharpe"]


def _clean(m: dict) -> dict:
    out = {}
    for k, v in m.items():
        if isinstance(v, (float, np.floating)):
            v = None if not np.isfinite(v) else round(float(v), 4)
        out[k] = v
    return out


class Lab:
    def __init__(self, quick=False):
        self.quick = quick
        self.feats, self.idx_f, self.arr = load()
        self._legs = {}

    def leg(self, p: Params) -> backtest.Leg:
        key = (p.setup, p.regime, p.min_score, p.filters, p.stop_mode, p.stop_atr, p.max_stop_pct)  # all entry inputs
        if key not in self._legs:
            self._legs[key] = backtest.Leg(self.feats, self.arr, self.idx_f, p)
        lg = self._legs[key]
        clone = object.__new__(backtest.Leg)
        clone.entries, clone.rank, clone.p = lg.entries, lg.rank, p
        return clone

    def run(self, params: list[Params], start, end):
        return backtest.run(self.arr, [self.leg(p) for p in params], start, end, max_positions=SLOTS)

    def metrics_window(self, eq, tr, lo, hi):
        e = eq.loc[lo:hi]
        if len(e) < 20:
            return {}
        t = tr[(tr.exit_date >= e.index[0]) & (tr.exit_date <= e.index[-1])] if len(tr) else tr
        i0, i1 = self.arr.dates.searchsorted(e.index[0]), self.arr.dates.searchsorted(e.index[-1]) + 1
        return backtest.metrics(e, t, self.arr.idx_close[i0:i1])

    def robust(self, eq, tr, start, end) -> float:
        s, e = pd.Timestamp(start), pd.Timestamp(end)
        mid = s + (e - s) / 2
        return min(objective(self.metrics_window(eq, tr, s, mid)),
                   objective(self.metrics_window(eq, tr, mid + pd.Timedelta(days=1), e)))

    def select(self, start, end) -> dict:
        """Choose setups + parameters using only data in [start, end]."""
        best = {}
        for setup in SETUP_LIST:
            rows = []
            for p in grid(setup, self.quick):
                eq, tr, m = self.run([p], start, end)
                rows.append((self.robust(eq, tr, start, end), p, m))
            rows.sort(key=lambda r: r[0], reverse=True)
            best[setup] = rows[0]
        good = [s for s in sorted(best, key=lambda s: best[s][0], reverse=True) if best[s][0] > 0][:4]
        cands = []
        for r in range(1, len(good) + 1):
            for subset in itertools.combinations(good, r):
                ps = [best[s][1] for s in subset]
                eq, tr, m = self.run(ps, start, end)
                cands.append((self.robust(eq, tr, start, end), list(subset), ps, m))
        cands.sort(key=lambda c: c[0], reverse=True)
        per_setup = {s: dict(robust=round(best[s][0], 3), params=best[s][1].to_dict(), metrics=_clean(best[s][2])) for s in best}
        if not cands:
            return dict(setups=[], legs=[], robust=None, per_setup=per_setup)
        score, subset, ps, m = cands[0]
        return dict(setups=subset, legs=[p.to_dict() for p in ps], robust=round(score, 3), metrics=_clean(m), per_setup=per_setup)


def _params(legs):
    return [Params(**{k: v for k, v in d.items() if k in Params.__dataclass_fields__}) for d in legs]


def main(quick=False):
    t0 = time.time()
    lab = Lab(quick)
    last = lab.arr.dates[-1]

    # ---- walk-forward
    folds, segs, wf_trades = [], [], []
    for year in range(WF_FIRST_YEAR, last.year + 1):
        sel = lab.select(START, f"{year - 1}-12-31")
        y0, y1 = f"{year}-01-01", f"{year}-12-31"
        if sel["legs"]:
            eq, tr, m = lab.run(_params(sel["legs"]), y0, y1)
        else:  # nothing passed: stay in cash
            idx = lab.arr.dates[(lab.arr.dates >= y0) & (lab.arr.dates <= y1)]
            eq, tr = pd.Series(1_000_000.0, index=idx), pd.DataFrame()
        segs.append(eq / eq.iloc[0])
        if len(tr):
            wf_trades.append(tr)
        i0, i1 = lab.arr.dates.searchsorted(eq.index[0]), lab.arr.dates.searchsorted(eq.index[-1]) + 1
        dsex = lab.arr.idx_close[i0:i1]
        folds.append(dict(year=year, setups=sel["setups"], legs=sel["legs"], train_robust=sel["robust"],
                          ret=round(float(eq.iloc[-1] / eq.iloc[0] - 1), 4), dsex=round(float(dsex[-1] / dsex[0] - 1), 4),
                          trades=int(len(tr)), max_dd=round(backtest._max_dd(eq), 4)))
        log.info("WF %d: %s ret=%.1f%% dsex=%.1f%% trades=%d (%.0fs)", year, sel["setups"], folds[-1]["ret"] * 100,
                 folds[-1]["dsex"] * 100, len(tr), time.time() - t0)
    chained, level = [], 1.0
    for s in segs:
        chained.append(s * level)
        level = float(chained[-1].iloc[-1])
    wf_eq = pd.concat(chained) * 1_000_000
    wf_eq = wf_eq[~wf_eq.index.duplicated()]
    wf_tr = pd.concat(wf_trades, ignore_index=True) if wf_trades else pd.DataFrame()
    i0 = lab.arr.dates.searchsorted(wf_eq.index[0])
    wf_m = _clean(backtest.metrics(wf_eq, wf_tr, lab.arr.idx_close[i0:i0 + len(wf_eq)]))

    # ---- live configuration: same procedure on all data
    live = lab.select(START, str(last.date()))
    live_full = {}
    if live["legs"]:
        live_full = _clean(lab.run(_params(live["legs"]), START, None)[2])

    out = dict(created=str(date.today()), method="walk-forward", universe=len(lab.feats),
               walk_forward=dict(metrics=wf_m, folds=folds,
                                 equity=[[str(d.date()), round(float(v), 0)] for d, v in wf_eq.iloc[::5].items()],
                                 trades=wf_tr.assign(entry_date=wf_tr.entry_date.astype(str), exit_date=wf_tr.exit_date.astype(str)).round(4).to_dict("records") if len(wf_tr) else []),
               live=dict(setups=live["setups"], legs=live["legs"], robust=live["robust"], in_sample=live_full, per_setup=live["per_setup"]),
               dsex=[[str(d.date()), round(float(v), 2)] for d, v in lab.idx_f.close.loc[f"{WF_FIRST_YEAR}-01-01":].iloc[::5].items()])
    # fields used by the app's Backtest page
    out["train_period"] = [START, str(last.date())]
    out["test_period"] = [f"{WF_FIRST_YEAR}-01-01", str(last.date())]
    out["chosen"] = dict(setups=live["setups"], max_positions=SLOTS, train=live_full, test=wf_m)
    out["per_setup"] = [dict(params=v["params"], train=v["metrics"], test={}) for v in live["per_setup"].values()]

    REPORTS.mkdir(parents=True, exist_ok=True)
    stamp = date.today().strftime("%Y%m%d")
    (REPORTS / f"backtest_{stamp}.json").write_text(json.dumps(out, default=str))
    (REPORTS / f"backtest_{stamp}.md").write_text(render_md(out))
    if live["legs"]:
        config.STATE_DIR.mkdir(parents=True, exist_ok=True)
        (config.STATE_DIR / "strategy.json").write_text(json.dumps(
            dict(legs=live["legs"], max_positions=SLOTS, chosen=str(date.today()), walk_forward=wf_m), indent=2))
    with db.connect() as conn:
        conn.execute("INSERT INTO backtest_runs (strategy, params, period, metrics) VALUES (%s,%s,%s,%s)",
                     ("+".join(live["setups"]) or "cash", Jsonb(dict(legs=live["legs"])), "walk-forward",
                      Jsonb(dict(walk_forward=wf_m, in_sample=live_full))))
    print(render_md(out))
    log.info("research done in %.0fs", time.time() - t0)


def _pct(x):
    return "-" if x is None else f"{x * 100:.1f}%"


def render_md(o: dict) -> str:
    wf = o["walk_forward"]
    m = wf["metrics"]
    L = [f"# Backtest {o['created']} (walk-forward)", "",
         f"Universe: {o['universe']} A/B stocks, no mutual funds/bonds. Costs 0.5% per side, T+2, max {SLOTS} positions.",
         "Each year is traded with rules chosen only from earlier years.", "",
         f"**Out-of-sample {o['test_period'][0]}..{o['test_period'][1]}: CAGR {_pct(m.get('cagr'))} vs DSEX {_pct(m.get('dsex_cagr'))}, "
         f"max drawdown {_pct(m.get('max_drawdown'))} (DSEX {_pct(m.get('dsex_max_drawdown'))}), Sharpe {m.get('sharpe') or 0:.2f}, "
         f"{m.get('trades', 0)} trades, win {_pct(m.get('win_rate'))}, avg win {_pct(m.get('avg_win'))}, avg loss {_pct(m.get('avg_loss'))}, "
         f"profit factor {(m.get('profit_factor') or 0):.2f}**", "",
         "| Year | Setups used (chosen from earlier years) | Return | DSEX | Max DD | Trades |", "|---|---|---|---|---|---|"]
    for f in wf["folds"]:
        L.append(f"| {f['year']} | {' + '.join(f['setups']) or 'cash'} | {_pct(f['ret'])} | {_pct(f['dsex'])} | {_pct(f['max_dd'])} | {f['trades']} |")
    lv = o["live"]
    L += ["", f"## Live configuration (selected on all data): {' + '.join(lv['setups']) or 'none'}", ""]
    for d in lv["legs"]:
        ex = (f"stop {d['stop_atr']}×ATR (max 10%), target {d['target_r']}R"
              + (f", trail {d['trail_atr']}×ATR after +{d['lock_r']}R" if d.get("lock_r") else "") + f" (review after {d['max_hold']} days)")
        L.append(f"- **{d['setup']}**{' + ' + d['filters'] if d.get('filters') else ''}: regime={d['regime']}; {ex}")
    L += ["", "In-sample (all data, optimistic): " + (f"CAGR {_pct(lv['in_sample'].get('cagr'))}, max DD {_pct(lv['in_sample'].get('max_drawdown'))}" if lv["in_sample"] else "-"),
          "", "Best config per setup on all data (robust score = worse half):", ""]
    for s, v in lv["per_setup"].items():
        mm = v["metrics"]
        L.append(f"- {s}: robust {v['robust']}, CAGR {_pct(mm.get('cagr'))}, DD {_pct(mm.get('max_drawdown'))}, PF {(mm.get('profit_factor') or 0):.2f}, trades {mm.get('trades', 0)}")
    return "\n".join(L) + "\n"
