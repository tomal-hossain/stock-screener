# DSE Stock Screener

A personal tool that suggests DSE (Dhaka Stock Exchange) stocks to buy, each with a stop-loss, and tells you when to sell the stocks you hold.

- **Data:** Stocknow API (paid personal subscription). Daily history is loaded from 2015.
- **Stocks covered:** A and B category only. SME, mutual funds and bonds are excluded (224 stocks).
- **Server:** Python, PostgreSQL and FastAPI on the Oracle VPS, in `/opt/stockscreener`.
- **App:** .NET MAUI (`net10.0-android`), in `app/StockScreenerApp`.

## Using it

1. **Signals tab:** tap **Get suggestions**. The server takes live prices from Stocknow and runs the analysis (about 20 seconds). It works best 20–30 minutes before the 14:30 close. The page shows:
   - **BUY:** price, a stop-loss to place right away, risk %, and the stock's track record for this calendar month (for information only).
   - **SELL / HOLD:** for stocks in your Holdings.
   - **Paused:** a setup fired, but the market filter is off. Either DSEX is below its 50-day average, or the current month has historically been weak.
2. **After you buy:** tap the BUY card, choose **I bought this**, and enter the quantity and price. Sell rules only work for stocks recorded in Holdings.
3. **After you sell:** in Holdings, tap the stock and choose **I sold it**.
4. **History:** past BUY signals and what happened afterwards.
5. **Backtest:** the research results.

The server also runs the analysis automatically on trading days at 14:10, so the list is ready when you open the app.

## Strategy in use

**Momentum in a Stage-2 uptrend, with fixed risk rules** (`backend/stockscreener/strategy.py`; parameters in `state/strategy.json`, chosen 2026-12-19):

- **Your risk rules** (enforced in code, `MAX_STOP_PCT` and `MIN_REWARD_RISK`):
  - stop-loss at most 10% below entry. A setup whose stop would be further away is skipped, not squeezed.
  - target at least 3× the risk (reward:risk 1:3 or better). The live setting is 5×.
- **Buy** when all of these are true:
  - RSI(14) > 60, the stock is up more than 6% over 20 days, the price is in the top 10% of its Bollinger Band range, and above its 50-day EMA
  - **Stage-2 uptrend filter:** price above the 50-, 150- and 200-day averages, stacked in that order; the 200-day average is rising; the price is at least 25% above its 52-week low and within 25% of its 52-week high
- **Filters:** 20-day average turnover of at least ৳50 lakh, price at least ৳10, not frozen, not locked at the upper circuit limit.
- **Market filters:** DSEX above its 50-day EMA, and at least 40% of stocks above their own 50-day EMA (market breadth).
- **Stop-loss:** entry − 2 × ATR(14), at most 10%. Place it as an order.
- **Target:** entry + 5 × (entry − stop). Place it as an order.
- **Locking in profit:** once the close is 2R above entry, the stop is raised to (highest close − 3 × ATR) and only ever moves up. The app shows the current stop for each holding.
- **Review** after 80 trading days if neither stop nor target was hit.
- **At most 2 new buys a day.** Extra setups appear under Watch as backups. Without this limit, the rule filled all 8 slots in one day when the market filter turned on (for example 7 bank and insurance buys on 7 Jan 2026), and a single dip stopped them all out together.
- **Position size:** up to 8 positions, about 12.5% of capital each.

### Research summary (December 2026)

Assumptions: 0.5% cost per side, no sale before T+2, and a stop-loss counts as hit when the day's low touches it. Rules were chosen on **2016–2021** only and then checked on **2022–2026**. Rerun with `python -m stockscreener.cli study` (add `--local` to use `data_cache/`).

