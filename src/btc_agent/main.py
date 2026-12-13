"""Low-write BTC market and news collectors."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import time

from .config import Settings
from .feeds import fetch_live_price, fetch_market, fetch_news
from .history import _log_location, daily_log_path, read_recent_records

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("btc_agent")
MARKET_FIELDS = ("price", "mark_price", "index_price", "funding_rate", "next_funding_time", "price_change_24h_pct", "high_24h", "low_24h", "quote_volume_24h")
NEWS_FIELDS = ("source", "title", "published", "url")


def _append_record(settings: Settings, row: dict) -> None:
    path = daily_log_path(settings.output_path, datetime.now(timezone.utc))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def _prune_old_logs(settings: Settings, now: datetime) -> int:
    """Keep four UTC date files, enough to cover a rolling 72-hour export."""
    directory, stem, _ = _log_location(settings.output_path)
    cutoff = now.astimezone(timezone.utc).date() - timedelta(days=3)
    removed = 0
    for path in directory.glob(f"{stem}_*.jsonl"):
        suffix = path.stem.removeprefix(f"{stem}_")
        try:
            file_date = datetime.strptime(suffix, "%Y-%m-%d").date()
        except ValueError:
            continue
        if file_date < cutoff:
            try:
                path.unlink()
                removed += 1
            except OSError:
                log.warning("Could not remove expired collector log %s", path.name)
    return removed


def _seed_state(settings: Settings) -> tuple[set[str], set[str], set[str]]:
    news_keys, candles, market_hours = set(), set(), set()
    for row in read_recent_records(settings.output_path, 500):
        kind = row.get("record_type")
        if kind == "news_update":
            item = row.get("article", {})
            if item.get("url"):
                news_keys.add(item["url"])
        elif kind == "market_snapshot":
            market = row.get("market", {})
            if row.get("observed_at"):
                market_hours.add(row["observed_at"][:13])
            candles.update(c.get("open_time") for c in market.get("candles_1h", []) if c.get("open_time"))
        else:
            for item in row.get("news", []):
                if item.get("url"):
                    news_keys.add(item["url"])
            market = row.get("market", {})
            candles.update(c.get("open_time") for c in market.get("candles_1h", []) if c.get("open_time"))
    return news_keys, candles, market_hours


def run_once(settings: Settings, news_snapshot: list[dict] | None = None) -> dict:
    """One explicit collection cycle; writes only compact analysis context."""
    observed = datetime.now(timezone.utc)
    market = fetch_market(settings)
    row = {"record_type": "market_snapshot", "observed_at": observed.isoformat(), "symbol": settings.symbol,
           "market": {**{key: market[key] for key in MARKET_FIELDS if key in market}, "candles_1h": market.get("candles_1h", [])}}
    _append_record(settings, row)
    if news_snapshot is not None:
        for item in news_snapshot:
            if item.get("url") and not item.get("fetch_error"):
                _append_record(settings, {"record_type": "news_update", "observed_at": observed.isoformat(), "article": {key: item[key] for key in NEWS_FIELDS if item.get(key)}})
    log.info("Analysis snapshot saved: price=%s, candles=%d", market.get("price"), len(market.get("candles_1h", [])))
    return {"observed_at": observed.isoformat(), "symbol": settings.symbol, "market": market, "news": news_snapshot or [], "execution": {"enabled": False, "status": "not_submitted"}}


async def collector_loop(settings: Settings, on_event=None) -> None:
    """Poll the live price quickly; persist compact analysis context infrequently."""
    log.info("Starting BTC monitor; price interval=%ss, analysis interval=%ss, news interval=%ss",
             settings.poll_interval_seconds, settings.analysis_snapshot_interval_seconds, settings.news_poll_interval_seconds)
    removed = _prune_old_logs(settings, datetime.now(timezone.utc))
    if removed:
        log.info("Pruned %d expired daily data file(s) older than the 72-hour export window", removed)
    known_news, known_candles, saved_hours = _seed_state(settings)
    last_full_market = 0.0

    async def emit(kind: str, data: dict) -> None:
        if on_event:
            await on_event(kind, data)

    async def live_price_loop() -> None:
        while True:
            started = time.monotonic()
            try:
                price = await asyncio.to_thread(fetch_live_price, settings)
                await emit("market_price", price)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Live price collection failed (%s)", type(exc).__name__)
                await emit("collector_error", {"message": f"Live price unavailable ({type(exc).__name__})"})
            await asyncio.sleep(max(0.1, settings.poll_interval_seconds - (time.monotonic() - started)))

    async def analysis_loop() -> None:
        nonlocal last_full_market, known_candles
        while True:
            started = time.monotonic()
            try:
                market = await asyncio.to_thread(fetch_market, settings)
                observed = datetime.now(timezone.utc)
                # Candles are sent by Binance with the newest candle still forming; export only closed candles.
                closed_candles = [c for c in market.get("candles_1h", []) if c.get("open_time") and c["open_time"] not in known_candles]
                if closed_candles:
                    # Keep the current hour out of the export until it is closed.
                    current_hour = observed.replace(minute=0, second=0, microsecond=0).isoformat()
                    closed_candles = [c for c in closed_candles if c["open_time"] != current_hour]
                snapshot = {key: market[key] for key in MARKET_FIELDS if key in market}
                snapshot["candles_1h"] = closed_candles
                await emit("analysis_market", {"observed_at": observed.isoformat(), "market": {**snapshot, "candles_1h": market.get("candles_1h", [])}})
                hour_key = observed.strftime("%Y-%m-%dT%H")
                if time.monotonic() - last_full_market >= settings.analysis_snapshot_interval_seconds and hour_key not in saved_hours:
                    _append_record(settings, {"record_type": "market_snapshot", "observed_at": observed.isoformat(), "symbol": settings.symbol, "market": snapshot})
                    await emit("analysis_saved", {"observed_at": observed.isoformat()})
                    known_candles.update(c["open_time"] for c in closed_candles)
                    saved_hours.add(hour_key)
                    if len(saved_hours) > 96:
                        saved_hours.remove(min(saved_hours))
                    if len(known_candles) > 500:
                        known_candles = set(sorted(known_candles)[-300:])
                    last_full_market = time.monotonic()
                    log.info("Compact analysis snapshot saved: price=%s, new closed candles=%d", market.get("price"), len(closed_candles))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("Analysis market collection failed")
                await emit("collector_error", {"message": f"Market snapshot unavailable ({type(exc).__name__})"})
            await asyncio.sleep(max(1, settings.analysis_snapshot_interval_seconds - (time.monotonic() - started)))

    async def news_loop() -> None:
        while True:
            started = time.monotonic()
            try:
                items = await asyncio.to_thread(fetch_news, settings.news_limit)
                fresh = []
                for item in items:
                    key = item.get("url")
                    if not key or item.get("fetch_error") or key in known_news:
                        continue
                    known_news.add(key)
                    if len(known_news) > 5000:
                        known_news.pop()
                    compact = {field: item[field] for field in NEWS_FIELDS if item.get(field)}
                    fresh.append(compact)
                    _append_record(settings, {"record_type": "news_update", "observed_at": datetime.now(timezone.utc).isoformat(), "article": compact})
                await emit("news", {"items": items})
                log.info("News collection finished: %d headlines, %d new saved", sum(not x.get("fetch_error") for x in items), len(fresh))
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("News collection failed; keeping previous headlines")
            await asyncio.sleep(max(1, settings.news_poll_interval_seconds - (time.monotonic() - started)))

    tasks = [asyncio.create_task(coro()) for coro in (live_price_loop, analysis_loop, news_loop)]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
