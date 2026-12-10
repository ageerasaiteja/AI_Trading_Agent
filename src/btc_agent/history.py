"""Build compact rolling market/news context from daily JSONL logs."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json


def _log_location(output_path: str) -> tuple[Path, str, Path | None]:
    configured = Path(output_path)
    if configured.suffix.lower() == ".jsonl":
        return configured.parent, configured.stem, configured
    return configured, "agent_log", None


def daily_log_path(output_path: str, observed_at: datetime) -> Path:
    """Return a UTC-date-suffixed JSONL path, preserving OUTPUT_PATH's directory/stem."""
    directory, stem, _ = _log_location(output_path)
    return directory / f"{stem}_{observed_at.astimezone(timezone.utc):%Y-%m-%d}.jsonl"


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def load_recent_history(output_path: str, now: datetime, days: int = 3) -> dict:
    """Load logs from the rolling window and compact repeated snapshots for an LLM."""
    now = now.astimezone(timezone.utc)
    cutoff = now - timedelta(days=days)
    directory, stem, legacy_path = _log_location(output_path)
    paths = {
        directory / f"{stem}_{(now.date() - timedelta(days=offset)).isoformat()}.jsonl"
        for offset in range(days + 1)
    }
    if legacy_path is not None:
        paths.add(legacy_path)

    hourly_market: dict[str, dict] = {}
    candles: dict[str, dict] = {}
    news: dict[str, dict] = {}
    records_read = 0

    for path in sorted(paths):
        if not path.is_file():
            continue
        try:
            with path.open("r", encoding="utf-8") as stream:
                for line in stream:
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    observed = _parse_datetime(record.get("observed_at"))
                    if observed is None or observed < cutoff or observed > now:
                        continue
                    market = record.get("market") or {}
                    if not isinstance(market, dict):
                        continue
                    records_read += 1
                    hour = observed.replace(minute=0, second=0, microsecond=0).isoformat()
                    hourly_market[hour] = {
                        "observed_at": observed.isoformat(),
                        "price": market.get("price"),
                        "price_change_24h_pct": market.get("price_change_24h_pct"),
                        "quote_volume_24h": market.get("quote_volume_24h"),
                    }
                    for candle in market.get("candles_1h", []):
                        candle_time = _parse_datetime(candle.get("open_time"))
                        if candle_time is not None and cutoff <= candle_time <= now:
                            candles[candle_time.isoformat()] = candle
                    for item in record.get("news", []):
                        if not isinstance(item, dict) or item.get("fetch_error"):
                            continue
                        key = item.get("url") or f"{item.get('source', '')}:{item.get('title', '')}"
                        if not key.strip(":"):
                            continue
                        entry = news.get(key)
                        if entry is None:
                            entry = {**item, "first_seen": observed.isoformat(), "last_seen": observed.isoformat()}
                            news[key] = entry
                        else:
                            entry["last_seen"] = observed.isoformat()
        except OSError:
            continue

    return {
        "window_start": cutoff.isoformat(),
        "window_end": now.isoformat(),
        "source_records_read": records_read,
        "hourly_market_observations": sorted(hourly_market.values(), key=lambda row: row["observed_at"]),
        "hourly_candles": [candles[key] for key in sorted(candles)],
        "unique_news": sorted(news.values(), key=lambda item: item["last_seen"], reverse=True),
    }