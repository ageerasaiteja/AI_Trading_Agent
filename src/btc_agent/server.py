"""Authenticated dashboard, export, collector and Binance Demo order API."""
import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hmac
import json
import logging
from pathlib import Path
import secrets
import threading
import time
from collections import defaultdict, deque
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
import jwt
from pydantic import BaseModel, Field

from . import database
from .config import Settings
from .history import daily_log_path, load_recent_history
from .feeds import fetch_live_price
from .main import collector_loop
from .orders import sync_demo_trades
from .futures_orders import submit_futures_demo_trade, sync_futures_demo_trades
from .futures_stream import futures_user_stream_loop
from .binance_futures_demo import BinanceFuturesDemoClient, BinanceFuturesError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("btc_agent.web")
settings = Settings.from_env()
_history_lock = threading.Lock()
_history_cache = {"expires": 0.0, "data": None}
app = FastAPI(title="BTC Futures Demo Dashboard", docs_url=None, redoc_url=None, openapi_url=None)
HTML_PATH = Path(__file__).parent / "static" / "index.html"
LOGIN_PATH = Path(__file__).parent / "static" / "login.html"


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


class TradeRequest(BaseModel):
    direction: Literal["LONG", "SHORT"]
    entry_price: str = Field(min_length=1, max_length=32)
    investment_usdt: str = Field(min_length=1, max_length=32)
    stop_loss_price: str = Field(min_length=1, max_length=32)
    take_profit_price: str = Field(min_length=1, max_length=32)
    entry_expiry_minutes: int = Field(default=60, ge=15, le=1440)


_login_attempts: dict[str, deque[float]] = defaultdict(deque)
_login_attempts_lock = threading.Lock()
LOGIN_ATTEMPT_WINDOW_SECONDS = 900
LOGIN_MAX_ATTEMPTS = 5


def _check_login_rate_limit(client_host: str) -> None:
    now = time.monotonic()
    with _login_attempts_lock:
        for host, attempts in list(_login_attempts.items()):
            while attempts and now - attempts[0] >= LOGIN_ATTEMPT_WINDOW_SECONDS:
                attempts.popleft()
            if not attempts:
                _login_attempts.pop(host, None)
        if client_host not in _login_attempts and len(_login_attempts) >= 2048:
            raise HTTPException(status_code=429, detail="Login is temporarily unavailable; try again later")
        attempts = _login_attempts[client_host]
        if len(attempts) >= LOGIN_MAX_ATTEMPTS:
            raise HTTPException(status_code=429, detail="Too many login attempts; try again in 15 minutes")


def _record_login_failure(client_host: str) -> None:
    now = time.monotonic()
    with _login_attempts_lock:
        if client_host not in _login_attempts and len(_login_attempts) >= 2048:
            return
        attempts = _login_attempts[client_host]
        while attempts and now - attempts[0] >= LOGIN_ATTEMPT_WINDOW_SECONDS:
            attempts.popleft()
        attempts.append(now)


def _clear_login_failures(client_host: str) -> None:
    with _login_attempts_lock:
        _login_attempts.pop(client_host, None)


def require_auth(request: Request) -> str:
    if not settings.dashboard_password or not settings.jwt_secret:
        raise HTTPException(status_code=503, detail="Set DASHBOARD_PASSWORD and JWT_SECRET in .env before using the dashboard")
    token = request.cookies.get("access_token", "")
    if not token or not settings.jwt_secret:
        raise HTTPException(status_code=401, detail="Sign in required")
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"], options={"require": ["exp", "iat", "sub"]})
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="Session expired or invalid") from exc
    username = payload.get("sub")
    if not isinstance(username, str) or not hmac.compare_digest(username, settings.dashboard_user):
        raise HTTPException(status_code=401, detail="Session expired or invalid")
    return username


def require_csrf(request: Request, token: str | None = Header(default=None, alias="X-CSRF-Token")) -> None:
    cookie_token = request.cookies.get("csrf_token", "")
    if not token or not cookie_token or not hmac.compare_digest(token, cookie_token):
        raise HTTPException(status_code=403, detail="Missing or invalid CSRF token")


def _latest_record() -> dict | None:
    configured = Path(settings.output_path)
    directory = configured.parent if configured.suffix.lower() == ".jsonl" else configured
    stem = configured.stem if configured.suffix.lower() == ".jsonl" else "agent_log"
    paths = list(directory.glob(f"{stem}_*.jsonl"))
    if configured.suffix.lower() == ".jsonl" and configured.exists():
        paths.append(configured)
    for path in sorted(set(paths), key=lambda item: item.stat().st_mtime, reverse=True):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
            for line in reversed(lines[-500:]):
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if record.get("market"):
                    return record
        except OSError:
            continue
    return None


