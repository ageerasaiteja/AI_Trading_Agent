from dataclasses import dataclass
import os
from pathlib import Path
from dotenv import dotenv_values, find_dotenv, load_dotenv


REQUIRED_ENV_VARS = (
    "POLL_INTERVAL_SECONDS",
    "NEWS_POLL_INTERVAL_SECONDS",
    "HISTORY_HOURS",
    "NEWS_LIMIT",
    "OUTPUT_PATH",
    "DATABASE_PATH",
    "TRADE_POLL_SECONDS",
    "PARTIAL_FILL_GRACE_SECONDS",
    "DASHBOARD_USER",
    "DASHBOARD_PASSWORD",
    "DASHBOARD_HOST",
    "DASHBOARD_PORT",
    "DASHBOARD_TIMEZONE",
    "JWT_SECRET",
    "JWT_EXPIRATION_SECONDS",
    "BINANCE_FUTURES_DEMO_API_KEY",
    "BINANCE_FUTURES_DEMO_API_SECRET",
    "ENABLE_OPENAI",
    "ANALYSIS_SNAPSHOT_INTERVAL_SECONDS",
)


def _validate_environment(environ=None, dotenv_path=None) -> None:
    """Fail early on missing required variables and blank assignments in .env."""
    environ = os.environ if environ is None else environ
    missing = {
        name for name in REQUIRED_ENV_VARS
        if not str(environ.get(name, "")).strip()
    }

    path = dotenv_path if dotenv_path is not None else find_dotenv(usecwd=True)
    if path and Path(path).is_file():
        file_values = dotenv_values(path)
        missing.update(
            name for name, value in file_values.items()
            if value is None or not str(value).strip()
        )

    if missing:
        names = ", ".join(sorted(missing))
        raise RuntimeError(
            "Application startup blocked. Set non-empty values for these environment "
            f"variables in .env (or the service environment): {names}"
        )


def _int_env(name: str, minimum: int, maximum: int | None = None) -> int:
    raw = os.environ[name].strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"Invalid {name}: expected an integer") from exc
    if value < minimum or (maximum is not None and value > maximum):
        bounds = f"{minimum} or greater" if maximum is None else f"between {minimum} and {maximum}"
        raise RuntimeError(f"Invalid {name}: expected {bounds}")
    return value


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
    binance_futures_demo_api_key: str = ""
    binance_futures_demo_api_secret: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        _validate_environment()
        dashboard_password = os.getenv("DASHBOARD_PASSWORD", "")
        jwt_secret = os.getenv("JWT_SECRET", "").strip()
        enable_openai = os.environ["ENABLE_OPENAI"].strip().lower()
        if enable_openai not in {"1", "true", "yes", "on", "0", "false", "no", "off"}:
            raise RuntimeError("Invalid ENABLE_OPENAI: use true or false")
        return cls(
            poll_interval_seconds=_int_env("POLL_INTERVAL_SECONDS", 1),
            news_poll_interval_seconds=_int_env("NEWS_POLL_INTERVAL_SECONDS", 1),
            analysis_snapshot_interval_seconds=_int_env("ANALYSIS_SNAPSHOT_INTERVAL_SECONDS", 60),
            history_hours=_int_env("HISTORY_HOURS", 1, 168),
            news_limit=_int_env("NEWS_LIMIT", 1, 100),
            enable_openai=enable_openai in {"1", "true", "yes", "on"},
            openai_model=os.getenv("OPENAI_MODEL", "gpt-5-mini"),
            output_path=os.environ["OUTPUT_PATH"].strip(),
            database_path=os.environ["DATABASE_PATH"].strip(),
            dashboard_user=os.getenv("DASHBOARD_USER", "admin"),
            dashboard_password=dashboard_password,
            jwt_secret=jwt_secret,
            jwt_expiration_seconds=_int_env("JWT_EXPIRATION_SECONDS", 600),
            dashboard_host=os.environ["DASHBOARD_HOST"].strip(),
            dashboard_port=_int_env("DASHBOARD_PORT", 1, 65535),
            dashboard_timezone=os.environ["DASHBOARD_TIMEZONE"].strip(),
            trade_poll_seconds=_int_env("TRADE_POLL_SECONDS", 1),
            partial_fill_grace_seconds=_int_env("PARTIAL_FILL_GRACE_SECONDS", 0, 3600),
            binance_futures_demo_api_key=os.environ["BINANCE_FUTURES_DEMO_API_KEY"].strip(),
            binance_futures_demo_api_secret=os.environ["BINANCE_FUTURES_DEMO_API_SECRET"].strip(),
        )
