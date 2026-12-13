"""Authenticated dashboard, export, collector and Binance Demo order API."""
import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hmac
import logging
from pathlib import Path
import secrets
import threading
import time
from collections import OrderedDict, defaultdict, deque
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
import jwt
from pydantic import BaseModel, Field

from . import database
from .config import Settings
from .history import load_recent_history, read_recent_records
from .main import collector_loop
from .futures_orders import close_futures_demo_trade, submit_futures_demo_trade, sync_futures_demo_trades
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
FAVICON_PATH = Path(__file__).parent / "static" / "favicon.svg"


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


class SlidingWindowRateLimiter:
    """Small bounded in-process limiter keyed by route and trusted client address."""

    def __init__(self, max_keys: int = 8192) -> None:
        self._events: OrderedDict[tuple[str, str], deque[float]] = OrderedDict()
        self._windows: dict[str, int] = {}
        self._lock = threading.Lock()
        self._max_keys = max_keys
        self._last_cleanup = 0.0

    def check(self, bucket: str, client: str, limit: int, window_seconds: int) -> None:
        now = time.monotonic()
        key = (bucket, client)
        with self._lock:
            if now - self._last_cleanup >= 60:
                for old_key, events in list(self._events.items()):
                    bucket_window = self._windows.get(old_key[0], window_seconds)
                    while events and now - events[0] >= bucket_window:
                        events.popleft()
                    if not events:
                        self._events.pop(old_key, None)
                self._last_cleanup = now
            self._windows[bucket] = window_seconds
            events = self._events.get(key)
            if events is None:
                if len(self._events) >= self._max_keys:
                    raise HTTPException(status_code=429, detail="Rate limiter is temporarily full; try again shortly")
                events = deque()
                self._events[key] = events
            while events and now - events[0] >= window_seconds:
                events.popleft()
            if len(events) >= limit:
                retry_after = max(1, int(window_seconds - (now - events[0])))
                raise HTTPException(status_code=429, detail="Too many requests; try again later",
                                    headers={"Retry-After": str(retry_after)})
            events.append(now)
            self._events.move_to_end(key)


_api_rate_limiter = SlidingWindowRateLimiter()


def _rate_limit(bucket: str, limit: int, window_seconds: int):
    def dependency(request: Request, _: str = Depends(require_auth)) -> None:
        client = request.client.host if request.client else "unknown"
        _api_rate_limiter.check(bucket, client, limit, window_seconds)
    return dependency


def _rate_limit_public(bucket: str, limit: int, window_seconds: int):
    def dependency(request: Request) -> None:
        client = request.client.host if request.client else "unknown"
        _api_rate_limiter.check(bucket, client, limit, window_seconds)
    return dependency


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
    payload = _decode_session_token(token)
    return payload["sub"]



def _decode_session_token(token: str) -> dict:
    if not settings.jwt_secret:
        raise HTTPException(status_code=503, detail="Dashboard authentication is not configured")
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"], options={"require": ["exp", "iat", "sub"]})
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="Session expired or invalid") from exc
    username = payload.get("sub")
    if not isinstance(username, str) or not hmac.compare_digest(username, settings.dashboard_user):
        raise HTTPException(status_code=401, detail="Session expired or invalid")
    return payload

def require_csrf(request: Request, token: str | None = Header(default=None, alias="X-CSRF-Token")) -> None:
    cookie_token = request.cookies.get("csrf_token", "")
    if not token or not cookie_token or not hmac.compare_digest(token, cookie_token):
        raise HTTPException(status_code=403, detail="Missing or invalid CSRF token")


def _recent_history(force: bool = False) -> dict:
    with _history_lock:
        if force or _history_cache["data"] is None or time.monotonic() >= _history_cache["expires"]:
            _history_cache["data"] = load_recent_history(settings.output_path, datetime.now(timezone.utc), days=3)
            _history_cache["expires"] = time.monotonic() + 1800
        return _history_cache["data"]