def _recent_history(force: bool = False) -> dict:
    with _history_lock:
        if force or _history_cache["data"] is None or time.monotonic() >= _history_cache["expires"]:
            _history_cache["data"] = load_recent_history(settings.output_path, datetime.now(timezone.utc), days=3)
            _history_cache["expires"] = time.monotonic() + 60
        return _history_cache["data"]


def _compact_news(items: list[dict], excluded_urls: set[str] | None = None) -> list[dict]:
    excluded_urls = excluded_urls or set()
    compact = []
    seen = set()
    for item in items:
        if not isinstance(item, dict) or item.get("fetch_error") or not item.get("title"):
            continue
        url = item.get("url", "")
        key = url or f"{item.get('source', '')}:{item.get('title', '')}"
        if key in seen or url in excluded_urls:
            continue
        seen.add(key)
        compact.append({name: item[name] for name in ("source", "title", "published", "url") if item.get(name)})
    return compact


def _compact_export_history(history: dict, current_news_urls: set[str]) -> dict:
    candles = []
    for candle in history.get("hourly_candles", []):
        if not isinstance(candle, dict):
            continue
        compact = {name: candle[name] for name in ("open_time", "open", "high", "low", "close", "volume") if candle.get(name) is not None}
        if compact:
            candles.append(compact)
    return {
        "window_start": history.get("window_start"),
        "window_end": history.get("window_end"),
        "hourly_candles": candles,
        "unique_news": _compact_news(history.get("unique_news", []), current_news_urls),
    }


def _dashboard_data() -> dict:
    latest = _latest_record() or {}
    trades = database.list_trades(settings.database_path)
    pnl_periods = database.realized_pnl_periods(settings.database_path, settings.dashboard_timezone)
    active = [item for item in trades if not item.get("closed_at") and (item.get("entry_status") not in {"REJECTED", "CANCELED", "EXPIRED"} or float(item.get("executed_qty") or 0) > 0)]
    open_positions = [item for item in trades if not item.get("closed_at") and float(item.get("executed_qty") or 0) > 0]
    market_data = latest.get("market") or {}
    current_price = market_data.get("mark_price", market_data.get("price"))
    unrealized_pnl = None
    if current_price is not None:
        unrealized_pnl = sum(
            ((float(current_price) - float(item.get("average_entry") or item["entry_price"])) if item.get("side") != "SHORT"
             else (float(item.get("average_entry") or item["entry_price"]) - float(current_price))) * float(item["executed_qty"])
            for item in open_positions
        )
    return {
        "mode": "BINANCE USDⓈ-M FUTURES DEMO ONLY",
        "market_data": market_data,
        "observed_at": latest.get("observed_at"),
        "news": latest.get("news", []),
        "collection_error": latest.get("error"),
        "history": _recent_history(),
        "demo_api_configured": bool(settings.binance_futures_demo_api_key and settings.binance_futures_demo_api_secret),
        "order_stream": dict(getattr(app.state, "order_stream_status", {"state": "starting"})),
        "trade_poll_seconds": settings.trade_poll_seconds,
        "trades": trades,
        "pnl_periods": pnl_periods,
        "summary": {
            "trade_count": len(trades), "active_count": len(active),
            "open_position_count": len(open_positions),
            "unrealized_pnl_usdt": round(unrealized_pnl, 8) if unrealized_pnl is not None else None,
            "closed_count": pnl_periods["closed_count"], "wins": pnl_periods["wins"],
            "realized_demo_pnl_usdt": pnl_periods["total"],
        },
    }


@app.on_event("startup")
async def startup() -> None:
    database.init_db(settings.database_path)
    app.state.order_stream_status = {"state": "starting", "reconnects": 0, "last_event_at": None}
    app.state.collect_task = asyncio.create_task(collector_loop(settings))
    app.state.trade_task = asyncio.create_task(_trade_tracker_loop())
    app.state.order_stream_task = asyncio.create_task(
        futures_user_stream_loop(settings, app.state.order_stream_status)
    )


