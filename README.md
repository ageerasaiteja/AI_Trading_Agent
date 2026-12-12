# BTC Spot Demo Agent

A single-process service for an Oracle VM. It continuously collects BTCUSDT Spot market data and RSS headlines, serves a password-protected dashboard, exports a compact rolling 72-hour JSON file for a ChatGPT custom GPT, and submits manually reviewed entries only to Binance Spot Demo.

## How the workflow works

1. The service collects public Binance price, 24-hour stats, and hourly candles every ten seconds by default. RSS headlines are refreshed every 120 seconds and the latest collected headlines are included in market snapshots. It writes full snapshots to UTC date-based JSONL files such as `data/agent_log_2026-12-10.jsonl`.
2. Open the dashboard and select **Export 72h data**. The downloaded JSON includes current market/news plus hourly observations, deduplicated candles, and headlines for the trailing 72 hours.
3. Open the custom GPT you create using `chatgpt/BTC_SPOT_DEMO_GPT.md`, attach the exported JSON, and review its LONG/HOLD analysis.
4. Enter the reviewed entry, your investment amount in USDT (approximately USD), stop and take-profit into the dashboard. The app calculates BTC quantity from the budget and entry price, rounds it down to Binance's quantity step, validates a maximum 0.5% stop distance, submits a BTCUSDT Spot Demo limit buy, tracks fills, and submits a Binance OCO take-profit/stop exit after the entry fills.
5. The order table refreshes from Binance Demo every ten seconds. The dashboard also fetches backend updates every ten seconds. Local order records and dashboard summaries persist in `data/trades.sqlite3`.

The app never calls OpenAI. `OPENAI_API_KEY` is not required. The JSON export is uploaded by you to ChatGPT manually. The ChatGPT analysis instructions are in `chatgpt/BTC_SPOT_DEMO_GPT.md`.

## Trade and safety boundaries

- This code hardcodes `https://demo-api.binance.com` for every signed order/account request. It contains no live Binance order URL or mode switch.
- Market monitoring uses Binance's public market-data host. Binance demo and live market data/order matching may differ.
- The dashboard only supports BTCUSDT Spot LONG entries (no shorting or leverage).
- Entry is a GTC limit buy. After a full fill, or a partial fill with the unfilled remainder canceled, the service attempts a Binance OCO sell: take-profit limit plus stop-loss market trigger.
- The server validates the stop at or below 0.5% from the entry and rechecks it against the actual average fill before submitting OCO. If price/precision/balance rules prevent protection, the dashboard flags the order for attention.
- Order state is saved in SQLite. Do not delete the database while demo orders are pending.
- Position size is entered by you. Signal score is informational; it does not size a trade.
- The earlier one-trade-per-day and loss-streak cooldown rules are not implemented in this stage.
- Use demo API keys only. Never paste Binance secrets into ChatGPT; the keys stay in `.env` on the VM.

## Configure on the Oracle VM

Copy the project directory to the VM, then from the project root:

```bash
python3 -m venv venv
. venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
nano .env
```

Set a long `DASHBOARD_PASSWORD`. From the Binance Demo Trading interface, open API Management and create demo API credentials; place them in `BINANCE_DEMO_API_KEY` and `BINANCE_DEMO_API_SECRET`. Keep the API key limited to Spot trading needed by the demo workflow. `ENABLE_OPENAI=false` can remain as-is; the service does not use the OpenAI API.

Start in the foreground first:

```bash
PYTHONPATH=src uvicorn btc_agent.server:app --app-dir src --host 127.0.0.1 --port 8000
```

The dashboard uses JWT sessions in an HttpOnly cookie. Set a long `DASHBOARD_PASSWORD`; `JWT_SECRET` can be left blank for a signing key derived from that password, or set it to a separate random secret. Sessions expire after `JWT_EXPIRATION_SECONDS` (default 86400 seconds / 24 hours). The app binds to localhost. For secure browser access from your Windows PC, keep an SSH tunnel open:

```cmd
ssh -L 8000:127.0.0.1:8000 opc@YOUR_ORACLE_VM_IP
```

If your Oracle image uses a different SSH user (for example `ubuntu`), use that account. Open `http://127.0.0.1:8000` on your PC and sign in with `DASHBOARD_USER` and `DASHBOARD_PASSWORD` from `.env`. Do not expose port 8000 directly to the internet.

For unattended service operation, edit `deploy/btc-agent.service` to use the correct Linux account and project path, then install it as `/etc/systemd/system/btc-agent.service`:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now btc-agent
sudo systemctl status btc-agent
journalctl -u btc-agent -f
```

Run Uvicorn with one worker so the collector and order tracker each have only one instance.

## Local Windows development

From Command Prompt in the project root:

```cmd
venv\Scripts\activate
pip install -r requirements.txt
set PYTHONPATH=src
python -m uvicorn btc_agent.server:app --app-dir src --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000` and use the dashboard credentials in `.env`.

## React frontend development

The dashboard source is organized under `frontend/src`: pages, reusable components, formatting helpers, and responsive styles are kept in separate files. It is built with Vite into self-contained `src/btc_agent/static/index.html` and `login.html` files, so the existing FastAPI routes continue to serve the UI without backend changes. Node.js is needed to develop or build the frontend; it does not need to run with the deployed Python service.

To develop the UI with live reload, run the backend in one Command Prompt as described above, then open a second Command Prompt:

```cmd
cd /d D:\bunny\coding\ai_trading_agent\frontend
npm install
npm run dev
```

Open `http://localhost:5173` on the PC. For phone testing, use `http://<PC-IPv4-address>:5173` from a phone on the same Wi-Fi. The Vite development server proxies `/api` requests to the local FastAPI server.

Before running the app through FastAPI after changing the React source, build the static pages:

```cmd
cd /d D:\bunny\coding\ai_trading_agent\frontend
npm run build
```

## ChatGPT custom GPT

Follow the setup notes and copy-ready instructions in `chatgpt/BTC_SPOT_DEMO_GPT.md`. Create a custom GPT with Code Interpreter / Data Analysis enabled. Use that GPT for the manual file-attachment analysis flow.

## Operational notes

- Dashboard/API access uses JWT authentication and a CSRF token. The localhost bind plus SSH tunnel protects the browser connection.
- Market collection and dashboard data refresh run every 10 seconds by default; RSS news refresh runs every 120 seconds. Demo order tracking runs every 10 seconds by default. These requests may encounter upstream API rate limits.
- The displayed realized P&L is an estimate from average entry/exit fill prices and does not subtract fees.
- The dashboard summarizes closed-trade P&L for today, this Monday-starting week, this month, and all time using `DASHBOARD_TIMEZONE` (default `Asia/Kolkata`). INR equivalents use the latest published USD/INR reference rate.
- RSS feed failures are recorded in each collection cycle; market collection continues on the next cycle.
- The dashboard estimates gross loss at the stop price and gross profit at the target from the entered budget and levels. INR conversion uses CurrencyFreaks' latest published USD/INR reference rate (daily updates); it is not an intraday FX quote. Actual stop-market fills can be worse, and fees/slippage are excluded.
- If an entry is pending, use **Cancel entry** in the dashboard. A partially filled entry has its remainder canceled before the service attempts protective OCO orders.