| Rule | 2016–21 | 2022–26 | Max drawdown | Win rate | Average stop | Largest stop |
|---|---|---|---|---|---|---|
| **New rule (above)** | **10.0%/yr** | **11.5%/yr** | **−20%** | 37% | 7.2% | **10.0%** |
| Same, without the 2-buys-a-day limit | 9.8%/yr | 8.4%/yr | −21% | 36% | 7.2% | 10.0% |
| Previous rule (3 ATR stop, trailing exit, no target) | 16.1%/yr | 10.5%/yr | −31% | 34% | 11.9% | 23.7% |
| DSEX | 6.5%/yr | −3.8%/yr | −43% | | | |

New rule by year: 2016 +1%, 2017 +7%, 2018 −1%, 2019 0%, 2020 +10%, 2021 +49%, 2022 0%, 2023 +20%, 2024 +15%, 2025 +21%, 2026 +4% (DSEX +16%).

What the study found:

- **The 10% stop cap and a fixed target cost some return.** The previous rule earned more because a few trades ran +50% or more. A fixed target ends those trades early. In exchange, drawdowns are a third smaller and no single loss exceeds about 10% plus costs.
- **With 1:3 or better, a win rate of about 35–45% is the realistic ceiling.** You break even at about 25–28%. Of all trades, 16% reach the 5R target; most other wins come from the raised stop after +2R.
- **Filters tested:** trend template, relative strength top 30%, ADX > 20, accumulation (up/down volume and Chaikin money flow), volume surge, Bollinger squeeze, not over-extended, MACD. Most raised the 2016–21 win rate but **failed on 2022–26**, which means they were fitting noise. The Stage-2 trend filter was the only one that held up in every test. The market-breadth filter also helped.
- **Setups tested:** momentum, 55-day breakout, pullback to EMA20, base breakout after a squeeze, composite score, oversold bounce. Only momentum and the composite score stayed positive on 2022–26. The oversold bounce lost heavily (−0.7R a trade).
- **2026 review.** Without the daily limit, the rule lost 10% in 2026 while DSEX rose 16%. It was a broad bull market (the median stock rose 23%), but a choppy one: 31% of trades were stopped out within 6 days, the most of any year. Losses came in three clusters (early March, August and 17 Nov), each after the rule had filled several slots on the same day. No indicator at entry (extension, RSI, volume, ADX, breadth, distance from high) separated losers from winners reliably across 2016–2026, so no indicator filter was added. Spreading entries out (2 a day) improved both test periods. Limits per sector were mixed, so they are not used.
- **Paper-trade first.** Expect less than the backtest. Weak years like 2017–2019 can return.

Full tables: `reports/rr_study_<date>.md`.

### Strategy B: stop at most 7%, target at least +20% (researched December 2026, not live)

Config: `state/strategy_b.json`. To switch, copy it over `state/strategy.json`. Rerun the study with `python -m stockscreener.cli study-b --local`. Full tables: `reports/strategy_b_<date>.md`.

- **Rule:** the same momentum + Stage-2 uptrend entry as the live strategy. Stop at 1.5 × ATR below entry; setups needing more than 7% are skipped. Target +20%. Once up 2R, trail the stop 3 × ATR under the highest close. At most 2 new buys a day.
- **Setups tested** (7 setups × 4 stop styles × with/without the trend filter, then targets 20/25/30% × 5 ways to manage the trade): tight-base (VCP) breakouts, 52-week-high breakouts, pocket pivots, base breakouts, 55-day breakouts, pullbacks, momentum. The tight-base and base breakouts looked best on 2016–21 but made about 0% on 2022–26. Without the uptrend filter, every momentum variant lost money on 2022–26. With it and a 1.5 × ATR stop, all 9 target/management variants made money in both periods.

| | 2016–21 | 2022–26 | All | Max DD | Win rate | Hit +20% | Avg stop | Avg loss | Avg days |
|---|---|---|---|---|---|---|---|---|---|
| Strategy B | 8.4%/yr | 7.8%/yr | 8.1%/yr | −15% | 33% | 27% | 5.2% | −6.1% | 13 |
| Live strategy (A) | 10.0%/yr | 11.5%/yr | 10.8%/yr | −20% | 38% | 17% | 7.1% | −8.1% | 22 |

