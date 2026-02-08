import os
from dataclasses import dataclass


@dataclass
class Settings:
    broker_mode: str = "sample"
    symbol: str = "AAPL"
    exchange: str = "NASD"
    initial_cash_usd: float = 10_000
    max_position_usd: float = 3_000
    daily_loss_limit_pct: float = 0.05
    daily_profit_target_pct: float = 0.01
    max_entries_per_day: int = 3
    order_cooldown_seconds: float = 3.0
    buy_confirm_timeout_seconds: float = 20.0
    fast_ema_period: int = 5
    slow_ema_period: int = 13
    rsi_period: int = 10
    rsi_buy_threshold: float = 55.0
    rsi_sell_threshold: float = 45.0
    rsi_overbought: float = 70.0
    loop_seconds: float = 1.0
    max_ticks: int = 0
    dashboard_history: int = 400
    dashboard_port: int = 8000
    min_profit_to_sell_pct: float = 0.01
    take_profit_pct: float = 0.02
    trailing_stop_pct: float = 0.01
    stop_loss_pct: float = 0.03
    enable_trading: bool = False
    show_full_account_no: bool = False
    target_symbols: str = ""

    kis_app_key: str = ""
    kis_app_secret: str = ""
    kis_account_no: str = ""
    kis_product_code: str = ""
    kis_env: str = "real"


def _load_env_file(path: str = ".env") -> None:
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def _normalize_broker_mode(value: str) -> str:
    v = (value or "").strip().lower()
    if v in ("sample", "sim", "샘플", "샘플모드", "sample-mode"):
        return "sample"
    if v in ("connected", "kis-paper", "연결", "연결모드", "account-linked"):
        return "connected"
    return "sample"


def load_settings() -> Settings:
    _load_env_file()
    enable_trading = os.getenv("ENABLE_TRADING", "false").lower() in ("1", "true", "yes", "y", "on")
    show_full_account_no = os.getenv("SHOW_FULL_ACCOUNT_NO", "false").lower() in ("1", "true", "yes", "y", "on")
    return Settings(
        broker_mode=_normalize_broker_mode(os.getenv("BROKER_MODE", "sample")),
        symbol=os.getenv("SYMBOL", "AAPL"),
        exchange=os.getenv("EXCHANGE", "NASD"),
        initial_cash_usd=float(os.getenv("INITIAL_CASH_USD", "10000")),
        max_position_usd=float(os.getenv("MAX_POSITION_USD", "3000")),
        daily_loss_limit_pct=float(
            os.getenv("DAILY_LOSS_LIMIT_PCT", os.getenv("DAILY_LOSS_LIMIT_USD_PCT", "0.05"))
        ),
        daily_profit_target_pct=float(os.getenv("DAILY_PROFIT_TARGET_PCT", "0.01")),
        max_entries_per_day=int(os.getenv("MAX_ENTRIES_PER_DAY", "3")),
        order_cooldown_seconds=float(os.getenv("ORDER_COOLDOWN_SECONDS", "3")),
        buy_confirm_timeout_seconds=float(os.getenv("BUY_CONFIRM_TIMEOUT_SECONDS", "20")),
        fast_ema_period=int(os.getenv("FAST_EMA_PERIOD", "5")),
        slow_ema_period=int(os.getenv("SLOW_EMA_PERIOD", "13")),
        rsi_period=int(os.getenv("RSI_PERIOD", "10")),
        rsi_buy_threshold=float(os.getenv("RSI_BUY_THRESHOLD", "55")),
        rsi_sell_threshold=float(os.getenv("RSI_SELL_THRESHOLD", "45")),
        rsi_overbought=float(os.getenv("RSI_OVERBOUGHT", "70")),
        loop_seconds=float(os.getenv("LOOP_SECONDS", "1")),
        max_ticks=int(os.getenv("MAX_TICKS", "0")),
        dashboard_history=int(os.getenv("DASHBOARD_HISTORY", "400")),
        dashboard_port=int(os.getenv("DASHBOARD_PORT", "8000")),
        min_profit_to_sell_pct=float(os.getenv("MIN_PROFIT_TO_SELL_PCT", "0.01")),
        take_profit_pct=float(os.getenv("TAKE_PROFIT_PCT", "0.02")),
        trailing_stop_pct=float(os.getenv("TRAILING_STOP_PCT", "0.01")),
        stop_loss_pct=float(os.getenv("STOP_LOSS_PCT", "0.03")),
        enable_trading=enable_trading,
        show_full_account_no=show_full_account_no,
        target_symbols=os.getenv("TARGET_SYMBOLS", ""),
        kis_app_key=os.getenv("KIS_APP_KEY", ""),
        kis_app_secret=os.getenv("KIS_APP_SECRET", ""),
        kis_account_no=os.getenv("KIS_ACCOUNT_NO", ""),
        kis_product_code=os.getenv("KIS_PRODUCT_CODE", ""),
        kis_env=os.getenv("KIS_ENV", "real"),
    )
