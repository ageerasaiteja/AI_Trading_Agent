"""Recoverable Binance USDⓈ-M Futures Demo user-data stream.

The stream is the fast path for order updates. A separate REST tracker remains
the recovery path because Binance does not replay events missed while offline.
"""
import asyncio
from datetime import datetime, timezone
import json
import logging
import time
from urllib.parse import urlencode

from websockets.asyncio.client import connect

from .binance_futures_demo import BinanceFuturesDemoClient
from .config import Settings
from .futures_orders import handle_futures_order_update, sync_futures_demo_trades

log = logging.getLogger("btc_agent.futures_stream")
DEMO_STREAM_BASE = "wss://demo-fstream.binance.com/private/ws"
KEEPALIVE_SECONDS = 30 * 60


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _keepalive(client: BinanceFuturesDemoClient, websocket, status: dict) -> None:
    while True:
        await asyncio.sleep(KEEPALIVE_SECONDS)
        try:
            await asyncio.to_thread(client.keepalive_user_data_listen_key)
            log.info("Binance Futures Demo user stream listen key renewed")
        except Exception as exc:
            status.update(state="reconnecting", last_error=type(exc).__name__)
            log.warning("Could not renew Binance Futures Demo user stream key; reconnecting")
            await websocket.close(code=1011, reason="listen key renewal failed")
            return


async def _handle_message(raw: str, settings: Settings, status: dict) -> bool:
    """Handle one stream event; return False when the listen key expired."""
    try:
        event = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        log.warning("Ignored malformed Binance Futures Demo stream message")
        return True

    event_type = event.get("e")
    if event_type == "listenKeyExpired":
        status.update(state="reconnecting", last_error="listenKeyExpired")
        log.warning("Binance Futures Demo user stream key expired; obtaining a new key")
        return False
    if event_type != "ORDER_TRADE_UPDATE":
        return True

    order = event.get("o") or {}
    if order.get("s") != settings.symbol:
        return True
    status["last_event_at"] = _utc_now()
    # Entry fill fields are applied immediately; REST reconciliation remains
    # authoritative fallback and handles triggered exits/sibling cancellation.
    await asyncio.to_thread(handle_futures_order_update, settings, order)
    return True


async def futures_user_stream_loop(settings: Settings, status: dict) -> None:
    if not settings.binance_futures_demo_api_key or not settings.binance_futures_demo_api_secret:
        status.update(state="disabled", last_error=None)
        return

    client = BinanceFuturesDemoClient(settings.binance_futures_demo_api_key,
                                     settings.binance_futures_demo_api_secret)
    retry_delay = 1
    while True:
        started = time.monotonic()
        keepalive_task = None
        websocket = None
        try:
            status.update(state="connecting", last_error=None)
            # Repeated POST returns the active key and refreshes its 60-minute TTL.
            listen_key = await asyncio.to_thread(client.create_user_data_listen_key)
            url = f"{DEMO_STREAM_BASE}?{urlencode({'listenKey': listen_key, 'events': 'ORDER_TRADE_UPDATE'})}"
            async with connect(url, open_timeout=15, close_timeout=10,
                               ping_interval=20, ping_timeout=20, max_queue=128) as websocket:
                status.update(state="connected", connected_at=_utc_now(), last_error=None)
                status.pop("retry_in_seconds", None)
                log.info("Binance Futures Demo order stream connected")
                # Events are not replayed across disconnects. Reconcile on every
                # connect before relying on future stream notifications.
                await asyncio.to_thread(sync_futures_demo_trades, settings)
                keepalive_task = asyncio.create_task(_keepalive(client, websocket, status))
                async for raw in websocket:
                    if not await _handle_message(raw, settings, status):
                        await websocket.close(code=1000, reason="listen key expired")
                        break
            status.update(state="reconnecting")
            log.warning("Binance Futures Demo order stream disconnected")
        except asyncio.CancelledError:
            status.update(state="stopped")
            raise
        except Exception as exc:
            # Do not log exception text: some WebSocket errors include the URL,
            # and that URL contains the private listen key.
            status.update(state="reconnecting", last_error=type(exc).__name__)
            if isinstance(exc, NameError):
                # A NameError is a local code fault. Log its stack for diagnosis;
                # unlike general connection errors, it cannot contain a listen key.
                log.exception("Binance Futures Demo order stream code error (NameError)")
            else:
                log.warning("Binance Futures Demo order stream connection failed (%s)", type(exc).__name__)
        finally:
            if keepalive_task:
                keepalive_task.cancel()
                try:
                    await keepalive_task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    log.warning("Binance Futures Demo user stream keepalive task stopped unexpectedly")

        lived_seconds = time.monotonic() - started
        if lived_seconds >= 30:
            retry_delay = 1
        status["reconnects"] = int(status.get("reconnects", 0)) + 1
        status["retry_in_seconds"] = retry_delay
        await asyncio.sleep(retry_delay)
        retry_delay = min(retry_delay * 2, 60)