@app.on_event("shutdown")
async def shutdown() -> None:
    tasks = []
    for name in ("collect_task", "trade_task", "order_stream_task"):
        task = getattr(app.state, name, None)
        if task:
            task.cancel()
            tasks.append(task)
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _trade_tracker_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(sync_demo_trades, settings)
            await asyncio.to_thread(sync_futures_demo_trades, settings)
        except Exception:
            log.exception("Demo order tracking pass failed")
        await asyncio.sleep(settings.trade_poll_seconds)


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    if not settings.dashboard_password or not settings.jwt_secret:
        return HTMLResponse("Set DASHBOARD_PASSWORD and JWT_SECRET in .env before using the dashboard.", status_code=503)
    try:
        require_auth(request)
        return RedirectResponse("/", status_code=303)
    except HTTPException:
        response = FileResponse(LOGIN_PATH, media_type="text/html")
        response.set_cookie("csrf_token", secrets.token_urlsafe(24), httponly=False,
                            samesite="strict", secure=request.url.scheme == "https",
                            max_age=900, path="/")
        return response


@app.get("/api/csrf")
def csrf_token(request: Request):
    if not settings.dashboard_password or not settings.jwt_secret:
        raise HTTPException(status_code=503, detail="Set DASHBOARD_PASSWORD and JWT_SECRET in .env before using the dashboard")
    token = secrets.token_urlsafe(24)
    response = JSONResponse({"ok": True})
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie("csrf_token", token, httponly=False, samesite="strict",
                        secure=request.url.scheme == "https", max_age=900, path="/")
    return response


@app.post("/api/login")
def login(body: LoginRequest, request: Request, _: None = Depends(require_csrf)):
    if not settings.dashboard_password or not settings.jwt_secret:
        raise HTTPException(status_code=503, detail="Set DASHBOARD_PASSWORD and JWT_SECRET in .env before using the dashboard")
    client_host = request.client.host if request.client else "unknown"
    _check_login_rate_limit(client_host)
    user_ok = hmac.compare_digest(body.username, settings.dashboard_user)
    pass_ok = hmac.compare_digest(body.password, settings.dashboard_password)
    if not (user_ok and pass_ok):
        _record_login_failure(client_host)
        raise HTTPException(status_code=401, detail="Invalid username or password")
    _clear_login_failures(client_host)
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {"sub": body.username, "iat": now, "exp": now + timedelta(seconds=settings.jwt_expiration_seconds)},
        settings.jwt_secret,
        algorithm="HS256",
    )
    csrf_token = secrets.token_urlsafe(24)
    response = JSONResponse({"ok": True})
    secure = request.url.scheme == "https"
    response.set_cookie("access_token", token, httponly=True, samesite="strict", secure=secure, max_age=settings.jwt_expiration_seconds, path="/")
    response.set_cookie("csrf_token", csrf_token, httponly=False, samesite="strict", secure=secure, max_age=settings.jwt_expiration_seconds, path="/")
    return response


@app.post("/api/logout", dependencies=[Depends(require_csrf)])
def logout(_: str = Depends(require_auth)):
    response = JSONResponse({"ok": True})
    response.delete_cookie("access_token", path="/")
    response.delete_cookie("csrf_token", path="/")
    return response


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    try:
        require_auth(request)
    except HTTPException as exc:
        if exc.status_code == 503:
            return HTMLResponse(exc.detail, status_code=503)
        return RedirectResponse("/login", status_code=303)
    token = secrets.token_urlsafe(24)
    html = HTML_PATH.read_text(encoding="utf-8").replace("__CSRF_TOKEN__", token)
    response = HTMLResponse(html)
    secure = request.url.scheme == "https"
    response.set_cookie("csrf_token", token, httponly=False, samesite="strict", secure=secure, max_age=settings.jwt_expiration_seconds, path="/")
    return response


@app.get("/api/dashboard")
def dashboard(_: str = Depends(require_auth)):
    return _dashboard_data()


