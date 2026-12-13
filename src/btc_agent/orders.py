"""Manual order submission and reconciliation for Binance Spot Demo."""
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_UP
import logging
import uuid

from . import database
from .binance_demo import BinanceDemoClient, BinanceDemoError, decimal_text, floor_to_step
from .config import Settings

log = logging.getLogger("btc_agent.orders")
FINAL_ENTRY = {"FILLED", "CANCELED", "EXPIRED", "REJECTED"}


def _client(settings: Settings) -> BinanceDemoClient:
    return BinanceDemoClient(settings.binance_demo_api_key, settings.binance_demo_api_secret)


def _rules(settings: Settings) -> tuple[Decimal, Decimal, Decimal]:
    response = _client(settings).get_exchange_info(settings.symbol)
    symbols = response.get("symbols", [])
    if not symbols:
        raise ValueError(f"Binance did not return trading rules for {settings.symbol}")
    filters = {item["filterType"]: item for item in symbols[0].get("filters", [])}
    price_step = Decimal(filters["PRICE_FILTER"]["tickSize"])
    quantity_step = Decimal(filters["LOT_SIZE"]["stepSize"])
    min_notional = Decimal("0")
    for name in ("NOTIONAL", "MIN_NOTIONAL"):
        if name in filters:
            min_notional = Decimal(filters[name].get("minNotional", "0"))
            break
    return price_step, quantity_step, min_notional


def submit_demo_trade(settings: Settings, entry: str, investment_usdt: str, stop: str, target: str) -> dict:
    if settings.symbol != "BTCUSDT":
        raise ValueError("This demo UI only permits BTCUSDT")
    client = _client(settings)
    price_step, quantity_step, min_notional = _rules(settings)
    entry_d = floor_to_step(Decimal(entry), price_step)
    if entry_d <= 0:
        raise ValueError("Entry price is below Binance's minimum price increment")
    stop_d = floor_to_step(Decimal(stop), price_step)
    target_d = (Decimal(target) / price_step).to_integral_value(rounding=ROUND_UP) * price_step
    investment_d = Decimal(investment_usdt)
    if not investment_d.is_finite() or investment_d <= 0:
        raise ValueError("Investment amount must be a positive USDT amount")
    # Convert the user's quote-currency budget into BTC and round down to Binance's lot step.
    quantity_d = floor_to_step(investment_d / entry_d, quantity_step)
    if min(entry_d, stop_d, target_d, quantity_d) <= 0:
        raise ValueError("Entry, stop, target and quantity must be positive")
    if not stop_d < entry_d < target_d:
        raise ValueError("For a Spot long, stop loss must be below entry and take-profit above entry")
    loss_pct = (entry_d - stop_d) / entry_d * Decimal("100")
    if loss_pct > Decimal("0.5"):
        raise ValueError(f"Stop loss is {loss_pct:.4f}%; it must be at most 0.5% from entry")
    if quantity_d * entry_d < min_notional:
        raise ValueError(f"Order is below Binance's minimum notional ({min_notional} USDT)")

    trade_id = uuid.uuid4().hex
    now = datetime.now(timezone.utc).isoformat()
    entry_client_id = f"BTCUI_{trade_id[:25]}"
    protect_client_id = f"BTCOCO_{trade_id[:22]}"
    database.create_trade(settings.database_path, {
        "trade_id": trade_id, "created_at": now, "updated_at": now,
        "symbol": settings.symbol, "side": "BUY", "quantity": float(quantity_d),
        "investment_usdt": float(investment_d),
        "entry_price": float(entry_d), "stop_loss_price": float(stop_d),
        "take_profit_price": float(target_d), "stop_loss_pct": float(loss_pct),
        "entry_client_id": entry_client_id, "entry_order_id": None,
        "entry_status": "SUBMITTING", "executed_qty": 0.0, "quote_qty": 0.0,
        "average_entry": None, "protection_status": "NOT_SUBMITTED",
        "protect_client_id": protect_client_id, "protect_order_list_id": None,
        "exit_status": None, "exit_price": None, "realized_pnl": None,
        "closed_at": None, "last_error": None,
    })

    try:
        log.info(
            "Submitting Binance Demo limit buy: trade_id=%s symbol=%s quantity=%s entry=%s budget=%s stop=%s target=%s",
            trade_id[:8], settings.symbol, decimal_text(quantity_d), decimal_text(entry_d),
            decimal_text(investment_d), decimal_text(stop_d), decimal_text(target_d),
        )
        order = client.place_limit_buy(settings.symbol, decimal_text(quantity_d), decimal_text(entry_d), entry_client_id)
        executed_qty = Decimal(order.get("executedQty", "0"))
        quote_qty = Decimal(order.get("cummulativeQuoteQty", "0"))
        average_entry = quote_qty / executed_qty if executed_qty > 0 else None
        database.update_trade(
            settings.database_path, trade_id,
            entry_order_id=str(order.get("orderId", "")),
            entry_status=order.get("status", "NEW"),
            executed_qty=float(executed_qty), quote_qty=float(quote_qty),
            average_entry=float(average_entry) if average_entry is not None else None,
            last_error=None,
        )
        log.info(
            "Binance Demo entry response: trade_id=%s order_id=%s status=%s",
            trade_id[:8], order.get("orderId"), order.get("status", "NEW"),
        )
    except BinanceDemoError as exc:
        log.error("Binance Demo entry submission failed: trade_id=%s error=%s", trade_id[:8], exc)
        if exc.status is not None and 400 <= exc.status < 500:
            database.update_trade(settings.database_path, trade_id, entry_status="REJECTED", last_error=str(exc))
        else:
            # A timeout can happen after Binance accepted the order: reconcile by client ID, never repost blindly.
            try:
                order = client.get_order(settings.symbol, entry_client_id)
                database.update_trade(
                    settings.database_path, trade_id,
                    entry_order_id=str(order.get("orderId", "")),
                    entry_status=order.get("status", "UNKNOWN"), last_error=None,
                )
            except Exception:
                database.update_trade(settings.database_path, trade_id, entry_status="UNKNOWN", last_error=str(exc))
    result = database.get_trade(settings.database_path, trade_id)
    return result


