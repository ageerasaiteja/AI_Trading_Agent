"""Continuous BTC market/news collector used by the dashboard service."""
import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import time

from .config import Settings
from .feeds import fetch_market, fetch_news
from .history import daily_log_path

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("btc_agent")


def run_once(settings: Settings, news_snapshot: list[dict] | None = None) -> dict:
    observed_at = datetime.now(timezone.utc)
    record = {
        "observed_at": observed_at.isoformat(),
        "symbol": settings.symbol,
        "execution": {"enabled": False, "status": "not_submitted"},
    }
    if news_snapshot is not None:
        record["news"] = news_snapshot
    else:
        log.info("Collecting news headlines for this standalone cycle")
        record["news"] = fetch_news(settings.news_limit)
        news_count = sum(1 for item in record["news"] if not item.get("fetch_error"))
        log.info("News collection finished: %d headlines", news_count)
    try:
        log.info("Collecting %s market data from Binance", settings.symbol)
        record["market"] = fetch_market(settings)
        log.info(
            "Futures market data collected: price=%s mark=%s funding=%+.5f%%, 24h change=%+.2f%%, candles=%d",
            record["market"]["price"],
            record["market"]["mark_price"],
            record["market"]["funding_rate"] * 100,
            record["market"]["price_change_24h_pct"],
            len(record["market"]["candles_1h"]),
        )
    except Exception as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
        log.exception("Monitoring cycle failed")

    log_path = daily_log_path(settings.output_path, observed_at)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    log.info("Cycle data saved to %s", log_path)
    return record


async def collector_loop(settings: Settings) -> None:
    log.info(
        "Starting BTC monitor; market interval=%ss, news interval=%ss; Binance orders are Demo-only",
        settings.poll_interval_seconds, settings.news_poll_interval_seconds,
    )
    news_cache: dict[str, list[dict]] = {"items": []}

    async def collect_news() -> None:
        while True:
            started = time.monotonic()
            try:
                log.info("Collecting news headlines")
                items = await asyncio.to_thread(fetch_news, settings.news_limit)
                news_cache["items"] = items
                news_count = sum(1 for item in items if not item.get("fetch_error"))
                log.info("News collection finished: %d headlines", news_count)
            except Exception:
                log.exception("News collection failed; keeping the previous headlines")
            await asyncio.sleep(max(1, settings.news_poll_interval_seconds - (time.monotonic() - started)))

    news_task = asyncio.create_task(collect_news())
    try:
        while True:
            started = time.monotonic()
            snapshot = list(news_cache["items"])
            await asyncio.to_thread(run_once, settings, snapshot)
            await asyncio.sleep(max(1, settings.poll_interval_seconds - (time.monotonic() - started)))
    finally:
        news_task.cancel()
