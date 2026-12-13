from datetime import datetime, timezone
import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from btc_agent import database
from btc_agent.config import Settings
from btc_agent import server


class FuturesOnlyTests(unittest.TestCase):
    def test_spot_order_modules_and_settings_are_removed(self):
        self.assertIsNone(importlib.util.find_spec("btc_agent.orders"))
        self.assertIsNone(importlib.util.find_spec("btc_agent.binance_demo"))
        self.assertFalse(hasattr(Settings, "binance_demo_api_key"))
        self.assertFalse(hasattr(Settings, "binance_demo_api_secret"))

    def test_legacy_trade_cannot_be_canceled_by_futures_route(self):
        legacy = {"trade_id": "legacy", "market_type": "LEGACY", "entry_status": "NEW"}
        with patch.object(server.database, "get_trade", return_value=legacy):
            with self.assertRaises(HTTPException) as raised:
                server.cancel_entry("legacy", "test-user")
        self.assertEqual(raised.exception.status_code, 409)

    def test_pnl_aggregation_ignores_legacy_rows(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = str(Path(temp_dir) / "trades.sqlite3")
            database.init_db(db_path)
            now = datetime.now(timezone.utc).isoformat()
            for trade_id, market_type, pnl in (
                ("futures", "FUTURES", -2.5),
                ("legacy", "LEGACY", 100.0),
            ):
                database.create_trade(db_path, {
                    "trade_id": trade_id, "created_at": now, "updated_at": now,
                    "market_type": market_type, "symbol": "BTCUSDT", "side": "LONG",
                    "quantity": 0.001, "investment_usdt": 50.0, "entry_price": 50000.0,
                    "stop_loss_price": 49800.0, "take_profit_price": 50400.0,
                    "stop_loss_pct": 0.4, "entry_client_id": f"entry-{trade_id}",
                    "entry_order_id": None, "entry_status": "FILLED", "executed_qty": 0.001,
                    "quote_qty": 50.0, "average_entry": 50000.0,
                    "protection_status": "COMPLETE", "protect_client_id": f"protect-{trade_id}",
                    "protect_order_list_id": None, "exit_status": "FILLED", "exit_price": 50000.0,
                    "realized_pnl": pnl, "closed_at": now, "last_error": None,
                    "manual_close_client_id": None, "partial_fill_at": None,
                })
            periods = database.realized_pnl_periods(db_path)
            self.assertEqual(periods["closed_count"], 1)
            self.assertEqual(periods["total"], -2.5)

    def test_new_database_defaults_unclassified_rows_to_legacy(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = str(Path(temp_dir) / "trades.sqlite3")
            database.init_db(db_path)
            db = sqlite3.connect(db_path)
            try:
                row = db.execute("PRAGMA table_info(demo_trades)").fetchall()
            finally:
                db.close()
            market_type = next(item for item in row if item[1] == "market_type")
            self.assertEqual(market_type[4], "'LEGACY'")


if __name__ == "__main__":
    unittest.main()
