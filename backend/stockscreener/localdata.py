"""Offline research without PostgreSQL: cache Stocknow history in data_cache/ and serve it in the
same shape as db.load_prices / strategy.universe.

    python -m stockscreener.localdata fetch      # download (about 20 min, resumable)
    python -m stockscreener.localdata status
Research code calls `use_local()` first to point db/strategy at the cache.
"""
from __future__ import annotations

import logging
import pickle
import sys
from datetime import date
from pathlib import Path

import pandas as pd

from . import config

CACHE = Path(__file__).resolve().parents[2] / "data_cache"
log = logging.getLogger(__name__)


def _bars_file(code: str) -> Path:
    return CACHE / "bars" / f"{code}.pkl"


def fetch(force=False):
    from .stocknow import StocknowClient
    from .strategy import EXCLUDED_SECTOR_WORDS

    client = StocknowClient()
    (CACHE / "bars").mkdir(parents=True, exist_ok=True)
    matrix = client.data_matrix()
    inst = pd.DataFrame([{k: x.get(k) for k in ("code", "name", "sector", "category", "sme")} for x in matrix])
    inst["sme"] = inst["sme"].fillna(False).astype(bool)
    inst.to_pickle(CACHE / "instruments.pkl")
    sec = inst["sector"].fillna("").str.lower()
    keep = inst[inst.category.isin(config.CATEGORIES) & ~inst.sme & ~sec.apply(lambda s: any(w in s for w in EXCLUDED_SECTOR_WORDS))]
    codes = [config.INDEX_CODE] + sorted(keep.code)
    since = date.fromisoformat(config.HISTORY_START)
    for i, code in enumerate(codes):
        f = _bars_file(code)
        if f.exists() and not force:
            continue
        try:
            rows = client.history(code, since=since)
        except Exception as e:  # keep going; rerun to retry
            log.error("%s failed: %s", code, e)
            continue
        f.write_bytes(pickle.dumps(rows))
        log.info("%d/%d %s: %d bars", i + 1, len(codes), code, len(rows))


def load_prices(codes=None, start=None) -> pd.DataFrame:
    frames = []
    for f in sorted((CACHE / "bars").glob("*.pkl")):
        code = f.stem
        if codes is not None and code not in codes:
            continue
        rows = pickle.loads(f.read_bytes())
        if not rows:
            continue
        df = pd.DataFrame(rows, columns=["d", "open", "high", "low", "close", "volume"])
        df.insert(0, "code", code)
        frames.append(df)
    df = pd.concat(frames, ignore_index=True)
    df = df[df.close > 0]
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = df[c].astype(float)
    df["d"] = pd.to_datetime(df["d"])
    if start is not None:
        df = df[df.d >= pd.Timestamp(start)]
    return df.sort_values(["code", "d"]).reset_index(drop=True)


def universe(categories=("A", "B")) -> pd.DataFrame:
    from .strategy import EXCLUDED_SECTOR_WORDS
    inst = pd.read_pickle(CACHE / "instruments.pkl")
    inst = inst[inst.category.isin(categories) & ~inst.sme]
    sec = inst["sector"].fillna("").str.lower()
    inst = inst[~sec.apply(lambda s: any(w in s for w in EXCLUDED_SECTOR_WORDS))]
    have = {f.stem for f in (CACHE / "bars").glob("*.pkl")}
    return inst[inst.code.isin(have)][["code", "name", "sector", "category"]].reset_index(drop=True)


def use_local():
    from . import db, strategy
    db.load_prices = load_prices
    strategy.universe = universe


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", stream=sys.stdout)
    if sys.argv[1:2] == ["fetch"]:
        fetch(force="--force" in sys.argv)
    else:
        n = len(list((CACHE / "bars").glob("*.pkl")))
        print(f"{n} cached series in {CACHE}")