@app.get("/api/market/price")
def live_market_price(_: str = Depends(require_auth)):
    try:
        return fetch_live_price(settings)
    except Exception as exc:
        log.warning("Live Futures price refresh failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=502, detail="Live Futures price is temporarily unavailable") from exc


@app.get("/api/export")
def export_data(_: str = Depends(require_auth)):
    now = datetime.now(timezone.utc)
    latest = _latest_record() or {}
    market = latest.get("market") or {}
    current_news = _compact_news(latest.get("news", []))
    current_news_urls = {item["url"] for item in current_news if item.get("url")}
    current_market = {
        "observed_at": latest.get("observed_at"),
        **{name: market[name] for name in ("price", "mark_price", "index_price", "funding_rate", "next_funding_time", "price_change_24h_pct", "high_24h", "low_24h", "quote_volume_24h") if market.get(name) is not None},
    }
    package = {
        "schema": "btc-chatgpt-analysis-v1",
        "exported_at": now.isoformat(),
        "symbol": settings.symbol,
        "current_market": current_market,
        "current_news": current_news,
        "last_3_days": _compact_export_history(_recent_history(force=True), current_news_urls),
    }
    filename = f"btc_analysis_{now:%Y-%m-%d}.json"
    return JSONResponse(
        package,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/trades", status_code=201, dependencies=[Depends(require_csrf)])
def create_demo_trade(body: TradeRequest, _: str = Depends(require_auth)):
    try:
        values = [Decimal(body.entry_price), Decimal(body.investment_usdt), Decimal(body.stop_loss_price), Decimal(body.take_profit_price)]
        if not all(value.is_finite() for value in values):
            raise ValueError("Prices and investment amount must be finite numbers")
        if not settings.binance_futures_demo_api_key or not settings.binance_futures_demo_api_secret:
            raise HTTPException(status_code=503, detail="Add Binance Futures Demo API keys to .env first")
        if not (values[0] > 0 and values[1] > 0 and values[2] > 0 and values[3] > 0):
            raise ValueError("Prices and investment amount must be greater than zero")
        if body.direction == "LONG":
            valid_levels = values[2] < values[0] < values[3]
            stop_pct = (values[0] - values[2]) / values[0] * Decimal("100")
        else:
            valid_levels = values[3] < values[0] < values[2]
            stop_pct = (values[2] - values[0]) / values[0] * Decimal("100")
        if not valid_levels:
            raise ValueError("For LONG require stop < entry < target; for SHORT require target < entry < stop")
        if stop_pct > Decimal("0.5"):
            raise ValueError("Stop loss distance must be no more than 0.5% from entry")
        result = submit_futures_demo_trade(settings, body.direction, body.entry_price, body.investment_usdt,
                                           body.stop_loss_price, body.take_profit_price, body.entry_expiry_minutes)
        return {"trade": result, "mode": "BINANCE USDⓈ-M FUTURES DEMO · ISOLATED · 1×"}
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except BinanceFuturesError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/trades/{trade_id}/cancel-entry", dependencies=[Depends(require_csrf)])
def cancel_entry(trade_id: str, _: str = Depends(require_auth)):
    trade = database.get_trade(settings.database_path, trade_id)
    if not trade:
        raise HTTPException(status_code=404, detail="Trade not found")
    if trade["entry_status"] not in {"NEW", "PARTIALLY_FILLED", "SUBMITTING", "UNKNOWN"}:
        raise HTTPException(status_code=409, detail="Entry order is no longer cancelable")
    if trade.get("market_type") == "FUTURES":
        if not settings.binance_futures_demo_api_key or not settings.binance_futures_demo_api_secret:
            raise HTTPException(status_code=503, detail="Binance Futures Demo API keys are not configured")
        try:
            result = BinanceFuturesDemoClient(settings.binance_futures_demo_api_key, settings.binance_futures_demo_api_secret).cancel_order(settings.symbol, trade["entry_client_id"])
            executed = Decimal(result.get("executedQty", str(trade.get("executed_qty") or 0)))
            quote = Decimal(result.get("cumQuote", str(trade.get("quote_qty") or 0)))
            average = quote / executed if executed else None
            database.update_trade(settings.database_path, trade_id,
                entry_status=result.get("status", "CANCELED"), executed_qty=float(executed),
                quote_qty=float(quote), average_entry=float(average) if average is not None else None,
                last_error=None)
            return {"trade": database.get_trade(settings.database_path, trade_id)}
        except BinanceFuturesError as exc:
            database.update_trade(settings.database_path, trade_id, last_error=str(exc))
            raise HTTPException(status_code=502, detail=str(exc)) from exc
    from .binance_demo import BinanceDemoClient, BinanceDemoError
    if not settings.binance_demo_api_key or not settings.binance_demo_api_secret:
        raise HTTPException(status_code=503, detail="Legacy Spot Demo API keys are not configured to cancel this historical order")
    try:
        result = BinanceDemoClient(settings.binance_demo_api_key, settings.binance_demo_api_secret).cancel_order(settings.symbol, trade["entry_client_id"])
        database.update_trade(settings.database_path, trade_id, entry_status=result.get("status", "CANCELED"), last_error=None)
        return {"trade": database.get_trade(settings.database_path, trade_id)}
    except BinanceDemoError as exc:
        database.update_trade(settings.database_path, trade_id, last_error=str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/health")
def health(_: str = Depends(require_auth)):
    return {"ok": True, "mode": "BINANCE USDⓈ-M FUTURES DEMO ONLY"}
