"""SQLite persistence for demo orders."""
from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

TRADE_FIELDS = {
    "entry_order_id", "entry_status", "executed_qty", "quote_qty", "average_entry",
    "protection_status", "protect_order_list_id", "exit_status", "exit_price",
    "realized_pnl", "closed_at", "last_error",
    "market_type", "futures_stop_algo_id", "futures_target_algo_id", "futures_position_side", "entry_expires_at",
    "manual_close_client_id",
    "partial_fill_at", "exit_reason",
}


@contextmanager
def _connect(path: str):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=15)
    connection.row_factory = sqlite3.Row
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def init_db(path: str) -> None:
    with _connect(path) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS demo_trades (
            trade_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            symbol TEXT NOT NULL, side TEXT NOT NULL, quantity REAL NOT NULL,
            investment_usdt REAL NOT NULL DEFAULT 0,
            entry_price REAL NOT NULL, stop_loss_price REAL NOT NULL, take_profit_price REAL NOT NULL,
            stop_loss_pct REAL NOT NULL, entry_client_id TEXT NOT NULL,
            entry_order_id TEXT, entry_status TEXT NOT NULL,
            executed_qty REAL NOT NULL DEFAULT 0, quote_qty REAL NOT NULL DEFAULT 0,
            average_entry REAL, protection_status TEXT NOT NULL DEFAULT 'NOT_SUBMITTED',
            protect_client_id TEXT NOT NULL, protect_order_list_id TEXT,
            exit_status TEXT, exit_price REAL, realized_pnl REAL, closed_at TEXT,
            last_error TEXT, manual_close_client_id TEXT, partial_fill_at TEXT
        )""")
        columns = {row[1] for row in db.execute("PRAGMA table_info(demo_trades)")}
        if "investment_usdt" not in columns:
            db.execute("ALTER TABLE demo_trades ADD COLUMN investment_usdt REAL NOT NULL DEFAULT 0")
        for name, declaration in (("market_type", "TEXT NOT NULL DEFAULT 'LEGACY'"),
                                  ("futures_stop_algo_id", "TEXT"),
                                  ("futures_target_algo_id", "TEXT"),
                                  ("futures_position_side", "TEXT"),
                                  ("entry_expires_at", "TEXT"),
                                  ("manual_close_client_id", "TEXT"),
                                  ("partial_fill_at", "TEXT"),
                                  ("exit_reason", "TEXT")):
            if name not in columns:
                db.execute(f"ALTER TABLE demo_trades ADD COLUMN {name} {declaration}")
        db.execute("CREATE INDEX IF NOT EXISTS idx_demo_trades_updated ON demo_trades(updated_at)")


def create_trade(path: str, trade: dict) -> None:
    columns = list(trade)
    placeholders = ",".join("?" for _ in columns)
    with _connect(path) as db:
        db.execute(
            f"INSERT INTO demo_trades ({','.join(columns)}) VALUES ({placeholders})",
            [trade[column] for column in columns],
        )


def update_trade(path: str, trade_id: str, **fields) -> None:
    updates = {key: value for key, value in fields.items() if key in TRADE_FIELDS}
    if not updates:
        return
    updates["updated_at"] = datetime.now(timezone.utc).isoformat()
    assignments = ",".join(f"{key}=?" for key in updates)
    with _connect(path) as db:
        db.execute(
            f"UPDATE demo_trades SET {assignments} WHERE trade_id=?",
            [*updates.values(), trade_id],
        )


def mark_partial_fill_at(path: str, trade_id: str, timestamp: str) -> None:
    """Keep the first observed partial-fill time stable across WS and REST updates."""
    with _connect(path) as db:
        db.execute(
            "UPDATE demo_trades SET partial_fill_at=COALESCE(partial_fill_at, ?), updated_at=? WHERE trade_id=?",
            (timestamp, datetime.now(timezone.utc).isoformat(), trade_id),
        )


def get_trade(path: str, trade_id: str) -> dict | None:
    with _connect(path) as db:
        row = db.execute("SELECT * FROM demo_trades WHERE trade_id=?", (trade_id,)).fetchone()
    return dict(row) if row else None


def list_trades(path: str, limit: int = 100) -> list[dict]:
    with _connect(path) as db:
        rows = db.execute(
            "SELECT * FROM demo_trades ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(row) for row in rows]


def active_trades(path: str) -> list[dict]:
    with _connect(path) as db:
        rows = db.execute(
            "SELECT * FROM demo_trades WHERE closed_at IS NULL "
            "AND (entry_status NOT IN ('REJECTED','CANCELED','EXPIRED') OR executed_qty > 0) "
            "ORDER BY created_at"
        ).fetchall()
    return [dict(row) for row in rows]


def realized_pnl_periods(path: str, timezone_name: str = "Asia/Kolkata") -> dict:
    """Aggregate closed-trade P&L by local day, Monday-based week, month, and all time."""
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        # Windows Python may not have a system IANA database; keep the India default usable.
        zone = timezone(timedelta(hours=5, minutes=30), "Asia/Kolkata") if timezone_name in {"Asia/Kolkata", "Asia/Calcutta"} else timezone.utc
        timezone_name = "Asia/Kolkata" if zone.utcoffset(None) == timedelta(hours=5, minutes=30) else "UTC"
    now = datetime.now(zone)
    today_start = datetime(now.year, now.month, now.day, tzinfo=zone)
    tomorrow_start = today_start + timedelta(days=1)
    week_start = today_start - timedelta(days=today_start.weekday())
    next_week_start = week_start + timedelta(days=7)
    month_start = datetime(now.year, now.month, 1, tzinfo=zone)
    next_month_start = datetime(now.year + (now.month == 12), 1 if now.month == 12 else now.month + 1, 1, tzinfo=zone)
    utc_iso = lambda value: value.astimezone(timezone.utc).isoformat()
    params = (
        utc_iso(today_start), utc_iso(tomorrow_start),
        utc_iso(week_start), utc_iso(next_week_start),
        utc_iso(month_start), utc_iso(next_month_start),
    )
    with _connect(path) as db:
        row = db.execute("""SELECT
            COALESCE(SUM(CASE WHEN closed_at >= ? AND closed_at < ? THEN realized_pnl ELSE 0 END), 0) AS today,
            COALESCE(SUM(CASE WHEN closed_at >= ? AND closed_at < ? THEN realized_pnl ELSE 0 END), 0) AS week,
            COALESCE(SUM(CASE WHEN closed_at >= ? AND closed_at < ? THEN realized_pnl ELSE 0 END), 0) AS month,
            COALESCE(SUM(realized_pnl), 0) AS total,
            COUNT(*) AS closed_count,
            COALESCE(SUM(CASE WHEN realized_pnl > 0 THEN 1 ELSE 0 END), 0) AS wins
            FROM demo_trades WHERE market_type='FUTURES' AND realized_pnl IS NOT NULL""", params).fetchone()
    return {
        "today": round(float(row["today"]), 8),
        "week": round(float(row["week"]), 8),
        "month": round(float(row["month"]), 8),
        "total": round(float(row["total"]), 8),
        "closed_count": int(row["closed_count"]),
        "wins": int(row["wins"]),
        "timezone": timezone_name,
    }