def _compact_news(items: list[dict]) -> list[dict]:
    compact = []
    seen_titles = set()
    seen_urls = set()
    for item in items:
        if not isinstance(item, dict) or item.get("fetch_error") or not item.get("title"):
            continue
        url = str(item.get("url") or "").strip()
        title_key = " ".join(str(item.get("title", "")).casefold().split())
        if title_key in seen_titles or (url and url in seen_urls):
            continue
        seen_titles.add(title_key)
        if url:
            seen_urls.add(url)
        compact.append({name: item[name] for name in ("source", "title", "published", "url") if item.get(name)})
    return compact


def _compact_export_history(history: dict) -> dict:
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
    }


def _dashboard_data() -> dict:
    latest = {"observed_at": getattr(app.state, "analysis_observed_at", None), "market": getattr(app.state, "latest_market_record", {}), "news": getattr(app.state, "latest_news", []), "error": getattr(app.state, "collection_error", None)}
    live = getattr(app.state, "live_market_price", {})
    trades = database.list_trades(settings.database_path)
    futures_trades = [item for item in trades if item.get("market_type") == "FUTURES"]
    pnl_periods = database.realized_pnl_periods(settings.database_path, settings.dashboard_timezone)
    active = [item for item in futures_trades if not item.get("closed_at") and (item.get("entry_status") not in {"REJECTED", "CANCELED", "EXPIRED"} or float(item.get("executed_qty") or 0) > 0)]
    open_positions = [item for item in futures_trades if not item.get("closed_at") and float(item.get("executed_qty") or 0) > 0]
    market_data = {**(latest.get("market") or {}), **live}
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
        "observed_at": live.get("observed_at") or latest.get("observed_at"),
        "news": latest.get("news", []),
        "collection_error": latest.get("error"),
        "history": _recent_history(),
        "demo_api_configured": bool(settings.binance_futures_demo_api_key and settings.binance_futures_demo_api_secret),
        "order_stream": dict(getattr(app.state, "order_stream_status", {"state": "starting"})),
        "trade_poll_seconds": settings.trade_poll_seconds,
        "trades": trades,
        "pnl_periods": pnl_periods,
        "summary": {
            "trade_count": len(futures_trades), "active_count": len(active),
            "open_position_count": len(open_positions),
            "unrealized_pnl_usdt": round(unrealized_pnl, 8) if unrealized_pnl is not None else None,
            "closed_count": pnl_periods["closed_count"], "wins": pnl_periods["wins"],
            "realized_demo_pnl_usdt": pnl_periods["total"],
        },
    }


async def _collector_event(kind: str, data: dict) -> None:
    if kind == "market_price":
        app.state.live_market_price = data
        app.state.collection_error = None
        await _broadcast({"type": "market_price", "data": data})
    elif kind == "analysis_market":
        app.state.analysis_observed_at = data.get("observed_at")
        app.state.latest_market_record = data.get("market", {})
    elif kind == "analysis_saved":
        with _history_lock:
            _history_cache["expires"] = 0.0
    elif kind == "news":
        app.state.latest_news = data.get("items", [])
        await _broadcast({"type": "news", "data": app.state.latest_news})
    elif kind == "collector_error":
        app.state.collection_error = data.get("message", "Collector temporarily unavailable")
        await _broadcast({"type": "collector_error", "data": {"message": app.state.collection_error}})


async def _broadcast(message: dict) -> None:
    for queue in tuple(getattr(app.state, "dashboard_queues", set())):
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(message)
        except asyncio.QueueFull:
            pass


async def _dashboard_push_loop() -> None:
    while True:
        if app.state.dashboard_queues:
            try:
                await _broadcast({"type": "dashboard", "data": await asyncio.to_thread(_dashboard_data)})
            except Exception:
                log.exception("Dashboard websocket refresh failed")
        await asyncio.sleep(10)


