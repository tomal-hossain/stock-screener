from contextlib import contextmanager
from pathlib import Path

import pandas as pd
import psycopg

from . import config


@contextmanager
def connect():
    with psycopg.connect(config.DATABASE_URL) as conn:
        yield conn


def migrate():
    sql = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    with connect() as conn:
        conn.execute(sql)


def read_df(sql: str, params=None) -> pd.DataFrame:
    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        cols = [c.name for c in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=cols)


def load_prices(codes=None, start=None) -> pd.DataFrame:
    """Daily bars as a long DataFrame: code, d, open, high, low, close, volume (floats)."""
    where, params = [], []
    if codes is not None:
        where.append("code = ANY(%s)")
        params.append(list(codes))
    if start is not None:
        where.append("d >= %s")
        params.append(start)
    sql = "SELECT code, d, open, high, low, close, volume FROM daily_prices"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY code, d"
    df = read_df(sql, params)
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = df[c].astype(float)
    df["d"] = pd.to_datetime(df["d"])
    return df


class JobRun:
    """Records a job's start/end in job_runs."""

    def __init__(self, job: str):
        self.job, self.id, self.info = job, None, {}

    def __enter__(self):
        with connect() as conn:
            self.id = conn.execute("INSERT INTO job_runs (job) VALUES (%s) RETURNING id", (self.job,)).fetchone()[0]
        return self

    def __exit__(self, exc_type, exc, tb):
        status = "ok" if exc is None else f"error: {exc_type.__name__}: {exc}"
        with connect() as conn:
            conn.execute(
                "UPDATE job_runs SET finished_at = now(), status = %s, info = %s WHERE id = %s",
                (status[:500], psycopg.types.json.Jsonb(self.info), self.id),
            )
        return False