By year 2016–2026, B: +5 +2 +6 +6 −1 +36 −7 +16 +13 +17 +2 (DSEX: +9 +24 −14 −17 +21 +25 −8 +1 −16 −7 +16).

Every B signal is also an A signal; B is the same entry with a tighter stop. Run one or the other, not both.

### Launchpad pattern (researched December 2026, not used)

Pattern: a long-term uptrend, a first move up, a correction, then a tightening base in which EMA10/20/30 bunch together under the price and volume dries up, then a breakout on strong volume. It is close to Minervini's VCP and Qullamaggie's breakout setup. Code: `stockscreener/research_lp.py`; full tables: `reports/launchpad_<date>.md`.

- **As described** (first move ≥ 30%, pullback 8–30%, 10-day range ≤ 12%, averages within 4%, volume ≥ 2×, Stage-2 trend, volume dry-up), with the live risk rules: **+2.1% a trade in 2016–21, −0.8% in 2022–26**, about 10–19 signals a year.
- **192 threshold variants × 2 risk rule sets:** 80% lost money in 2022–26. The variants that were best on 2016–21 tended to do *worse* afterwards (rank correlation −0.21), the sign of a pattern fitted to the past.
- Most of the 2016–21 profit came from 2021 alone, the small-cap boom year. The best variant returned +4, +1, −1, +2, +1 and **+22%** in 2016–2021, then about 0% a year from 2022.
- **Conclusion:** on DSE daily data since 2022 this pattern has no edge as a mechanical rule, so it is not in the app. The broader momentum + Stage-2 trend rule (the live strategy) holds up better.

**Data cleaning:**
- Price jumps that circuit limits make impossible (opening gap > 11%) are treated as corporate actions and back-adjusted.
- Bad intraday prints are clipped to the circuit band. For example, EIL shows a low of ৳3.00 on a day it closed at ৳32.10.

## Server operations

```bash
cd /opt/stockscreener/app
../.venv/bin/python -m stockscreener.cli signals --force   # run the analysis now
../.venv/bin/python -m stockscreener.cli eod               # end-of-day price update (timer: 15:30)
../.venv/bin/python -m stockscreener.cli backtest          # walk-forward research; rewrites state/strategy.json
../.venv/bin/python -m stockscreener.cli study             # stop/reward:risk/filter study, report only
tail -f ../logs/signals.log ../logs/eod.log
systemctl list-timers 'stockscreener*'
```

Secrets are in `/opt/stockscreener/.env`, which only your login user can read: `DATABASE_URL`, `STOCKNOW_USER`/`STOCKNOW_PASS` and `API_KEY` (the app needs this key).

**Caution:** `cli backtest` replaces the live strategy with whatever its automatic selection picks (only from configurations that follow the 10% stop and 1:3 rules). Read the report in `/opt/stockscreener/reports/` before keeping the result.

## Access from the phone

- **Address:** the API is at `https://168-107-70-52.sslip.io/api/`. sslip.io is a free DNS name that resolves to the VPS IP, so no domain was bought.
- **nginx:** a separate site in `/etc/nginx/sites-available/stockscreener` answers only to that name and forwards `/api/` to `127.0.0.1:5080`. Each IP is limited to 60 requests per minute. The Radiant sites are untouched.
- **HTTPS:** a Let's Encrypt certificate obtained with `certbot certonly --webroot`, which doesn't edit any nginx files. It renews automatically through the existing certbot timer; a renewal hook reloads nginx for this certificate only.
- **App config:** the server address and API key are built into the APK from `app/StockScreenerApp/Resources/Raw/appconfig.json`. That file is git-ignored; recreate it before building on another machine.
- **APK:** `app/StockScreenerApp/bin/Release/net10.0-android/publish/bd.tomal.dsesignals-Signed.apk`.
- **If the API key changes:** update `API_KEY` in `/opt/stockscreener/.env` and restart `stockscreener-api`. Then either enter the new key in the app's Settings, or update `appconfig.json` and rebuild.