@app.on_event("startup")
async def startup() -> None:
    database.init_db(settings.database_path)
    app.state.order_stream_status = {"state": "starting", "reconnects": 0, "last_event_at": None}
    app.state.dashboard_queues = set()
    app.state.websocket_clients = {}
    app.state.collection_error = None
    app.state.live_market_price = {}
    app.state.latest_market_record = {}
    app.state.latest_news = []
    for row in read_recent_records(settings.output_path, 500):
        if row.get("record_type") == "market_snapshot":
            app.state.latest_market_record = row.get("market", {})
            app.state.analysis_observed_at = row.get("observed_at")
        elif row.get("record_type") == "news_update":
            article = row.get("article")
            if article and all(item.get("url") != article.get("url") for item in app.state.latest_news):
                app.state.latest_news.append(article)
        else:
            if row.get("market"):
                app.state.latest_market_record = row["market"]
                app.state.analysis_observed_at = row.get("observed_at")
            if row.get("news"):
                app.state.latest_news = row["news"]
    app.state.latest_news = app.state.latest_news[-settings.news_limit:]
    app.state.collect_task = asyncio.create_task(collector_loop(settings, on_event=_collector_event))
    app.state.dashboard_push_task = asyncio.create_task(_dashboard_push_loop())
    app.state.trade_task = asyncio.create_task(_trade_tracker_loop())
    app.state.order_stream_task = asyncio.create_task(futures_user_stream_loop(settings, app.state.order_stream_status))


@app.on_event("shutdown")
async def shutdown() -> None:
    tasks = []
    for name in ("collect_task", "dashboard_push_task", "trade_task", "order_stream_task"):
        task = getattr(app.state, name, None)
        if task:
            task.cancel()
            tasks.append(task)
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _trade_tracker_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(sync_futures_demo_trades, settings)
        except Exception:
            log.exception("Demo order tracking pass failed")
        await asyncio.sleep(settings.trade_poll_seconds)


@app.get("/favicon.svg", include_in_schema=False)
async def favicon():
    return FileResponse(FAVICON_PATH, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})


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


@app.get("/api/csrf", dependencies=[Depends(_rate_limit_public("csrf", 30, 60))])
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


@app.post("/api/logout", dependencies=[Depends(require_csrf), Depends(_rate_limit("logout", 10, 60))])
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


@app.get("/api/dashboard", dependencies=[Depends(_rate_limit("dashboard", 60, 60))])
def dashboard(_: str = Depends(require_auth)):
    return _dashboard_data()


@app.get("/api/market/price", dependencies=[Depends(_rate_limit("market_price", 60, 60))])
def live_market_price(_: str = Depends(require_auth)):
    price = getattr(app.state, "live_market_price", None)
    if not price:
        raise HTTPException(status_code=503, detail="Live Futures price has not been collected yet")
    return price


