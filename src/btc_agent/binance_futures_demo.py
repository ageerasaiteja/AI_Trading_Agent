"""Signed requests to Binance USDⓈ-M Futures Demo only."""
from decimal import Decimal, ROUND_DOWN
import hashlib
import hmac
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

DEMO_BASE_URL = "https://demo-fapi.binance.com"
log = logging.getLogger("btc_agent.binance_futures_demo")


class BinanceFuturesError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, code: int | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


class BinanceFuturesDemoClient:
    def __init__(self, api_key: str, api_secret: str):
        if not api_key or not api_secret:
            raise BinanceFuturesError("Set Binance Futures Demo API credentials in .env")
        self.api_key = api_key
        self.api_secret = api_secret.encode("utf-8")
        self._time_offset_ms: int | None = None
        self._last_time_sync = 0.0

    def _sync_server_time(self) -> None:
        started = time.time() * 1000
        response = self.request("GET", "/fapi/v1/time", signed=False)
        finished = time.time() * 1000
        self._time_offset_ms = int(response["serverTime"] - (started + finished) / 2)
        self._last_time_sync = time.monotonic()
        log.info("Synchronized Binance Futures Demo clock (offset %+d ms)", self._time_offset_ms)

    def server_time_ms(self) -> int:
        """Return Binance-aligned epoch milliseconds, syncing before use if needed."""
        if self._time_offset_ms is None or time.monotonic() - self._last_time_sync >= 300:
            self._sync_server_time()
        return int(time.time() * 1000) + (self._time_offset_ms or 0)

    def request(self, method: str, path: str, params: dict | None = None, signed: bool = True):
        if signed and (self._time_offset_ms is None or time.monotonic() - self._last_time_sync >= 300):
            self._sync_server_time()
        for attempt in range(2 if signed else 1):
            values = dict(params or {})
            if signed:
                values["timestamp"] = int(time.time() * 1000) + (self._time_offset_ms or 0)
                values.setdefault("recvWindow", 10000)
            query = urllib.parse.urlencode(values)
            if signed:
                signature = hmac.new(self.api_secret, query.encode("utf-8"), hashlib.sha256).hexdigest()
                query = f"{query}&signature={signature}"
            request = urllib.request.Request(
                f"{DEMO_BASE_URL}{path}" + (f"?{query}" if query else ""),
                data=b"" if method in {"POST", "PUT", "DELETE"} else None,
                method=method,
                headers={"X-MBX-APIKEY": self.api_key, "User-Agent": "btc-futures-demo-dashboard/0.1"},
            )
            try:
                with urllib.request.urlopen(request, timeout=12) as response:
                    raw = response.read()
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:1000]
                try:
                    code = json.loads(detail).get("code")
                except (json.JSONDecodeError, AttributeError):
                    code = None
                if signed and code == -1021 and attempt == 0:
                    log.warning("Binance Futures Demo rejected timestamp; resynchronizing and retrying once")
                    self._time_offset_ms = None
                    self._sync_server_time()
                    continue
                # Do not include credentials/signature in errors or logs.
                raise BinanceFuturesError(f"Binance Futures Demo HTTP {exc.code}: {detail}", exc.code, code) from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                raise BinanceFuturesError(f"Binance Futures Demo request outcome is uncertain: {type(exc).__name__}") from exc
            try:
                return json.loads(raw)
            except json.JSONDecodeError as exc:
                raise BinanceFuturesError("Binance Futures Demo returned invalid JSON") from exc
        raise BinanceFuturesError("Binance Futures Demo timestamp retry did not complete")

    def exchange_info(self, symbol: str):
        return self.request("GET", "/fapi/v1/exchangeInfo", {"symbol": symbol}, signed=False)

    def one_way_mode(self) -> bool:
        return not bool(self.request("GET", "/fapi/v1/positionSide/dual").get("dualSidePosition"))

    def ensure_isolated_1x(self, symbol: str) -> None:
        try:
            self.request("POST", "/fapi/v1/marginType", {"symbol": symbol, "marginType": "ISOLATED"})
        except BinanceFuturesError as exc:
            if exc.code != -4046:  # already set to requested margin type
                raise
        self.request("POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": 1})

    def positions(self, symbol: str) -> list[dict]:
        return self.request("GET", "/fapi/v3/positionRisk", {"symbol": symbol})

    def open_orders(self, symbol: str) -> list[dict]:
        return self.request("GET", "/fapi/v1/openOrders", {"symbol": symbol})

    def open_algo_orders(self, symbol: str) -> list[dict]:
        return self.request("GET", "/fapi/v1/openAlgoOrders", {"symbol": symbol})

    def create_user_data_listen_key(self) -> str:
        response = self.request("POST", "/fapi/v1/listenKey", signed=False)
        listen_key = response.get("listenKey")
        if not listen_key:
            raise BinanceFuturesError("Binance Futures Demo did not return a user-data listen key")
        return str(listen_key)

    def keepalive_user_data_listen_key(self) -> None:
        self.request("PUT", "/fapi/v1/listenKey", signed=False)

    def place_limit_entry(self, symbol: str, side: str, position_side: str, quantity: str, price: str,
                          client_id: str, good_till_date_ms: int):
        return self.request("POST", "/fapi/v1/order", {
            "symbol": symbol, "side": side, "positionSide": position_side, "type": "LIMIT",
            "timeInForce": "GTD", "goodTillDate": good_till_date_ms,
            "quantity": quantity, "price": price,
            "newClientOrderId": client_id, "newOrderRespType": "RESULT",
        })

    def order(self, symbol: str, client_id: str | None = None, order_id: str | None = None):
        params = {"symbol": symbol, "orderId": order_id} if order_id else {"symbol": symbol, "origClientOrderId": client_id}
        return self.request("GET", "/fapi/v1/order", params)

    def cancel_order(self, symbol: str, client_id: str):
        return self.request("DELETE", "/fapi/v1/order", {"symbol": symbol, "origClientOrderId": client_id})

    def place_market_close(self, symbol: str, side: str, position_side: str, quantity: str,
                           client_id: str, reduce_only: bool):
        params = {
            "symbol": symbol, "side": side, "positionSide": position_side,
            "type": "MARKET", "quantity": quantity,
            "newClientOrderId": client_id, "newOrderRespType": "RESULT",
        }
        # Binance does not accept reduceOnly in Hedge Mode; positionSide scopes
        # the close to the selected LONG or SHORT position there.
        if reduce_only:
            params["reduceOnly"] = "true"
        return self.request("POST", "/fapi/v1/order", params)

    def place_close_algo(self, symbol: str, side: str, position_side: str, order_type: str, trigger: str, client_id: str):
        return self.request("POST", "/fapi/v1/algoOrder", {
            "algoType": "CONDITIONAL", "symbol": symbol, "side": side,
            "positionSide": position_side, "type": order_type, "triggerPrice": trigger,
            "workingType": "MARK_PRICE", "closePosition": "true",
            "clientAlgoId": client_id, "newOrderRespType": "RESULT",
        })

    def algo_order(self, algo_id: str | None = None, client_id: str | None = None):
        params = {"algoId": algo_id} if algo_id else {"clientAlgoId": client_id}
        return self.request("GET", "/fapi/v1/algoOrder", params)

    def cancel_algo_order(self, algo_id: str):
        return self.request("DELETE", "/fapi/v1/algoOrder", {"algoId": algo_id})


def floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def decimal_text(value: Decimal) -> str:
    return format(value.normalize(), "f")
