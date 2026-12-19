-- Stock screener schema. Safe to run repeatedly.

CREATE TABLE IF NOT EXISTS instruments (
    code            text PRIMARY KEY,
    name            text,
    sector          text,
    category        text,
    isin            text,
    sme             boolean,
    spot            boolean,
    nav             numeric,
    eps             numeric,
    total_shares    numeric,
    public_pct      numeric,
    circuit_up      numeric,
    circuit_down    numeric,
    floor_price     numeric,
    yearly_high     numeric,
    yearly_low      numeric,
    source_updated  timestamp,
    synced_at       timestamptz NOT NULL DEFAULT now()
);

-- Adjusted daily bars (Stocknow adjusted=true). DSEX index stored with code 'DSEX'.
CREATE TABLE IF NOT EXISTS daily_prices (
    code    text    NOT NULL,
    d       date    NOT NULL,
    open    numeric NOT NULL,
    high    numeric NOT NULL,
    low     numeric NOT NULL,
    close   numeric NOT NULL,
    volume  bigint  NOT NULL,
    PRIMARY KEY (code, d)
);
CREATE INDEX IF NOT EXISTS daily_prices_d ON daily_prices (d);

-- Raw intraday snapshot of data-matrix taken by the signal job.
CREATE TABLE IF NOT EXISTS live_snapshots (
    taken_at  timestamptz NOT NULL,
    code      text NOT NULL,
    open      numeric, high numeric, low numeric, close numeric, ycp numeric,
    volume    bigint, value numeric, trades integer,
    source_updated timestamp,
    PRIMARY KEY (taken_at, code)
);

CREATE TABLE IF NOT EXISTS signals (
    id          bigserial PRIMARY KEY,
    run_at      timestamptz NOT NULL DEFAULT now(),
    trade_date  date NOT NULL,
    code        text NOT NULL,
    action      text NOT NULL CHECK (action IN ('BUY','SELL','HOLD','WATCH')),
    score       numeric,
    price       numeric,
    stop_loss   numeric,
    target      numeric,
    strategy    text,
    reasons     jsonb,
    is_live     boolean NOT NULL DEFAULT true
);
CREATE INDEX IF NOT EXISTS signals_trade_date ON signals (trade_date DESC);

CREATE TABLE IF NOT EXISTS holdings (
    id          bigserial PRIMARY KEY,
    code        text NOT NULL,
    qty         integer NOT NULL CHECK (qty > 0),
    avg_price   numeric NOT NULL,
    buy_date    date NOT NULL,
    notes       text,
    closed      boolean NOT NULL DEFAULT false,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS devices (
    token       text PRIMARY KEY,
    created_at  timestamptz NOT NULL DEFAULT now(),
    last_seen   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS job_runs (
    id          bigserial PRIMARY KEY,
    job         text NOT NULL,
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    status      text,
    info        jsonb
);

CREATE TABLE IF NOT EXISTS backtest_runs (
    id          bigserial PRIMARY KEY,
    created_at  timestamptz NOT NULL DEFAULT now(),
    strategy    text NOT NULL,
    params      jsonb,
    period      text,
    metrics     jsonb
);

ALTER TABLE holdings ADD COLUMN IF NOT EXISTS setup text;
