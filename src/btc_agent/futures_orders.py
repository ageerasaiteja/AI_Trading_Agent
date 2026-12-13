"""Manual long/short order submission and reconciliation for USDⓈ-M Futures Demo."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_UP
import logging
import threading
import uuid

from . import database
from .binance_futures_demo import BinanceFuturesDemoClient, BinanceFuturesError, decimal_text, floor_to_step
from .config import Settings

log = logging.getLogger("btc_agent.futures_orders")
_submit_lock = threading.Lock()
_sync_lock = threading.Lock()
FINAL_ENTRY = {"FILLED", "CANCELED", "EXPIRED", "REJECTED"}


def _client(settings: Settings) -> BinanceFuturesDemoClient:
    return BinanceFuturesDemoClient(settings.binance_futures_demo_api_key, settings.binance_futures_demo_api_secret)


def _record_partial_fill(settings: Settings, trade: dict) -> dict:
    database.mark_partial_fill_at(
        settings.database_path, trade["trade_id"], datetime.now(timezone.utc).isoformat()
    )
    return database.get_trade(settings.database_path, trade["trade_id"]) or trade


def _partial_fill_grace_elapsed(settings: Settings, trade: dict) -> bool:
    partial_at = trade.get("partial_fill_at")
    if not partial_at:
        trade = _record_partial_fill(settings, trade)
        partial_at = trade.get("partial_fill_at")
    if not partial_at:
        return False
    detected = datetime.fromisoformat(str(partial_at).replace("Z", "+00:00"))
    if detected.tzinfo is None:
        detected = detected.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) >= detected + timedelta(seconds=settings.partial_fill_grace_seconds)


def _cancel_entry_remainder(settings: Settings, trade: dict, client: BinanceFuturesDemoClient,
                            reason: str) -> dict:
    """Cancel an outstanding entry and persist Binance's final executed quantity."""
    pending = {"SUBMITTING", "UNKNOWN", "NEW", "PARTIALLY_FILLED"}
    if trade.get("entry_status") not in pending:
        return trade
    try:
        order = client.cancel_order(settings.symbol, trade["entry_client_id"])
        executed = Decimal(order.get("executedQty", str(trade.get("executed_qty") or 0)))
        quote = Decimal(order.get("cumQuote", str(trade.get("quote_qty") or 0)))
        average = quote / executed if executed else None
        status = order.get("status", "CANCELED")
        database.update_trade(
            settings.database_path, trade["trade_id"], entry_status=status,
            executed_qty=float(executed), quote_qty=float(quote),
            average_entry=float(average) if average is not None else None,
            last_error=None if status not in pending else f"{reason}: Binance has not confirmed entry cancellation",
        )
        if status in pending:
            raise BinanceFuturesError("Binance has not confirmed cancellation of the remaining entry quantity")
        log.info("Canceled Futures Demo entry remainder: trade_id=%s reason=%s final_status=%s executed=%s",
                 trade["trade_id"][:8], reason, status, executed)
        return database.get_trade(settings.database_path, trade["trade_id"]) or trade
    except Exception as exc:
        database.update_trade(settings.database_path, trade["trade_id"],
                              last_error=f"{reason}: entry cancellation/reconciliation failed: {exc}")
        raise


def _rules(settings: Settings, client: BinanceFuturesDemoClient):
    symbols = client.exchange_info(settings.symbol).get("symbols", [])
    if not symbols:
        raise ValueError(f"Binance did not return Futures rules for {settings.symbol}")
    filters = {item["filterType"]: item for item in symbols[0].get("filters", [])}
    price_step = Decimal(filters["PRICE_FILTER"]["tickSize"])
    qty_filter = filters.get("LOT_SIZE") or filters["MARKET_LOT_SIZE"]
    qty_step = Decimal(qty_filter["stepSize"])
    min_qty = Decimal(qty_filter["minQty"])
    min_notional = Decimal("0")
    for item in symbols[0].get("filters", []):
        if item.get("filterType") in {"MIN_NOTIONAL", "NOTIONAL"}:
            min_notional = Decimal(item.get("notional", item.get("minNotional", "0")))
            break
    return price_step, qty_step, min_qty, min_notional


