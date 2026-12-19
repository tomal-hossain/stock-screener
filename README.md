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

**Momentum** (`backend/stockscreener/strategy.py`; parameters in `state/strategy.json`):

- **Buy** when all of these are true:
  - RSI(14) > 60
  - the stock is up more than 6% over 20 days
  - the price is in the top 10% of its Bollinger Band range
  - the price is above its 50-day EMA
- **Filters:**
  - 20-day average turnover of at least ৳50 lakh
  - price at least ৳10
  - not frozen (floor-price periods)
  - not locked at the upper circuit limit
- **Market filters:**
  - DSEX above its 50-day EMA
  - not a calendar month in which DSEX fell on average in earlier years. Historically that's March, April and October; October was negative in all 12 years.
- **Stop-loss:** entry − 3 × ATR(14) (ATR measures recent volatility). Place it as an order.
- **SELL signal:** when the close falls below (highest close since buying − 3 × ATR), or after 80 trading days.
- **Position size:** up to 8 positions, about 12.5% of capital each.

### Research summary (December 2026)

Assumptions: 0.5% cost per side, no sale before T+2, and a stop-loss counts as hit when the day's low touches it.

| Test | Result |
|---|---|
| Momentum rule above, 2016–2026 | **13.4%/yr**, max drawdown −31% (DSEX about 4%/yr). Beat DSEX in 8 of 11 years (2022: +29% vs −8%; 2024: +15% vs −16%) |
| Same rule without the DSEX trend filter | 6%/yr, drawdown −62%. The trend filter is essential |
| Similar parameter choices (stop 2–3, trail 3–4, with or without the calendar filter) | 8–16%/yr |
| Fully automatic walk-forward (setup and parameters re-chosen each year from earlier years only) | about 0–1%/yr. Re-tuning chases noise |
| Stock-month seasonality as its own setup | −5%/yr after costs. Kept as information only |
| Pullback, oversold-bounce and breakout setups | Unstable between periods, not used |

**Be careful:** the 13.4% comes from a rule chosen after seeing the data, so expect less in real trading. Win rate is only about 34%: most trades are small losses, and a few big winners pay for them. Paper-trade for a month or two first.

**Data cleaning:**
- Price jumps that circuit limits make impossible (opening gap > 11%) are treated as corporate actions and back-adjusted.
- Bad intraday prints are clipped to the circuit band. For example, EIL shows a low of ৳3.00 on a day it closed at ৳32.10.

## Server operations

```bash
cd /opt/stockscreener/app
../.venv/bin/python -m stockscreener.cli signals --force   # run the analysis now
../.venv/bin/python -m stockscreener.cli eod               # end-of-day price update (timer: 15:30)
../.venv/bin/python -m stockscreener.cli backtest          # walk-forward research; rewrites state/strategy.json
tail -f ../logs/signals.log ../logs/eod.log
systemctl list-timers 'stockscreener*'
```

Secrets are in `/opt/stockscreener/.env`, which only your login user can read: `DATABASE_URL`, `STOCKNOW_USER`/`STOCKNOW_PASS` and `API_KEY` (the app needs this key).

**Caution:** `cli backtest` replaces the live strategy with whatever its automatic selection picks. Read the report in `/opt/stockscreener/reports/` before keeping the result.

## Access from the phone

- **Address:** the API is at `https://168-107-70-52.sslip.io/api/`. sslip.io is a free DNS name that resolves to the VPS IP, so no domain was bought.
- **nginx:** a separate site in `/etc/nginx/sites-available/stockscreener` answers only to that name and forwards `/api/` to `127.0.0.1:5080`. Each IP is limited to 60 requests per minute. The Radiant sites are untouched.
- **HTTPS:** a Let's Encrypt certificate obtained with `certbot certonly --webroot`, which doesn't edit any nginx files. It renews automatically through the existing certbot timer; a renewal hook reloads nginx for this certificate only.
- **App config:** the server address and API key are built into the APK from `app/StockScreenerApp/Resources/Raw/appconfig.json`. That file is git-ignored; recreate it before building on another machine.
- **APK:** `app/StockScreenerApp/bin/Release/net10.0-android/publish/bd.tomal.dsesignals-Signed.apk`.
- **If the API key changes:** update `API_KEY` in `/opt/stockscreener/.env` and restart `stockscreener-api`. Then either enter the new key in the app's Settings, or update `appconfig.json` and rebuild.
