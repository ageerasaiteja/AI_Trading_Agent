"""Read-only BTC market and RSS news sources."""
from datetime import datetime, timezone
import json
import logging
import time
import urllib.parse
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

from .config import Settings

log = logging.getLogger("btc_agent.feeds")
HTTP_TIMEOUT_SECONDS = 15
TRANSIENT_RETRIES = 2

RSS_FEEDS = {
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "Bitcoin Magazine": "https://bitcoinmagazine.com/.rss/full/",
}


def _get_json(url: str, timeout: int = HTTP_TIMEOUT_SECONDS, retries: int = TRANSIENT_RETRIES):
    request = urllib.request.Request(url, headers={"User-Agent": "btc-market-monitor/0.1"})
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            if exc.code not in {429, 500, 502, 503, 504} or attempt >= retries:
                raise
            delay = attempt + 1
            log.warning("Transient HTTP %s from %s; retrying in %ss (%s/%s)", exc.code, url, delay, attempt + 1, retries)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if attempt >= retries:
                raise
            delay = attempt + 1
            log.warning("Market data request failed (%s); retrying in %ss (%s/%s)", exc, delay, attempt + 1, retries)
        time.sleep(delay)
    raise RuntimeError("HTTP retry loop ended unexpectedly")


def fetch_live_price(settings: Settings) -> dict:
    """Fetch fresh last-traded and mark prices for the dashboard display."""
    base = settings.binance_base_url.rstrip("/")
    query = urllib.parse.urlencode({"symbol": settings.symbol})
    last = _get_json(f"{base}/fapi/v1/ticker/price?{query}", timeout=5, retries=0)
    mark = _get_json(f"{base}/fapi/v1/premiumIndex?{query}", timeout=5, retries=0)
    return {
        "symbol": settings.symbol,
        "price": float(last["price"]),
        "mark_price": float(mark["markPrice"]),
        "observed_at": datetime.now(timezone.utc).isoformat(),
    }


def fetch_market(settings: Settings) -> dict:
    """Fetch USDⓈ-M BTCUSDT ticker, mark/funding data, and hourly candles."""
    base = settings.binance_base_url.rstrip("/")
    query = urllib.parse.urlencode({"symbol": settings.symbol})
    price = _get_json(f"{base}/fapi/v1/ticker/price?{query}")
    ticker = _get_json(f"{base}/fapi/v1/ticker/24hr?{query}")
    mark = _get_json(f"{base}/fapi/v1/premiumIndex?{query}")
    candle_query = urllib.parse.urlencode({
        "symbol": settings.symbol, "interval": "1h", "limit": settings.history_hours
    })
    candles = _get_json(f"{base}/fapi/v1/klines?{candle_query}")
    return {
        "symbol": settings.symbol,
        "price": float(price["price"]),
        "mark_price": float(mark["markPrice"]),
        "index_price": float(mark["indexPrice"]),
        "funding_rate": float(mark["lastFundingRate"]),
        "next_funding_time": datetime.fromtimestamp(mark["nextFundingTime"] / 1000, timezone.utc).isoformat(),
        "price_change_24h_pct": float(ticker["priceChangePercent"]),
        "high_24h": float(ticker["highPrice"]),
        "low_24h": float(ticker["lowPrice"]),
        "quote_volume_24h": float(ticker["quoteVolume"]),
        "candles_1h": [
            {
                "open_time": datetime.fromtimestamp(row[0] / 1000, timezone.utc).isoformat(),
                "open": float(row[1]), "high": float(row[2]),
                "low": float(row[3]), "close": float(row[4]),
                "volume": float(row[5]),
            }
            for row in candles
        ],
    }


def fetch_news(limit: int) -> list[dict]:
    """Fetch and normalize recent items from public RSS feeds."""
    items: list[dict] = []
    for source, url in RSS_FEEDS.items():
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "btc-market-monitor/0.1"})
            with urllib.request.urlopen(request, timeout=15) as response:
                root = ET.fromstring(response.read())
            for item in root.findall(".//item"):
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                description = (item.findtext("description") or "").strip()
                published = (item.findtext("pubDate") or "").strip()
                if title and link:
                    items.append({
                        "source": source, "title": title, "url": link,
                        "summary": description[:1200], "published": published,
                    })
        except Exception as exc:
            items.append({"source": source, "fetch_error": str(exc)[:300]})
    items.sort(key=lambda item: item.get("published", ""), reverse=True)
    return items[:limit]

