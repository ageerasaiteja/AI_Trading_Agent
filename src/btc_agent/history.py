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


def _tail_lines(path: Path, max_lines: int = 500, max_bytes: int = 8 * 1024 * 1024) -> list[str]:
    """Read at most the last max_lines without loading a growing log into memory."""
    if max_lines <= 0:
        return []
    try:
        with path.open("rb") as stream:
            stream.seek(0, 2)
            position = stream.tell()
            chunks = []
            newline_count = 0
            bytes_read = 0
            while position > 0 and newline_count <= max_lines and bytes_read < max_bytes:
                size = min(65536, position, max_bytes - bytes_read)
                position -= size
                stream.seek(position)
                chunk = stream.read(size)
                chunks.append(chunk)
                bytes_read += len(chunk)
                newline_count += chunk.count(b"\n")
            data = b"".join(reversed(chunks)).decode("utf-8", errors="replace")
            return data.splitlines()[-max_lines:]
    except OSError:
        return []


def read_recent_records(output_path: str, max_records: int = 500) -> list[dict]:
    """Read a bounded tail of the newest daily logs, newest record last."""
    directory, stem, legacy_path = _log_location(output_path)
    paths = sorted(directory.glob(f"{stem}_*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    if legacy_path is not None and legacy_path.exists() and legacy_path not in paths:
        paths.insert(0, legacy_path)
    records = []
    for path in paths:
        remaining = max_records - len(records)
        if remaining <= 0:
            break
        for line in _tail_lines(path, remaining):
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return list(reversed(records))


def load_recent_history(output_path: str, now: datetime, days: int = 3) -> dict:
    """Stream the rolling log window and retain only compact hourly/news data."""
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
                    kind = record.get("record_type")
                    if kind == "news_update":
                        items = [record.get("article", {})]
                        market = {}
                    elif kind == "market_snapshot":
                        items = []
                        market = record.get("market") or {}
                    else:  # Existing full-cycle JSONL rows remain exportable.
                        items = record.get("news", [])
                        market = record.get("market") or {}
                    if not isinstance(market, dict):
                        market = {}
                    records_read += 1
                    if market:
                        hour = observed.replace(minute=0, second=0, microsecond=0).isoformat()
                        hourly_market[hour] = {
                            "observed_at": observed.isoformat(),
                            **{key: market.get(key) for key in ("price", "mark_price", "index_price", "funding_rate", "price_change_24h_pct", "quote_volume_24h") if market.get(key) is not None},
                        }
                        for candle in market.get("candles_1h", []):
                            candle_time = _parse_datetime(candle.get("open_time"))
                            if candle_time is not None and cutoff <= candle_time <= now:
                                candles[candle_time.isoformat()] = candle
                    for item in items:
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
        "window_start": cutoff.isoformat(), "window_end": now.isoformat(),
        "source_records_read": records_read,
        "hourly_market_observations": sorted(hourly_market.values(), key=lambda row: row["observed_at"]),
        "hourly_candles": [candles[key] for key in sorted(candles)],
        "unique_news": sorted(news.values(), key=lambda item: item["last_seen"], reverse=True),
    }