@app.websocket("/api/ws")
async def dashboard_websocket(websocket: WebSocket):
    expected_host = websocket.headers.get("x-forwarded-host") or websocket.headers.get("host", "")
    origin = websocket.headers.get("origin", "")
    forwarded_proto = websocket.headers.get("x-forwarded-proto", "http").split(",", 1)[0].strip()
    expected_origin = f"{forwarded_proto}://{expected_host}"
    if not origin or origin.rstrip("/").lower() != expected_origin.rstrip("/").lower():
        await websocket.close(code=4403)
        return
    token = websocket.cookies.get("access_token", "")
    try:
        payload = _decode_session_token(token)
    except HTTPException:
        await websocket.accept()
        await websocket.send_json({"type": "auth_error"})
        await websocket.close(code=4401)
        return
    client = websocket.client.host if websocket.client else "unknown"
    client_counts = app.state.websocket_clients
    if len(app.state.dashboard_queues) >= 8 or client_counts.get(client, 0) >= 2:
        await websocket.close(code=4429)
        return
    await websocket.accept()
    client_counts[client] = client_counts.get(client, 0) + 1
    queue: asyncio.Queue = asyncio.Queue(maxsize=4)
    app.state.dashboard_queues.add(queue)
    try:
        await websocket.send_json({"type": "dashboard", "data": await asyncio.to_thread(_dashboard_data)})
        async def sender():
            while True:
                message = await queue.get()
                await websocket.send_json(message)
        send_task = asyncio.create_task(sender())
        refresh_events: deque[float] = deque()
        try:
            while True:
                if datetime.now(timezone.utc).timestamp() >= float(payload["exp"]):
                    await websocket.close(code=4401)
                    break
                try:
                    message = await asyncio.wait_for(websocket.receive_json(), timeout=30)
                except asyncio.TimeoutError:
                    continue
                if isinstance(message, dict) and message.get("type") == "refresh":
                    now = time.monotonic()
                    while refresh_events and now - refresh_events[0] >= 60:
                        refresh_events.popleft()
                    if len(refresh_events) >= 10:
                        await websocket.close(code=4429, reason="Too many refresh messages")
                        break
                    refresh_events.append(now)
                    await queue.put({"type": "dashboard", "data": await asyncio.to_thread(_dashboard_data)})
        finally:
            send_task.cancel()
            await asyncio.gather(send_task, return_exceptions=True)
    except WebSocketDisconnect:
        pass
    except Exception:
        log.exception("Dashboard websocket closed unexpectedly")
    finally:
        app.state.dashboard_queues.discard(queue)
        remaining = client_counts.get(client, 1) - 1
        if remaining > 0:
            client_counts[client] = remaining
        else:
            client_counts.pop(client, None)


def _build_market_export(now: datetime) -> dict:
    live = getattr(app.state, "live_market_price", {})
    latest = {"observed_at": getattr(app.state, "analysis_observed_at", None), "market": getattr(app.state, "latest_market_record", {}), "news": getattr(app.state, "latest_news", [])}
    market = {**(latest.get("market") or {}), **live}
    history = _recent_history(force=True)
    # Put freshly collected headlines first so title-based dedup keeps the latest copy.
    news_last_72_hours = _compact_news([*(latest.get("news", [])), *history.get("unique_news", [])])
    current_market = {
        "observed_at": live.get("observed_at") or latest.get("observed_at"),
        **{name: market[name] for name in ("price", "mark_price", "index_price", "funding_rate", "next_funding_time", "price_change_24h_pct", "high_24h", "low_24h", "quote_volume_24h") if market.get(name) is not None},
    }
    return {
        "schema": "btc-chatgpt-analysis-v2",
        "exported_at": now.isoformat(),
        "symbol": settings.symbol,
        "current_market": current_market,
        "news_last_72_hours": news_last_72_hours,
        "last_3_days": _compact_export_history(history),
    }


def _recent_trade_export(now: datetime) -> list[dict]:
    cutoff = now - timedelta(hours=72)
    exported = []
    for trade in database.list_trades(settings.database_path, limit=500):
        if trade.get("market_type") != "FUTURES" or trade.get("symbol") != settings.symbol:
            continue
        try:
            created = datetime.fromisoformat(str(trade.get("created_at", "")).replace("Z", "+00:00"))
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            continue
        closed_at = trade.get("closed_at")
        closed_recently = False
        if closed_at:
            try:
                closed = datetime.fromisoformat(str(closed_at).replace("Z", "+00:00"))
                if closed.tzinfo is None:
                    closed = closed.replace(tzinfo=timezone.utc)
                closed_recently = closed >= cutoff
            except (TypeError, ValueError):
                pass
        is_open_position = not closed_at and float(trade.get("executed_qty") or 0) > 0
        if created < cutoff and not closed_recently and not is_open_position:
            continue
        exported.append({
            key: value for key, value in {
                "created_at": trade.get("created_at"),
                "direction": trade.get("side"),
                "entry_limit_price": trade.get("entry_price"),
                "average_fill_price": trade.get("average_entry"),
                "stop_loss_price": trade.get("stop_loss_price"),
                "stop_loss_pct": trade.get("stop_loss_pct"),
                "take_profit_price": trade.get("take_profit_price"),
                "requested_notional_usdt": trade.get("investment_usdt"),
                "filled_quantity_btc": trade.get("executed_qty"),
                "entry_status": trade.get("entry_status"),
                "protection_status": trade.get("protection_status"),
                "exit_status": trade.get("exit_status"),
                "exit_reason": trade.get("exit_reason"),
                "exit_price": trade.get("exit_price"),
                "realized_pnl_usdt": trade.get("realized_pnl"),
                "closed_at": closed_at,
                "is_open_position": is_open_position,
            }.items() if value is not None
        })
    return exported


