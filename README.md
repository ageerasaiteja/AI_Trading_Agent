# BTC Futures Demo Agent

A single-process BTCUSDT market and news monitor with a password-protected React dashboard. The dashboard exports a compact rolling 72-hour JSON file for manual ChatGPT analysis and submits manually reviewed LONG or SHORT orders only to Binance USDⓈ-M Futures Demo.

## How the workflow works

1. The backend polls Binance last and mark prices every two seconds by default and streams them to the dashboard over one authenticated WebSocket. It collects RSS headlines every 120 seconds and saves compact analysis data (hourly market observations, closed hourly candles, and unique news) rather than writing a full market response on every price tick. Analysis snapshots are capped to one per hour; `ANALYSIS_SNAPSHOT_INTERVAL_SECONDS` controls the market data refresh used for this context (default 300 seconds).
2. Export **GPT review** for one compact file with the last 72 hours of market data, a single deduplicated news list, and recent Futures trades; attach it to the custom GPT instructions in `chatgpt/BTC_FUTURES_DEMO_GPT.md`. The older **72h data** export remains available for market/news only.
3. Paste the GPT's `BTC1|LONG|entry|stop|target` or `BTC1|SHORT|entry|stop|target` token into the dashboard to prefill direction and prices. Enter the USDT position notional, review the expiry and risk estimate, then confirm manually. Quantity is calculated from notional and entry then rounded down to Binance's Futures quantity increment. A token never submits an order by itself.
4. The service respects the account's existing One-way or Hedge position mode, sets BTCUSDT to isolated margin and 1× leverage before a new entry, and permits only one BTCUSDT position/order set at a time. It refuses to submit if Binance reports an existing BTCUSDT position or open order.
5. Each limit entry is sent with Binance GTD expiry (15 minutes, 1 hour, 4 hours, or 24 hours; 1 hour by default). On a partial fill, the app immediately protects the acquired position and leaves the remaining entry open for `PARTIAL_FILL_GRACE_SECONDS` (30 seconds by default). If the remainder is still open after the grace period, it is canceled and the acquired position stays protected. A manual close or triggered TP/SL cancels any still-open entry remainder first, so it cannot fill later and reopen the position. The app uses the Futures user-data WebSocket for prompt order updates and reconciles state through REST every two seconds as a backup. After a fill, it places separate mark-price `STOP_MARKET` and `TAKE_PROFIT_MARKET` close-position algo orders. SQLite stores order IDs and trade status.

The app's stop and target are separate conditional orders, not an exchange-linked OTOCO pair. The app cancels the sibling when it confirms an exit; this relies on the app's WebSocket or REST reconciliation running. Binance documents a combined TP/SL strategy in its Futures interface, but the public USDⓈ-M Futures API used here documents separate entry and algo-order endpoints.

The entered USDT value is position notional. At 1×, initial margin is approximately equal to that notional plus fees. Futures still has funding fees and liquidation risk, even at 1×. A stop is a trigger, not a guaranteed exit price; actual fills can be worse. The 0.5% rule limits the trigger distance from entry, not the maximum realized loss.

The service does not call OpenAI. ChatGPT analysis is manual; no OpenAI API key is needed. Historical records from earlier app versions remain in SQLite as read-only legacy records; the Futures-only app does not manage any older exchange orders.

## Safety and access control

