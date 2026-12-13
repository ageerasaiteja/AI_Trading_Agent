from dataclasses import dataclass
import os
from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    poll_interval_seconds: int = 2
    news_poll_interval_seconds: int = 120
    analysis_snapshot_interval_seconds: int = 300
    history_hours: int = 24
    news_limit: int = 20
    enable_openai: bool = False
    symbol: str = "BTCUSDT"
    binance_base_url: str = "https://demo-fapi.binance.com"
    openai_model: str = "gpt-5-mini"
    output_path: str = "data/agent_log.jsonl"
    database_path: str = "data/trades.sqlite3"
    dashboard_user: str = "admin"
    dashboard_password: str = ""
    jwt_secret: str = ""
    jwt_expiration_seconds: int = 86400
    dashboard_host: str = "127.0.0.1"
    dashboard_port: int = 8000
    dashboard_timezone: str = "Asia/Kolkata"
    trade_poll_seconds: int = 2
    partial_fill_grace_seconds: int = 30
    binance_demo_api_key: str = ""
    binance_demo_api_secret: str = ""
    binance_futures_demo_api_key: str = ""
    binance_futures_demo_api_secret: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        dashboard_password = os.getenv("DASHBOARD_PASSWORD", "")
        jwt_secret = os.getenv("JWT_SECRET", "").strip()
        return cls(
            poll_interval_seconds=max(1, int(os.getenv("POLL_INTERVAL_SECONDS", "2"))),
            news_poll_interval_seconds=max(1, int(os.getenv("NEWS_POLL_INTERVAL_SECONDS", "120"))),
            analysis_snapshot_interval_seconds=max(60, int(os.getenv("ANALYSIS_SNAPSHOT_INTERVAL_SECONDS", "300"))),
            history_hours=max(1, min(168, int(os.getenv("HISTORY_HOURS", "24")))),
            news_limit=max(1, min(100, int(os.getenv("NEWS_LIMIT", "20")))),
            enable_openai=os.getenv("ENABLE_OPENAI", "false").strip().lower() in {"1", "true", "yes", "on"},
            openai_model=os.getenv("OPENAI_MODEL", "gpt-5-mini"),
            output_path=os.getenv("OUTPUT_PATH", "data/agent_log.jsonl"),
            database_path=os.getenv("DATABASE_PATH", "data/trades.sqlite3"),
            dashboard_user=os.getenv("DASHBOARD_USER", "admin"),
            dashboard_password=dashboard_password,
            jwt_secret=jwt_secret,
            jwt_expiration_seconds=max(600, int(os.getenv("JWT_EXPIRATION_SECONDS", "86400"))),
            dashboard_host=os.getenv("DASHBOARD_HOST", "127.0.0.1"),
            dashboard_port=max(1, min(65535, int(os.getenv("DASHBOARD_PORT", "8000")))),
            dashboard_timezone=os.getenv("DASHBOARD_TIMEZONE", "Asia/Kolkata"),
            trade_poll_seconds=max(1, int(os.getenv("TRADE_POLL_SECONDS", "2"))),
            partial_fill_grace_seconds=max(0, min(3600, int(os.getenv("PARTIAL_FILL_GRACE_SECONDS", "30")))),
            binance_demo_api_key=os.getenv("BINANCE_DEMO_API_KEY", ""),
            binance_demo_api_secret=os.getenv("BINANCE_DEMO_API_SECRET", ""),
            binance_futures_demo_api_key=os.getenv("BINANCE_FUTURES_DEMO_API_KEY", ""),
            binance_futures_demo_api_secret=os.getenv("BINANCE_FUTURES_DEMO_API_SECRET", ""),
        )