@app.get("/api/export", dependencies=[Depends(_rate_limit("export", 10, 3600))])
def export_data(_: str = Depends(require_auth)):
    now = datetime.now(timezone.utc)
    package = _build_market_export(now)
    filename = f"btc_analysis_{now:%Y-%m-%d}.json"
    return JSONResponse(package, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.get("/api/export/trade-review", dependencies=[Depends(_rate_limit("trade_review_export", 10, 3600))])
def export_trade_review(_: str = Depends(require_auth)):
    now = datetime.now(timezone.utc)
    package = _build_market_export(now)
    package["schema"] = "btc-chatgpt-trade-review-v2"
    package["recent_trades_window_hours"] = 72
    package["recent_trades"] = _recent_trade_export(now)
    package["trade_rules"] = {
        "market": "BTCUSDT USDⓈ-M Futures Demo",
        "maximum_leverage": 1,
        "maximum_stop_loss_distance_pct": 0.5,
        "maximum_new_trades_per_calendar_day": 1,
        "calendar_timezone": settings.dashboard_timezone,
        "hold_is_allowed": True,
        "cooldown_after_three_consecutive_stop_loss_days": 3,
    }
    filename = f"btc_trade_review_{now:%Y-%m-%d}.json"
    return JSONResponse(package, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.post("/api/trades", status_code=201, dependencies=[Depends(require_csrf), Depends(_rate_limit("trade_submit", 5, 60))])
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


@app.post("/api/trades/{trade_id}/close", dependencies=[Depends(require_csrf), Depends(_rate_limit("trade_close", 5, 60))])
def close_trade(trade_id: str, _: str = Depends(require_auth)):
    trade = database.get_trade(settings.database_path, trade_id)
    if not trade:
        raise HTTPException(status_code=404, detail="Trade not found")
    try:
        result = close_futures_demo_trade(settings, trade_id)
        return {"trade": result, "mode": "BINANCE USDⓈ-M FUTURES DEMO · MARKET CLOSE"}
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except BinanceFuturesError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/trades/{trade_id}/cancel-entry", dependencies=[Depends(require_csrf), Depends(_rate_limit("trade_cancel", 20, 60))])
def cancel_entry(trade_id: str, _: str = Depends(require_auth)):
    trade = database.get_trade(settings.database_path, trade_id)
    if not trade:
        raise HTTPException(status_code=404, detail="Trade not found")
    if trade["entry_status"] not in {"NEW", "PARTIALLY_FILLED", "SUBMITTING", "UNKNOWN"}:
        raise HTTPException(status_code=409, detail="Entry order is no longer cancelable")
    if trade.get("market_type") != "FUTURES":
        raise HTTPException(status_code=409, detail="This legacy trade is not managed by the Futures-only application")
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


@app.get("/health", dependencies=[Depends(_rate_limit("health", 30, 60))])
def health(_: str = Depends(require_auth)):
    return {"ok": True, "mode": "BINANCE USDⓈ-M FUTURES DEMO ONLY"}
