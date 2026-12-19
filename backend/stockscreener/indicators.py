"""Technical indicators on a single stock's daily bars.

Input: DataFrame indexed by date with open, high, low, close, volume (floats), oldest first.
All indicators only use data up to and including each row (no look-ahead).
"""
import numpy as np
import pandas as pd


def adjust_gaps(df: pd.DataFrame, limit: float = 0.11) -> pd.DataFrame:
    """Back-adjust price jumps that circuit limits make impossible in normal trading (|open/prev close - 1| > limit).
    These are corporate actions (bonus/rights/splits) that the source did not adjust. All earlier bars are scaled
    so the gap disappears; volume is scaled inversely."""
    df = clip_bad_prints(df.copy())
    gap = df["open"] / df["close"].shift() - 1
    jumps = gap[gap.abs() > limit]
    if jumps.empty:
        return df
    factor = pd.Series(1.0, index=df.index)
    for d, g in jumps.items():
        factor[df.index < d] *= 1 + g
    for c in ("open", "high", "low", "close"):
        df[c] = df[c] * factor
    df["volume"] = df["volume"] / factor
    return df


def clip_bad_prints(df: pd.DataFrame, band: float = 0.11) -> pd.DataFrame:
    """Clip intraday low/high to the circuit band around the previous close (odd-lot / erroneous prints like
    a low of 3.00 on a 32.10 stock). Days that open outside the band (record dates) are left alone."""
    pc = df["close"].shift()
    normal = (df["open"] / pc - 1).abs() <= band
    lo_floor = np.minimum(pc * (1 - band), df[["open", "close"]].min(axis=1))
    hi_cap = np.maximum(pc * (1 + band), df[["open", "close"]].max(axis=1))
    df.loc[normal, "low"] = np.maximum(df.loc[normal, "low"], lo_floor[normal])
    df.loc[normal, "high"] = np.minimum(df.loc[normal, "high"], hi_cap[normal])
    return df


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def wilder(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up, dn = wilder(d.clip(lower=0), n), wilder(-d.clip(upper=0), n)
    rs = up / dn.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(100.0).where(up.notna())


def true_range(df: pd.DataFrame) -> pd.Series:
    pc = df["close"].shift()
    return pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return wilder(true_range(df), n)


def adx(df: pd.DataFrame, n: int = 14):
    up = df["high"].diff()
    dn = -df["low"].diff()
    plus_dm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    tr = wilder(true_range(df), n)
    pdi = 100 * wilder(plus_dm, n) / tr
    mdi = 100 * wilder(minus_dm, n) / tr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return wilder(dx, n), pdi, mdi


def macd(close: pd.Series, fast=12, slow=26, sig=9):
    line = ema(close, fast) - ema(close, slow)
    signal = ema(line, sig)
    return line, signal, line - signal


def bollinger(close: pd.Series, n=20, k=2.0):
    mid = close.rolling(n).mean()
    sd = close.rolling(n).std(ddof=0)
    upper, lower = mid + k * sd, mid - k * sd
    width = (upper - lower) / mid
    pctb = (close - lower) / (upper - lower).replace(0, np.nan)
    return mid, upper, lower, width, pctb


def stoch_rsi(close: pd.Series, n=14, k=3, d=3):
    r = rsi(close, n)
    lo, hi = r.rolling(n).min(), r.rolling(n).max()
    st = 100 * (r - lo) / (hi - lo).replace(0, np.nan)
    kline = st.rolling(k).mean()
    return kline, kline.rolling(d).mean()


def mfi(df: pd.DataFrame, n=14) -> pd.Series:
    tp = (df["high"] + df["low"] + df["close"]) / 3
    mf = tp * df["volume"]
    pos = mf.where(tp > tp.shift(), 0.0).rolling(n).sum()
    neg = mf.where(tp < tp.shift(), 0.0).rolling(n).sum()
    return 100 - 100 / (1 + pos / neg.replace(0, np.nan))


def obv(df: pd.DataFrame) -> pd.Series:
    return (np.sign(df["close"].diff()).fillna(0) * df["volume"]).cumsum()


def supertrend(df: pd.DataFrame, n=10, mult=3.0):
    """Returns (line, direction) where direction is +1 uptrend / -1 downtrend."""
    a = atr(df, n).to_numpy()
    hl2 = ((df["high"] + df["low"]) / 2).to_numpy()
    close = df["close"].to_numpy()
    ub, lb = hl2 + mult * a, hl2 - mult * a
    m = len(df)
    fub, flb = np.full(m, np.nan), np.full(m, np.nan)
    line, direction = np.full(m, np.nan), np.zeros(m)
    for i in range(m):
        if np.isnan(a[i]):
            continue
        if i == 0 or np.isnan(fub[i - 1]):
            fub[i], flb[i], direction[i] = ub[i], lb[i], 1
        else:
            fub[i] = ub[i] if (ub[i] < fub[i - 1] or close[i - 1] > fub[i - 1]) else fub[i - 1]
            flb[i] = lb[i] if (lb[i] > flb[i - 1] or close[i - 1] < flb[i - 1]) else flb[i - 1]
            if direction[i - 1] == 1:
                direction[i] = -1 if close[i] < flb[i] else 1
            else:
                direction[i] = 1 if close[i] > fub[i] else -1
        line[i] = flb[i] if direction[i] == 1 else fub[i]
    return pd.Series(line, index=df.index), pd.Series(direction, index=df.index)


def candles(df: pd.DataFrame) -> pd.DataFrame:
    o, h, l, c = df["open"], df["high"], df["low"], df["close"]
    body = (c - o).abs()
    rng = (h - l).replace(0, np.nan)
    lower_wick = pd.concat([o, c], axis=1).min(axis=1) - l
    upper_wick = h - pd.concat([o, c], axis=1).max(axis=1)
    po, pc = o.shift(), c.shift()
    out = pd.DataFrame(index=df.index)
    out["bull_engulf"] = (c > o) & (pc < po) & (c >= po) & (o <= pc)
    out["bear_engulf"] = (c < o) & (pc > po) & (o >= pc) & (c <= po)
    out["hammer"] = (lower_wick >= 2 * body) & (upper_wick <= body) & (body / rng < 0.4)
    out["shooting_star"] = (upper_wick >= 2 * body) & (lower_wick <= body) & (body / rng < 0.4)
    out["close_pos"] = (c - l) / rng  # 1 = closed at high
    return out


def compute(df: pd.DataFrame, index_close: pd.Series | None = None) -> pd.DataFrame:
    """All features for one stock. `index_close` is DSEX close aligned by date (optional)."""
    f = df[["open", "high", "low", "close", "volume"]].copy()
    c, v = f["close"], f["volume"]
    for n in (9, 20, 50, 100, 200):
        f[f"ema{n}"] = ema(c, n)
    f["rsi"] = rsi(c, 14)
    f["atr"] = atr(f, 14)
    f["atr_pct"] = f["atr"] / c
    f["adx"], f["pdi"], f["mdi"] = adx(f, 14)
    f["macd"], f["macd_sig"], f["macd_hist"] = macd(c)
    f["bb_mid"], f["bb_up"], f["bb_lo"], f["bb_width"], f["bb_pctb"] = bollinger(c)
    f["bb_width_pct"] = f["bb_width"].rolling(120, min_periods=60).rank(pct=True)
    f["stoch_k"], f["stoch_d"] = stoch_rsi(c)
    f["mfi"] = mfi(f)
    f["obv"] = obv(f)
    f["obv_ema"] = ema(f["obv"], 20)
    f["st_line"], f["st_dir"] = supertrend(f, 10, 3.0)
    f["vol_avg20"] = v.rolling(20).mean()
    f["vol_ratio"] = v / f["vol_avg20"].shift()
    f["turnover"] = c * v
    f["turnover_avg20"] = f["turnover"].rolling(20).mean()
    f["hi20"] = f["high"].rolling(20).max().shift()
    f["hi55"] = f["high"].rolling(55).max().shift()
    f["lo20"] = f["low"].rolling(20).min().shift()
    f["roc20"] = c.pct_change(20)
    f["roc63"] = c.pct_change(63)
    f["ret1"] = c.pct_change()
    # "Frozen" days: many unchanged closes recently (floor-price periods, halted stocks)
    f["flat_days20"] = (c.diff() == 0).rolling(20).sum()
    # --- trend-template / structure features
    for n in (50, 150, 200):
        f[f"sma{n}"] = c.rolling(n).mean()
    f["sma200_slope"] = f["sma200"] / f["sma200"].shift(21) - 1     # 1-month change of the 200-day average
    f["hi252"] = f["high"].rolling(252, min_periods=120).max()
    f["lo252"] = f["low"].rolling(252, min_periods=120).min()
    f["swing_lo"] = f["low"].rolling(10).min()                       # recent swing low, for structure stops
    # --- base / contraction features (strategy B): ranges measured up to yesterday, so today can break out
    hi10, lo10 = f["high"].rolling(10).max().shift(), f["low"].rolling(10).min().shift()
    f["pivot10"] = hi10                                               # top of the last 10 days: breakout level
    f["rng10"] = (hi10 - lo10) / c.shift()                            # width of the last 10 days
    f["rng60"] = (f["high"].rolling(60).max().shift() - f["low"].rolling(60).min().shift()) / c.shift()
    f["hi252_prev"] = f["high"].rolling(252, min_periods=120).max().shift()
    down_vol = v.where(c.diff() < 0, 0.0)
    f["down_vol_max10"] = down_vol.rolling(10).max().shift()          # biggest down-day volume, last 10 days
    f["atr_pct50"] = f["atr_pct"].rolling(50).mean()
    # --- launchpad pattern: first move -> correction -> tightening base -> 10/20/30 averages converge -> breakout
    f["ema10"], f["ema30"] = ema(c, 10), ema(c, 30)
    hi60 = f["high"].rolling(60).max().shift()                       # base high (up to yesterday)
    f["first_move"] = hi60 / f["low"].rolling(100).min().shift(20) - 1  # advance into the base high
    f["base_depth"] = 1 - f["low"].rolling(20).min().shift() / hi60  # deepest pullback from that high
    f["days_since_hi"] = f["high"].shift().rolling(60).apply(lambda x: 59 - np.argmax(x), raw=True)
    mas = pd.concat([f["ema10"], f["ema20"], f["ema30"]], axis=1)
    f["ma_spread"] = (mas.max(axis=1) - mas.min(axis=1)) / c          # how tightly the 10/20/30 averages are bunched
    f["vol_dry"] = v.rolling(10).mean().shift() / v.rolling(50).mean().shift()  # < 1: volume drying up in the base
    f["atr_trend"] = f["atr"].shift() / f["atr"].shift(20)            # < 1: daily ranges shrinking
    f["ext_atr"] = (c - f["ema20"]) / f["atr"]                       # how far price is stretched above EMA20
    up_v = v.where(c.diff() > 0, 0.0).rolling(50).sum()
    dn_v = v.where(c.diff() < 0, 0.0).rolling(50).sum()
    f["updown_vol"] = up_v / dn_v.replace(0, np.nan)                 # > 1: more volume on up days (accumulation)
    mfm = ((c - f["low"]) - (f["high"] - c)) / (f["high"] - f["low"]).replace(0, np.nan)
    f["cmf"] = (mfm.fillna(0) * v).rolling(20).sum() / v.rolling(20).sum().replace(0, np.nan)  # Chaikin money flow
    f["bbw_min10"] = f["bb_width_pct"].shift().rolling(10).min()       # lowest band-width percentile of the last 10 days
    if index_close is not None:
        ic = index_close.reindex(f.index).ffill()
        f["rs63"] = f["roc63"] - ic.pct_change(63)
    f = f.join(candles(f))
    return f