def _rounded_price(value: Decimal, step: Decimal, rounding) -> Decimal:
    return (value / step).to_integral_value(rounding=rounding) * step


def _flat_account(client: BinanceFuturesDemoClient, symbol: str) -> None:
    positions = client.positions(symbol)
    if any(Decimal(position.get("positionAmt", "0")) != 0 for position in positions):
        raise ValueError("A BTCUSDT Futures position already exists in this Demo account; close or reconcile it before submitting another")
    if client.open_orders(symbol) or client.open_algo_orders(symbol):
        raise ValueError("BTCUSDT Futures Demo already has open orders; clear or reconcile them before submitting another")


def submit_futures_demo_trade(settings: Settings, direction: str, entry: str, investment_usdt: str,
                              stop: str, target: str, entry_expiry_minutes: int = 60) -> dict:
    if settings.symbol != "BTCUSDT":
        raise ValueError("This demo UI only permits BTCUSDT Futures")
    if direction not in {"LONG", "SHORT"}:
        raise ValueError("Direction must be LONG or SHORT")
    if not 15 <= entry_expiry_minutes <= 1440:
        raise ValueError("Entry expiry must be between 15 minutes and 24 hours")
    with _submit_lock:
        active = [row for row in database.active_trades(settings.database_path) if row.get("market_type") == "FUTURES"]
        if active:
            raise ValueError("An app-managed Futures Demo order or position is already active")
        client = _client(settings)
        _flat_account(client, settings.symbol)
        price_step, qty_step, min_qty, min_notional = _rules(settings, client)
        raw_entry, raw_stop, raw_target = Decimal(entry), Decimal(stop), Decimal(target)
        investment = Decimal(investment_usdt)
        if not all(x.is_finite() and x > 0 for x in (raw_entry, raw_stop, raw_target, investment)):
            raise ValueError("Entry, stop, target and notional amount must be positive finite numbers")

        # Preserve protective trigger intent when snapping values to contract tick size.
        entry_d = _rounded_price(raw_entry, price_step, ROUND_DOWN)
        if direction == "LONG":
            stop_d = _rounded_price(raw_stop, price_step, ROUND_DOWN)
            target_d = _rounded_price(raw_target, price_step, ROUND_UP)
            valid_geometry = stop_d < entry_d < target_d
            loss_pct = (entry_d - stop_d) / entry_d * Decimal("100")
            entry_side, exit_side = "BUY", "SELL"
        else:
            stop_d = _rounded_price(raw_stop, price_step, ROUND_UP)
            target_d = _rounded_price(raw_target, price_step, ROUND_DOWN)
            valid_geometry = target_d < entry_d < stop_d
            loss_pct = (stop_d - entry_d) / entry_d * Decimal("100")
            entry_side, exit_side = "SELL", "BUY"
        qty = floor_to_step(investment / entry_d, qty_step)
        if not valid_geometry:
            raise ValueError("For a LONG, require stop < entry < target; for a SHORT, require target < entry < stop")
        if loss_pct > Decimal("0.5"):
            raise ValueError(f"Stop distance is {loss_pct:.6f}%; it must be at most 0.5% from entry")
        if entry_d <= 0 or qty < min_qty or qty * entry_d < min_notional:
            raise ValueError(f"Futures notional/quantity is below Binance's minimum ({min_notional} USDT, {min_qty} BTC)")

        # Respect the account-wide position mode; only set the BTCUSDT margin and leverage.
        one_way = client.one_way_mode()
        position_side = "BOTH" if one_way else direction
        client.ensure_isolated_1x(settings.symbol)

        trade_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        # Binance GTD requires at least 10 minutes lead time and a whole-second
        # timestamp. Round up so request latency cannot shorten the chosen TTL.
        expiry_ms = ((client.server_time_ms() + entry_expiry_minutes * 60_000 + 999) // 1000) * 1000
        expiry_iso = datetime.fromtimestamp(expiry_ms / 1000, timezone.utc).isoformat()
        entry_id = f"BTCFEN_{trade_id[:24]}"
        stop_client_id = f"BTCFSL_{trade_id[:20]}"
        target_client_id = f"BTCFTP_{trade_id[:20]}"
        database.create_trade(settings.database_path, {
            "trade_id": trade_id, "created_at": now, "updated_at": now,
            "market_type": "FUTURES", "symbol": settings.symbol, "side": direction,
            "futures_position_side": position_side,
            "quantity": float(qty), "investment_usdt": float(investment),
            "entry_price": float(entry_d), "stop_loss_price": float(stop_d),
            "take_profit_price": float(target_d), "stop_loss_pct": float(loss_pct),
            "entry_client_id": entry_id, "entry_order_id": None, "entry_status": "SUBMITTING",
            "entry_expires_at": expiry_iso,
            "executed_qty": 0.0, "quote_qty": 0.0, "average_entry": None,
            "protection_status": "NOT_SUBMITTED", "protect_client_id": stop_client_id,
            "protect_order_list_id": None, "futures_stop_algo_id": None,
            "futures_target_algo_id": None, "exit_status": None, "exit_price": None,
            "realized_pnl": None, "closed_at": None, "last_error": None,
        })
        entry_accepted = False
        try:
            log.info("Submitting Futures Demo %s limit entry: trade_id=%s symbol=%s quantity=%s notional=%s USDT entry=%s leverage=1 margin=ISOLATED position_side=%s",
                     direction, trade_id[:8], settings.symbol, decimal_text(qty), decimal_text(investment), decimal_text(entry_d), position_side)
            log.info("Futures Demo entry expiry: trade_id=%s good_till_date=%s", trade_id[:8], expiry_iso)
            order = client.place_limit_entry(settings.symbol, entry_side, position_side,
                                             decimal_text(qty), decimal_text(entry_d), entry_id, expiry_ms)
            entry_accepted = True
            executed = Decimal(order.get("executedQty", "0"))
            quote = Decimal(order.get("cumQuote", "0"))
            average = quote / executed if executed else None
            database.update_trade(settings.database_path, trade_id,
                entry_order_id=str(order.get("orderId", "")), entry_status=order.get("status", "NEW"),
                executed_qty=float(executed), quote_qty=float(quote),
                average_entry=float(average) if average is not None else None, last_error=None)
            log.info("Futures Demo entry response: trade_id=%s order_id=%s status=%s", trade_id[:8], order.get("orderId"), order.get("status", "NEW"))
            if order.get("status") == "PARTIALLY_FILLED":
                trade = database.get_trade(settings.database_path, trade_id) or {}
                _record_partial_fill(settings, trade)
            with _sync_lock:
                trade = database.get_trade(settings.database_path, trade_id)
                if (trade and Decimal(str(trade.get("executed_qty") or 0)) > 0
                        and trade.get("entry_status") in (FINAL_ENTRY | {"PARTIALLY_FILLED"})
                        and trade.get("protection_status") in {"NOT_SUBMITTED", "SUBMITTING", "UNKNOWN"}):
                    _ensure_protection(settings, trade, client)
        except BinanceFuturesError as exc:
            log.error("Futures Demo entry submission failed: trade_id=%s error=%s", trade_id[:8], exc)
            if not entry_accepted and exc.status is not None and 400 <= exc.status < 500:
                database.update_trade(settings.database_path, trade_id, entry_status="REJECTED", last_error=str(exc))
            else:
                try:
                    order = client.order(settings.symbol, client_id=entry_id)
                    database.update_trade(settings.database_path, trade_id,
                        entry_order_id=str(order.get("orderId", "")), entry_status=order.get("status", "UNKNOWN"), last_error=None)
                except Exception:
                    database.update_trade(settings.database_path, trade_id, entry_status="UNKNOWN", last_error=str(exc))
        return database.get_trade(settings.database_path, trade_id)


def _protection_client_ids(trade: dict) -> tuple[str, str]:
    stop_id = trade.get("protect_client_id") or f"BTCFSL_{trade['trade_id'][:20]}"
    target_id = f"BTCFTP_{trade['trade_id'][:20]}"
    return stop_id, target_id


def _query_algo(client: BinanceFuturesDemoClient, algo_id: str | None, client_id: str):
    if algo_id:
        return client.algo_order(algo_id=algo_id)
    return client.algo_order(client_id=client_id)


def _find_or_submit_algo(client: BinanceFuturesDemoClient, trade: dict, algo_id: str | None,
                         client_id: str, side: str, order_type: str, trigger: str) -> dict:
    if algo_id:
        return client.algo_order(algo_id=algo_id)
    try:
        return client.algo_order(client_id=client_id)
    except BinanceFuturesError as exc:
        if exc.code not in {-2011, -2013}:
            raise
    position_side = trade.get("futures_position_side") or ("BOTH" if client.one_way_mode() else trade["side"])
    return client.place_close_algo(trade["symbol"], side, position_side, order_type, trigger, client_id)


def _ensure_protection(settings: Settings, trade: dict, client: BinanceFuturesDemoClient) -> None:
    trade_id = trade["trade_id"]
    database.update_trade(settings.database_path, trade_id, protection_status="SUBMITTING", last_error=None)
    long_position = trade["side"] == "LONG"
    average = Decimal(str(trade.get("average_entry") or trade["entry_price"]))
    stop = Decimal(str(trade["stop_loss_price"]))
    target = Decimal(str(trade["take_profit_price"]))
    loss_pct = ((average - stop) if long_position else (stop - average)) / average * Decimal("100")
    good_levels = stop < average < target if long_position else target < average < stop
    if not good_levels or loss_pct <= 0 or loss_pct > Decimal("0.5"):
        message = f"Actual fill makes stop distance {loss_pct:.6f}% or invalidates exit levels; protective orders were not placed"
        database.update_trade(settings.database_path, trade_id, protection_status="ERROR", last_error=message)
        log.error("Futures Demo protection validation failed: trade_id=%s %s", trade_id[:8], message)
        return
    exit_side = "SELL" if long_position else "BUY"
    stop_id, target_id = _protection_client_ids(trade)
    try:
        stop_order = _find_or_submit_algo(client, trade, trade.get("futures_stop_algo_id"), stop_id,
                                          exit_side, "STOP_MARKET", decimal_text(stop))
        database.update_trade(settings.database_path, trade_id,
                              futures_stop_algo_id=str(stop_order.get("algoId", trade.get("futures_stop_algo_id") or "")))
        target_order = _find_or_submit_algo(client, trade, trade.get("futures_target_algo_id"), target_id,
                                            exit_side, "TAKE_PROFIT_MARKET", decimal_text(target))
        database.update_trade(settings.database_path, trade_id,
                              futures_target_algo_id=str(target_order.get("algoId", trade.get("futures_target_algo_id") or "")),
                              protection_status="ACTIVE", last_error=None)
        log.info("Placed Binance Futures Demo close-position stop/target: trade_id=%s stop_id=%s target_id=%s",
                 trade_id[:8], stop_order.get("algoId"), target_order.get("algoId"))
    except Exception as exc:
        retryable = isinstance(exc, BinanceFuturesError) and (exc.status is None or exc.status >= 500 or exc.status == 429)
        state = "UNKNOWN" if retryable else "ERROR"
        database.update_trade(settings.database_path, trade_id, protection_status=state, last_error=str(exc))
        log.exception("Could not establish Futures Demo stop and target: trade_id=%s", trade_id[:8])


def _close_trade(settings: Settings, trade: dict, client: BinanceFuturesDemoClient,
                 closed_order: dict, sibling_algo_id: str | None, exit_reason: str) -> None:
    qty = Decimal(str(closed_order.get("executedQty", "0")))
    exit_price = Decimal(str(closed_order.get("avgPrice", "0")))
    if qty <= 0 or exit_price <= 0:
        return
    entry = Decimal(str(trade.get("average_entry") or trade["entry_price"]))
    pnl = (exit_price - entry) * qty if trade["side"] == "LONG" else (entry - exit_price) * qty
    if sibling_algo_id:
        try:
            client.cancel_algo_order(sibling_algo_id)
        except BinanceFuturesError as exc:
            # The sibling may already have been cancelled by Binance after the position closes.
            if exc.code not in {-2011, -2013}:
                log.warning("Could not cancel sibling Futures algo order for trade %s: %s", trade["trade_id"][:8], exc)
    database.update_trade(settings.database_path, trade["trade_id"], protection_status="COMPLETE",
                          exit_status="FILLED", exit_price=float(exit_price), realized_pnl=float(pnl),
                          closed_at=datetime.now(timezone.utc).isoformat(), last_error=None,
                          exit_reason=exit_reason)
    log.info("Futures Demo trade closed: trade_id=%s exit=%s gross_pnl=%s USDT", trade["trade_id"][:8], exit_price, pnl)


def _finish_manual_close(settings: Settings, trade: dict, client: BinanceFuturesDemoClient,
                         order: dict) -> None:
    qty = Decimal(str(order.get("executedQty", "0")))
    if qty <= 0:
        raise BinanceFuturesError("Binance returned a filled close order with no executed quantity")
    average = Decimal(str(order.get("avgPrice", "0")))
    if average <= 0:
        quote = Decimal(str(order.get("cumQuote", "0")))
        if quote > 0:
            order = {**order, "avgPrice": str(quote / qty)}
    for algo_id in (trade.get("futures_stop_algo_id"), trade.get("futures_target_algo_id")):
        if not algo_id:
            continue
        try:
            client.cancel_algo_order(str(algo_id))
        except BinanceFuturesError as exc:
            if exc.code not in {-2011, -2013}:
                log.warning("Could not cancel Futures protection after manual close: trade_id=%s algo_id=%s error=%s",
                            trade["trade_id"][:8], algo_id, exc)
    _close_trade(settings, trade, client, order, None, "MANUAL")


def _reconcile_manual_close(settings: Settings, trade: dict, client: BinanceFuturesDemoClient) -> bool:
    client_id = trade.get("manual_close_client_id")
    if not client_id or trade.get("exit_status") not in {"SUBMITTING", "UNKNOWN", "NEW", "PARTIALLY_FILLED"}:
        return False
    try:
        order = client.order(settings.symbol, client_id=str(client_id))
    except BinanceFuturesError as exc:
        if exc.code == -2013:
            database.update_trade(settings.database_path, trade["trade_id"], exit_status="UNKNOWN",
                                  last_error="Binance has not confirmed the manual close order yet; keeping protection active")
            return False
        database.update_trade(settings.database_path, trade["trade_id"], exit_status="UNKNOWN", last_error=str(exc))
        return False
    status = order.get("status", "UNKNOWN")
    if status == "FILLED":
        _finish_manual_close(settings, trade, client, order)
        return True
    if status in {"NEW", "PARTIALLY_FILLED"}:
        database.update_trade(settings.database_path, trade["trade_id"], exit_status=status, last_error=None)
        return True
    database.update_trade(settings.database_path, trade["trade_id"], exit_status=status,
                          last_error=f"Manual close order ended with status {status}")
    return False


def close_futures_demo_trade(settings: Settings, trade_id: str) -> dict:
    """Close only this app-managed Futures Demo position with a market order."""
    if not settings.binance_futures_demo_api_key or not settings.binance_futures_demo_api_secret:
        raise BinanceFuturesError("Binance Futures Demo API credentials are not configured")
    with _sync_lock:
        trade = database.get_trade(settings.database_path, trade_id)
        if not trade:
            raise ValueError("Trade not found")
        if trade.get("market_type") != "FUTURES":
            raise ValueError("Only Futures Demo trades can be closed here")
        if trade.get("closed_at"):
            return trade
        if Decimal(str(trade.get("executed_qty") or 0)) <= 0 or trade.get("protection_status") != "ACTIVE":
            raise ValueError("This trade has no filled, protected Futures position to close")

        client = _client(settings)
        pending_status = trade.get("exit_status")
        if trade.get("manual_close_client_id") and pending_status in {"SUBMITTING", "UNKNOWN", "NEW", "PARTIALLY_FILLED"}:
            _reconcile_manual_close(settings, trade, client)
            trade = database.get_trade(settings.database_path, trade_id) or trade
            if trade.get("closed_at"):
                return trade
            if trade.get("exit_status") in {"SUBMITTING", "UNKNOWN", "NEW", "PARTIALLY_FILLED"}:
                raise ValueError("A close order is already pending or its Binance status is uncertain; refresh before retrying")

        if trade.get("entry_status") in {"SUBMITTING", "UNKNOWN", "NEW", "PARTIALLY_FILLED"}:
            trade = _cancel_entry_remainder(settings, trade, client, "Manual position close")

        position_side = trade.get("futures_position_side") or "BOTH"
        position_rows = client.positions(settings.symbol)
        matching = [row for row in position_rows
                    if (row.get("positionSide", "BOTH") == position_side)
                    and Decimal(str(row.get("positionAmt", "0"))) != 0]
        if position_side == "BOTH":
            matching = [row for row in matching if
                        (Decimal(str(row.get("positionAmt", "0"))) > 0) == (trade["side"] == "LONG")]
        position_qty = sum((abs(Decimal(str(row.get("positionAmt", "0")))) for row in matching), Decimal("0"))
        if position_qty <= 0:
            _sync_futures_demo_trades(settings)
            refreshed = database.get_trade(settings.database_path, trade_id) or trade
            if refreshed.get("closed_at"):
                return refreshed
            raise ValueError("Binance reports no open position for this trade; refresh its status before closing")

        info = client.exchange_info(settings.symbol).get("symbols", [])
        if not info:
            raise BinanceFuturesError("Binance did not return Futures quantity rules")
        filters = {item["filterType"]: item for item in info[0].get("filters", [])}
        quantity_filter = filters.get("MARKET_LOT_SIZE") or filters.get("LOT_SIZE")
        if not quantity_filter:
            raise BinanceFuturesError("Binance did not return market quantity rules")
        step = Decimal(quantity_filter["stepSize"])
        min_qty = Decimal(quantity_filter.get("minQty", "0"))
        max_qty = Decimal(quantity_filter.get("maxQty", "0"))
        quantity = floor_to_step(position_qty, step)
        recorded_qty = Decimal(str(trade.get("executed_qty") or 0))
        if quantity <= 0 or quantity != position_qty or quantity < min_qty or (max_qty > 0 and quantity > max_qty):
            raise ValueError("The live position quantity does not match Binance market-order rules; reconcile it before closing")
        if abs(position_qty - recorded_qty) >= step:
            raise ValueError("The Binance position size differs from this app trade; reconcile it before closing")

        client_id = trade.get("manual_close_client_id")
        if not client_id or pending_status in {"REJECTED", "CANCELED", "EXPIRED"}:
            client_id = f"BTCFCL_{trade_id[:16]}_{uuid.uuid4().hex[:8]}"
        database.update_trade(settings.database_path, trade_id, manual_close_client_id=client_id,
                              exit_status="SUBMITTING", last_error=None)
        close_side = "SELL" if trade["side"] == "LONG" else "BUY"
        try:
            order = client.place_market_close(settings.symbol, close_side, position_side,
                                              decimal_text(quantity), str(client_id), position_side == "BOTH")
        except BinanceFuturesError as exc:
            # A timeout can happen after Binance accepted the close; reconcile by
            # deterministic client order ID before reporting failure or retrying.
            try:
                order = client.order(settings.symbol, client_id=str(client_id))
            except BinanceFuturesError:
                database.update_trade(settings.database_path, trade_id, exit_status="UNKNOWN", last_error=str(exc))
                raise
        status = order.get("status", "UNKNOWN")
        if status == "FILLED":
            _finish_manual_close(settings, trade, client, order)
        elif status in {"NEW", "PARTIALLY_FILLED"}:
            database.update_trade(settings.database_path, trade_id, exit_status=status, last_error=None)
        else:
            database.update_trade(settings.database_path, trade_id, exit_status=status,
                                  last_error=f"Market close order ended with status {status}")
            raise BinanceFuturesError(f"Binance Futures Demo close order status: {status}")
        return database.get_trade(settings.database_path, trade_id) or trade


def sync_futures_demo_trades(settings: Settings) -> None:
    # WebSocket events and the REST safety poll can arrive together. Serialize
    # reconciliation so they cannot race to place duplicate protective orders.
    if not _sync_lock.acquire(blocking=False):
        return
    try:
        _sync_futures_demo_trades(settings)
    finally:
        _sync_lock.release()


def handle_futures_order_update(settings: Settings, order_update: dict) -> None:
    """Use the stream fill payload directly to protect an entry without polling delay."""
    if not settings.binance_futures_demo_api_key or not settings.binance_futures_demo_api_secret:
        return
    with _sync_lock:
        client_order_id = order_update.get("c")
        trade = next((row for row in database.active_trades(settings.database_path)
                      if row.get("market_type") == "FUTURES"
                      and row.get("entry_client_id") == client_order_id), None)
        if not trade:
            # This may be an exit fill. Run the same REST reconciliation used
            # by the backup poll so the sibling exit can be canceled and P&L saved.
            _sync_futures_demo_trades(settings)
            return

        status = order_update.get("X", trade.get("entry_status", "UNKNOWN"))
        executed = Decimal(str(order_update.get("z", trade.get("executed_qty") or 0)))
        average_text = order_update.get("ap")
        average = Decimal(str(average_text)) if average_text and Decimal(str(average_text)) > 0 else None
        quote = average * executed if average is not None else Decimal(str(trade.get("quote_qty") or 0))

        if status == "PARTIALLY_FILLED":
            trade = _record_partial_fill(settings, trade)

        database.update_trade(settings.database_path, trade["trade_id"],
            entry_status=status, executed_qty=float(executed), quote_qty=float(quote),
            average_entry=float(average) if average is not None else None, last_error=None)
        trade = database.get_trade(settings.database_path, trade["trade_id"]) or trade
        if executed > 0 and status in (FINAL_ENTRY | {"PARTIALLY_FILLED"}) and trade.get("protection_status") in {
            "NOT_SUBMITTED", "SUBMITTING", "UNKNOWN"
        }:
            log.info("WebSocket confirmed Futures Demo entry fill; submitting protection immediately while entry remains active: trade_id=%s status=%s",
                     trade["trade_id"][:8], status)
            _ensure_protection(settings, trade, client)
        _sync_futures_demo_trades(settings)


def _sync_futures_demo_trades(settings: Settings) -> None:
    if not settings.binance_futures_demo_api_key or not settings.binance_futures_demo_api_secret:
        return
    client = _client(settings)
    for trade in (row for row in database.active_trades(settings.database_path) if row.get("market_type") == "FUTURES"):
        trade_id = trade["trade_id"]
        if trade.get("manual_close_client_id") and trade.get("exit_status") in {"SUBMITTING", "UNKNOWN", "NEW", "PARTIALLY_FILLED"}:
            if _reconcile_manual_close(settings, trade, client):
                continue
            trade = database.get_trade(settings.database_path, trade_id) or trade
        if trade["entry_status"] in {"SUBMITTING", "UNKNOWN", "NEW", "PARTIALLY_FILLED"}:
            try:
                order = client.order(settings.symbol, client_id=trade["entry_client_id"])
                executed = Decimal(order.get("executedQty", "0"))
                quote = Decimal(order.get("cumQuote", "0"))
                average = quote / executed if executed else None
                status = order.get("status", trade["entry_status"])
                database.update_trade(settings.database_path, trade_id, entry_order_id=str(order.get("orderId", "")),
                    entry_status=status, executed_qty=float(executed), quote_qty=float(quote),
                    average_entry=float(average) if average is not None else None, last_error=None)
                trade = database.get_trade(settings.database_path, trade_id) or trade
                if status == "PARTIALLY_FILLED":
                    trade = _record_partial_fill(settings, trade)
            except Exception as exc:
                database.update_trade(settings.database_path, trade_id, last_error=f"Futures entry status check: {exc}")
                continue

        if float(trade.get("executed_qty") or 0) <= 0:
            continue
        # Retry this known stale error on the Futures API. Older app builds
        # could record it against a Futures row without placing protection.
        if (trade.get("protection_status") == "ERROR"
                and trade.get("last_error") == "No free BTC is available for the protective exit order"):
            database.update_trade(settings.database_path, trade_id,
                                  protection_status="NOT_SUBMITTED", last_error=None)
            trade = database.get_trade(settings.database_path, trade_id) or trade
        if (trade["entry_status"] in (FINAL_ENTRY | {"PARTIALLY_FILLED"})
                and trade["protection_status"] in {"NOT_SUBMITTED", "SUBMITTING", "UNKNOWN"}):
            # Unknown network/server outcomes are retried only after idempotent client-ID reconciliation.
            _ensure_protection(settings, trade, client)
            trade = database.get_trade(settings.database_path, trade_id) or trade

        if (trade.get("entry_status") == "PARTIALLY_FILLED"
                and _partial_fill_grace_elapsed(settings, trade)):
            try:
                trade = _cancel_entry_remainder(settings, trade, client, "Partial-fill grace period elapsed")
            except Exception as exc:
                log.warning("Futures Demo partial-entry cancellation will be retried: trade_id=%s error=%s",
                            trade_id[:8], exc)
                continue
        if trade.get("protection_status") != "ACTIVE":
            continue
        try:
            stop_id, target_id = _protection_client_ids(trade)
            stop_algo = _query_algo(client, trade.get("futures_stop_algo_id"), stop_id)
            target_algo = _query_algo(client, trade.get("futures_target_algo_id"), target_id)
            for current, sibling, exit_reason in ((stop_algo, target_algo, "STOP_LOSS"),
                                                  (target_algo, stop_algo, "TAKE_PROFIT")):
                triggered_order_id = current.get("actualOrderId") or current.get("orderId")
                if current.get("algoStatus") in {"TRIGGERED", "FINISHED"} and triggered_order_id:
                    closed_order = client.order(settings.symbol, order_id=str(triggered_order_id))
                    if closed_order.get("status") == "FILLED":
                        if trade.get("entry_status") in {"SUBMITTING", "UNKNOWN", "NEW", "PARTIALLY_FILLED"}:
                            trade = _cancel_entry_remainder(
                                settings, trade, client, "Protective exit triggered"
                            )
                        _close_trade(settings, trade, client, closed_order,
                                     str(sibling.get("algoId", "")) or None, exit_reason)
                        break
        except Exception as exc:
            database.update_trade(settings.database_path, trade_id, last_error=f"Futures protection status check: {exc}")
