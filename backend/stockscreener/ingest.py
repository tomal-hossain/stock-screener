"""Load data from Stocknow into PostgreSQL."""
import logging
from datetime import date, datetime, timezone

from psycopg.types.json import Jsonb  # noqa: F401  (kept for callers)

from . import config, db
from .stocknow import StocknowClient

log = logging.getLogger(__name__)


def _f(x):
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def sync_instruments(client: StocknowClient, matrix: list[dict] | None = None) -> list[dict]:
    """Upsert instruments from data-matrix. Returns the raw matrix."""
    matrix = matrix if matrix is not None else client.data_matrix()
    rows = []
    for x in matrix:
        shares = _f(x.get("total_shares"))
        rows.append((
            x["code"], x.get("name"), x.get("sector"), x.get("category"), x.get("isin"),
            bool(x.get("sme")), bool(x.get("spot")), _f(x.get("nav")), _f(x.get("EPS")), shares,
            _f(x.get("public")), _f(x.get("circuit_up")), _f(x.get("circuit_down")), _f(x.get("floor")),
            _f(x.get("yearly_high")), _f(x.get("yearly_low")), x.get("updated_at"),
        ))
    with db.connect() as conn:
        conn.cursor().executemany(
            """INSERT INTO instruments (code,name,sector,category,isin,sme,spot,nav,eps,total_shares,public_pct,
                   circuit_up,circuit_down,floor_price,yearly_high,yearly_low,source_updated,synced_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
               ON CONFLICT (code) DO UPDATE SET name=EXCLUDED.name, sector=EXCLUDED.sector, category=EXCLUDED.category,
                   isin=EXCLUDED.isin, sme=EXCLUDED.sme, spot=EXCLUDED.spot, nav=EXCLUDED.nav, eps=EXCLUDED.eps,
                   total_shares=EXCLUDED.total_shares, public_pct=EXCLUDED.public_pct, circuit_up=EXCLUDED.circuit_up,
                   circuit_down=EXCLUDED.circuit_down, floor_price=EXCLUDED.floor_price, yearly_high=EXCLUDED.yearly_high,
                   yearly_low=EXCLUDED.yearly_low, source_updated=EXCLUDED.source_updated, synced_at=now()""",
            rows,
        )
    log.info("Synced %d instruments", len(rows))
    return matrix


def tracked_codes() -> list[str]:
    """A/B equities only: no SME, mutual funds or bonds (user decision)."""
    df = db.read_df(
        """SELECT code FROM instruments WHERE category = ANY(%s) AND NOT sme
           AND coalesce(sector,'') !~* '(mutual|bond|debenture|treasury)' ORDER BY code""",
        (list(config.CATEGORIES),),
    )
    return df["code"].tolist()


def upsert_bars(code: str, rows: list[tuple], replace: bool = False):
    rows = [r for r in rows if r[4] and r[4] > 0]  # drop zero-close bars
    if not rows:
        return 0
    with db.connect() as conn:
        if replace:
            conn.execute("DELETE FROM daily_prices WHERE code = %s", (code,))
        conn.cursor().executemany(
            """INSERT INTO daily_prices (code,d,open,high,low,close,volume) VALUES (%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (code,d) DO UPDATE SET open=EXCLUDED.open, high=EXCLUDED.high, low=EXCLUDED.low,
                   close=EXCLUDED.close, volume=EXCLUDED.volume""",
            [(code, *r) for r in rows],
        )
    return len(rows)


def backfill(codes: list[str] | None = None, since: str | None = None, skip_existing: bool = True):
    client = StocknowClient()
    since_d = date.fromisoformat(since or config.HISTORY_START)
    if codes is None:
        sync_instruments(client)
        codes = [config.INDEX_CODE] + tracked_codes()
    have = set()
    if skip_existing:
        have = set(db.read_df("SELECT code FROM daily_prices GROUP BY code HAVING min(d) <= %s", (since_d.replace(month=12, day=31),))["code"])
    with db.JobRun("backfill") as job:
        done = 0
        for i, code in enumerate(codes, 1):
            if code in have:
                continue
            try:
                n = upsert_bars(code, client.history(code, since=since_d), replace=True)
                done += 1
                log.info("[%d/%d] %s: %d bars", i, len(codes), code, n)
            except Exception as e:  # keep going; one bad ticker should not stop the load
                log.error("[%d/%d] %s failed: %s", i, len(codes), code, e)
                job.info.setdefault("failed", []).append(code)
        job.info["loaded"] = done


def eod_update():
    """After close: refresh the latest 400 bars per stock. If older bars changed (dividend/bonus
    re-adjustment), reload that stock's whole history."""
    client = StocknowClient()
    sync_instruments(client)
    codes = [config.INDEX_CODE] + tracked_codes()
    since_d = date.fromisoformat(config.HISTORY_START)
    with db.JobRun("eod") as job:
        reloaded, new = [], []
        for code in codes:
            try:
                page = client.history_page(code, 0)
                if not page:
                    continue
                old = db.read_df(
                    "SELECT d, close FROM daily_prices WHERE code=%s AND d >= %s AND d < %s",
                    (code, page[0][0], page[-1][0]),
                )
                if old.empty:
                    new.append(code)
                    upsert_bars(code, client.history(code, since=since_d), replace=True)
                    continue
                fresh = {r[0]: r[4] for r in page}
                drift = max(abs(float(c) - fresh[d]) / fresh[d] for d, c in zip(old["d"], old["close"]) if d in fresh) if len(old) else 0
                if drift > 0.005:
                    reloaded.append(code)
                    upsert_bars(code, client.history(code, since=since_d), replace=True)
                else:
                    upsert_bars(code, page)
            except Exception as e:
                log.error("eod %s failed: %s", code, e)
                job.info.setdefault("failed", []).append(code)
        job.info.update(reloaded=reloaded, new=new, count=len(codes))
        log.info("EOD done: %d codes, re-adjusted %s, new %s", len(codes), reloaded, new)


def snapshot(client: StocknowClient | None = None) -> tuple[datetime, list[dict]]:
    """Take a live data-matrix snapshot and store it."""
    client = client or StocknowClient()
    matrix = client.data_matrix()
    sync_instruments(client, matrix)
    taken = datetime.now(timezone.utc)
    with db.connect() as conn:
        conn.cursor().executemany(
            """INSERT INTO live_snapshots (taken_at,code,open,high,low,close,ycp,volume,value,trades,source_updated)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            [(taken, x["code"], _f(x.get("open")), _f(x.get("high")), _f(x.get("low")), _f(x.get("close")),
              _f(x.get("ycp")), int(x.get("volume") or 0), _f(x.get("value")), x.get("trades"), x.get("updated_at"))
             for x in matrix],
        )
    return taken, matrix