def _ensure_protection(settings: Settings, trade: dict, client: BinanceDemoClient) -> None:
    database.update_trade(settings.database_path, trade["trade_id"], protection_status="SUBMITTING", last_error=None)
    try:
        available = client.free_btc()
        price_step, quantity_step, _ = _rules(settings)
        qty = floor_to_step(min(available, Decimal(str(trade["executed_qty"]))), quantity_step)
        if qty <= 0:
            raise ValueError("No free BTC is available for the protective exit order")
        stop = Decimal(str(trade["stop_loss_price"]))
        target = Decimal(str(trade["take_profit_price"]))
        # Recheck stop distance against actual average fill, not only the requested entry.
        avg_entry = Decimal(str(trade["average_entry"] or trade["entry_price"]))
        actual_loss_pct = (avg_entry - stop) / avg_entry * Decimal("100")
        if actual_loss_pct <= 0 or actual_loss_pct > Decimal("0.5"):
            raise ValueError(f"Actual fill makes stop distance {actual_loss_pct:.4f}%; protective order not submitted")
        response = client.place_sell_oco(
            settings.symbol, decimal_text(qty), decimal_text(stop), decimal_text(target), trade["protect_client_id"]
        )
        database.update_trade(
            settings.database_path, trade["trade_id"],
            protection_status="ACTIVE", protect_order_list_id=str(response.get("orderListId")), last_error=None,
        )
        log.info("Placed Binance Demo OCO protection for trade %s", trade["trade_id"][:8])
    except Exception as exc:
        # Avoid duplicate protective orders after uncertain network outcomes.
        if isinstance(exc, BinanceDemoError) and (exc.status is None or exc.status >= 500):
            try:
                found = client.get_order_list(client_id=trade["protect_client_id"])
                database.update_trade(
                    settings.database_path, trade["trade_id"],
                    protection_status="ACTIVE", protect_order_list_id=str(found.get("orderListId")), last_error=None,
                )
                return
            except Exception:
                state = "UNKNOWN"
        else:
            state = "ERROR"
        database.update_trade(settings.database_path, trade["trade_id"], protection_status=state, last_error=str(exc))
        log.exception("Could not establish Binance Demo protective OCO for trade %s", trade["trade_id"][:8])