- New order endpoints hardcode `https://demo-fapi.binance.com`; there is no live trading URL or mode switch in the Futures client.
- Futures keys are read only from `BINANCE_FUTURES_DEMO_API_KEY` and `BINANCE_FUTURES_DEMO_API_SECRET` in `.env`. Do not commit `.env` or paste API secrets into ChatGPT.
- The dashboard password and JWT secret are not hardcoded. The service refuses sign-in if `DASHBOARD_PASSWORD` is unset.
- Dashboard, export, health, trade submission, cancellation and logout require a valid JWT cookie; state-changing routes also require a matching CSRF token. `/api/login` and the login page are public by necessity. Login attempts are throttled per client IP.
- Core API rate limits are per client and in process: login allows 5 failed attempts per 15 minutes; CSRF 30/minute; dashboard and cached price 60/minute; export 10/hour; order submission and manual close 5/minute; cancellation 20/minute; health 30/minute. The dashboard WebSocket accepts at most two connections per client, eight total, and ten refresh messages per minute per connection.
- Swagger/OpenAPI routes are disabled. The service binds to localhost by default; use an SSH tunnel instead of exposing the dashboard directly to the internet.
- Exchange account checks refuse a new trade if a BTCUSDT position or order is already present. Do not change BTCUSDT leverage or margin type, or place manual BTCUSDT Futures orders while an app-managed Futures trade is active.
- The one-trade-per-day and three-stop-loss-day cooldown rules are checked by the GPT review instructions using exported trade history; the backend does not enforce these decision rules. Review its output and verify current Binance Demo state before placing an order.

## Configure on Oracle VM

```bash
python3 -m venv venv
. venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
nano .env
```

Set a long `DASHBOARD_PASSWORD` and an independent random `JWT_SECRET` (both are required; the app does not derive one from the other). Create Binance Demo Trading Futures API credentials and place them in the `BINANCE_FUTURES_DEMO_*` variables. Keep trading keys limited to the permissions needed for demo futures trading.

Every variable listed in `.env.example` must be present and non-empty in `.env` or the service environment before startup. `ENABLE_OPENAI=false` is a valid value when disabled. Startup stops with the names of missing or blank variables; secret values are never printed. Blank assignments anywhere in `.env` also block startup. Numeric settings are checked for valid ranges.

Start locally on the VM:

```bash
PYTHONPATH=src uvicorn btc_agent.server:app --app-dir src --host 127.0.0.1 --port 8000
```

From Windows, keep an SSH tunnel open:

```cmd
ssh -L 8000:127.0.0.1:8000 opc@YOUR_ORACLE_VM_IP
```

Open `http://127.0.0.1:8000` and sign in with `.env` credentials. Use one Uvicorn worker so the collector and order tracker each run once.

## Local Windows development

```cmd
venv\Scripts\activate
pip install -r requirements.txt
set PYTHONPATH=src
python -m uvicorn btc_agent.server:app --app-dir src --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`. Build the React pages after editing frontend files:

```cmd
cd /d D:\bunny\coding\ai_trading_agent\frontend
npm install
npm run build
```

The build writes the self-contained dashboard and login pages to `src/btc_agent/static`.

## Operational limitations

- The dashboard opens one same-origin authenticated WebSocket. It reconnects with backoff and sends dashboard snapshots every ten seconds over that connection; live price data is pushed on each backend poll. Vite forwards WebSocket traffic during local development.
- `POLL_INTERVAL_SECONDS` controls the backend live price loop. `ANALYSIS_SNAPSHOT_INTERVAL_SECONDS` controls market context collection (minimum 60 seconds, default 300); market context is persisted at most hourly, and expired daily files are pruned while retaining four UTC dates for the rolling 72-hour export. `NEWS_POLL_INTERVAL_SECONDS` controls RSS polling (default 120 seconds).
- Market monitoring and order/account APIs use Binance USDⓈ-M Futures Demo data. Saved data contains hourly observations, newly closed candles and unique news only.
- The user-data WebSocket reconnects with backoff, renews its listen key, and reconciles through REST on each reconnect. Binance closes a stream connection after 24 hours, so scheduled reconnection is expected. REST polling remains active every two seconds as a fallback.
- Entry is a limit order. Protection is submitted after a fill is detected; even with WebSocket notifications there can be a brief unprotected interval while the app reacts and Binance accepts the protective orders.
- The app calculates gross P&L from average fills and does not subtract commissions, funding, or slippage.
- If a stop or target cannot be submitted, the dashboard reports an error for that trade. Check Binance Futures Demo and protect/close the position manually before retrying.
- Keep `data/trades.sqlite3`; deleting it while any order is open loses the app's order identifiers and reconciliation state.
