"""Signed requests to Binance Spot Demo only. Live order URLs are never used here."""
from decimal import Decimal, ROUND_DOWN
import hashlib
import hmac
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

DEMO_BASE_URL = "https://demo-api.binance.com"
log = logging.getLogger("btc_agent.binance_demo")


class BinanceDemoError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class BinanceDemoClient:
    def __init__(self, api_key: str, api_secret: str):
        if not api_key or not api_secret:
            raise BinanceDemoError("Set Binance Demo API credentials in .env")
        self.api_key = api_key
        self.api_secret = api_secret.encode("utf-8")
        self._time_offset_ms: int | None = None
        self._last_time_sync = 0.0

    def _sync_server_time(self) -> None:
        started_ms = time.time() * 1000
        response = self.request("GET", "/api/v3/time", signed=False)
        finished_ms = time.time() * 1000
        self._time_offset_ms = int(response["serverTime"] - (started_ms + finished_ms) / 2)
        self._last_time_sync = time.monotonic()
        log.info("Synchronized Binance Demo clock (offset %+d ms)", self._time_offset_ms)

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
            url = f"{DEMO_BASE_URL}{path}" + (f"?{query}" if query else "")
            request = urllib.request.Request(
                url,
                data=b"" if method in {"POST", "PUT", "DELETE"} else None,
                method=method,
                headers={"X-MBX-APIKEY": self.api_key, "User-Agent": "btc-demo-dashboard/0.1"},
            )
            try:
                with urllib.request.urlopen(request, timeout=12) as response:
                    raw = response.read()
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:1000]
                try:
                    api_code = json.loads(detail).get("code")
                except (json.JSONDecodeError, AttributeError):
                    api_code = None
                if signed and api_code == -1021 and attempt == 0:
                    log.warning("Binance Demo rejected request timestamp; resynchronizing clock and retrying once")
                    self._time_offset_ms = None
                    self._sync_server_time()
                    continue
                raise BinanceDemoError(f"Binance Demo HTTP {exc.code}: {detail}", exc.code) from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                raise BinanceDemoError(f"Binance Demo request outcome is uncertain: {exc}") from exc
            try:
                return json.loads(raw)
            except json.JSONDecodeError as exc:
                raise BinanceDemoError("Binance Demo returned invalid JSON") from exc
        raise BinanceDemoError("Binance Demo timestamp retry did not complete")

    def place_limit_buy(self, symbol: str, quantity: str, price: str, client_id: str):
        return self.request("POST", "/api/v3/order", {
            "symbol": symbol, "side": "BUY", "type": "LIMIT", "timeInForce": "GTC",
            "quantity": quantity, "price": price, "newClientOrderId": client_id,
            "newOrderRespType": "RESULT",
        })

    def get_order(self, symbol: str, client_id: str):
        return self.request("GET", "/api/v3/order", {"symbol": symbol, "origClientOrderId": client_id})

    def cancel_order(self, symbol: str, client_id: str):
        return self.request("DELETE", "/api/v3/order", {"symbol": symbol, "origClientOrderId": client_id})

    def account(self):
        return self.request("GET", "/api/v3/account", {"omitZeroBalances": "true"})

    def free_btc(self) -> Decimal:
        account = self.account()
        for balance in account.get("balances", []):
            if balance.get("asset") == "BTC":
                return Decimal(balance.get("free", "0"))
        return Decimal("0")

    def place_sell_oco(self, symbol: str, quantity: str, stop: str, target: str, client_id: str):
        return self.request("POST", "/api/v3/orderList/oco", {
            "symbol": symbol, "side": "SELL", "quantity": quantity,
            "aboveType": "LIMIT_MAKER", "abovePrice": target,
            "belowType": "STOP_LOSS", "belowStopPrice": stop,
            "listClientOrderId": client_id,
        })

    def cancel_order_list(self, order_list_id: str):
        return self.request("DELETE", "/api/v3/orderList", {"orderListId": order_list_id})

    def get_order_list(self, order_list_id: str | None = None, client_id: str | None = None):
        params = {"orderListId": order_list_id} if order_list_id else {"origClientOrderId": client_id}
        return self.request("GET", "/api/v3/orderList", params)

    def get_exchange_info(self, symbol: str):
        query = urllib.parse.urlencode({"symbol": symbol})
        url = f"https://data-api.binance.vision/api/v3/exchangeInfo?{query}"
        request = urllib.request.Request(url, headers={"User-Agent": "btc-demo-dashboard/0.1"})
        with urllib.request.urlopen(request, timeout=12) as response:
            return json.loads(response.read())


def floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def decimal_text(value: Decimal) -> str:
    return format(value.normalize(), "f")