def sync_demo_trades(settings: Settings) -> None:
    if not settings.binance_demo_api_key or not settings.binance_demo_api_secret:
        return
    client = _client(settings)
    # This tracker uses Spot endpoints and BTC balance. Never let it inspect
    # or mutate Futures records; the Futures tracker owns those positions.
    for trade in (row for row in database.active_trades(settings.database_path)
                  if row.get("market_type", "SPOT") == "SPOT"):
        trade_id = trade["trade_id"]
        status = trade["entry_status"]
        needs_fill_reconciliation = status == "FILLED" and float(trade.get("executed_qty") or 0) <= 0
        if status in {"SUBMITTING", "UNKNOWN", "NEW", "PARTIALLY_FILLED"} or needs_fill_reconciliation:
            try:
                order = client.get_order(settings.symbol, trade["entry_client_id"])
                executed = Decimal(order.get("executedQty", "0"))
                quote = Decimal(order.get("cummulativeQuoteQty", "0"))
                average = quote / executed if executed > 0 else None
                database.update_trade(
                    settings.database_path, trade_id,
                    entry_order_id=str(order.get("orderId", trade.get("entry_order_id") or "")),
                    entry_status=order.get("status", status),
                    executed_qty=float(executed), quote_qty=float(quote),
                    average_entry=float(average) if average is not None else None,
                    last_error=None,
                )
                trade.update(database.get_trade(settings.database_path, trade_id) or {})
                if order.get("status") == "PARTIALLY_FILLED" and executed > 0:
                    # Stop the unfilled remainder before protecting the filled BTC with OCO.
                    canceled = client.cancel_order(settings.symbol, trade["entry_client_id"])
                    database.update_trade(
                        settings.database_path, trade_id,
                        entry_status=canceled.get("status", "CANCELED"), last_error=None,
                    )
                    trade = database.get_trade(settings.database_path, trade_id) or trade
            except Exception as exc:
                database.update_trade(settings.database_path, trade_id, last_error=f"Entry status check: {exc}")
                continue

        if float(trade.get("executed_qty") or 0) > 0:
            if trade["protection_status"] == "NOT_SUBMITTED" and trade["entry_status"] in FINAL_ENTRY:
                _ensure_protection(settings, trade, client)
                trade = database.get_trade(settings.database_path, trade_id) or trade
            elif trade["protection_status"] == "SUBMITTING":
                # Recover after process restart: check by our deterministic OCO client ID, never submit twice.
                try:
                    found = client.get_order_list(client_id=trade["protect_client_id"])
                    database.update_trade(
                        settings.database_path, trade_id,
                        protection_status="ACTIVE", protect_order_list_id=str(found.get("orderListId")), last_error=None,
                    )
                    trade = database.get_trade(settings.database_path, trade_id) or trade
                except Exception:
                    database.update_trade(settings.database_path, trade_id, protection_status="UNKNOWN", last_error="OCO submission needs reconciliation")
            elif trade["protection_status"] == "ACTIVE" and trade.get("protect_order_list_id"):
                try:
                    listing = client.get_order_list(order_list_id=str(trade["protect_order_list_id"]))
                    if listing.get("listOrderStatus") == "ALL_DONE":
                        exit_fill = None
                        for item in listing.get("orders", []):
                            try:
                                leg = client.request("GET", "/api/v3/order", {
                                    "symbol": settings.symbol, "orderId": item["orderId"]
                                })
                                if leg.get("status") == "FILLED":
                                    exit_fill = leg
                                    break
                            except Exception:
                                continue
                        if exit_fill:
                            exit_qty = Decimal(exit_fill.get("executedQty", "0"))
                            exit_quote = Decimal(exit_fill.get("cummulativeQuoteQty", "0"))
                            exit_avg = exit_quote / exit_qty if exit_qty else Decimal("0")
                            entry_avg = Decimal(str(trade.get("average_entry") or trade["entry_price"]))
                            pnl = (exit_avg - entry_avg) * exit_qty
                            database.update_trade(
                                settings.database_path, trade_id, protection_status="COMPLETE",
                                exit_status="FILLED", exit_price=float(exit_avg), realized_pnl=float(pnl),
                                closed_at=datetime.now(timezone.utc).isoformat(), last_error=None,
                            )
                        else:
                            database.update_trade(
                                settings.database_path, trade_id, protection_status="COMPLETE",
                                exit_status="DONE_NO_FILL", closed_at=datetime.now(timezone.utc).isoformat(),
                            )
                except Exception as exc:
                    database.update_trade(settings.database_path, trade_id, last_error=f"OCO status check: {exc}")
