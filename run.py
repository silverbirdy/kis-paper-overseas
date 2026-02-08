import threading
import time
import json
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from trader.config import load_settings
from trader.dashboard import DashboardWriter
from trader.engine import MultiSymbolTradingEngine, RiskConfig
from trader.kis_paper import KisPaperBroker, LivePriceSimBroker, format_account_no

CONTROL_PATH = Path("web/control.json")


def write_control_state(enabled: bool, broker_mode: str) -> None:
    CONTROL_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "trading_enabled": bool(enabled),
        "broker_mode": broker_mode,
    }
    CONTROL_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def read_control_state(default_enabled: bool, default_broker_mode: str) -> tuple[bool, str]:
    if not CONTROL_PATH.exists():
        return default_enabled, default_broker_mode
    try:
        data = json.loads(CONTROL_PATH.read_text(encoding="utf-8"))
        enabled = data.get("trading_enabled")
        mode = data.get("broker_mode")
        if not isinstance(enabled, bool):
            enabled = default_enabled
        if mode not in ("sample", "connected"):
            mode = default_broker_mode
        return enabled, mode
    except (json.JSONDecodeError, OSError):
        return default_enabled, default_broker_mode


class DashboardHandler(SimpleHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        if self.path not in ("/api/trading", "/api/mode"):
            self.send_response(404)
            self.end_headers()
            return

        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
            _, current_mode = read_control_state(False, "sample")
            if self.path == "/api/trading":
                enabled = bool(data.get("trading_enabled", False))
                write_control_state(enabled, current_mode)
                payload_data = {"ok": True, "trading_enabled": enabled, "broker_mode": current_mode}
            else:
                mode = str(data.get("broker_mode", "")).strip().lower()
                if mode not in ("sample", "connected"):
                    raise ValueError("invalid broker_mode")
                # 모드 전환 시 거래는 무조건 중지
                write_control_state(False, mode)
                payload_data = {"ok": True, "trading_enabled": False, "broker_mode": mode}
            payload = json.dumps(payload_data, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except (ValueError, json.JSONDecodeError, OSError):
            payload = json.dumps({"ok": False, "error": "invalid payload"}, ensure_ascii=False).encode("utf-8")
            self.send_response(400)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address) -> None:
        ex = sys.exc_info()[1]
        if isinstance(ex, (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


def start_dashboard_server(port: int) -> None:
    try:
        handler = partial(DashboardHandler, directory="web")
        server = QuietThreadingHTTPServer(("0.0.0.0", port), handler)
        print(f"[dashboard] http://localhost:{port}")
        server.serve_forever()
    except OSError as e:
        print(f"[dashboard] server start failed on port {port}: {e}")


def _build_kis_broker(settings) -> KisPaperBroker:
    """KIS API 브로커를 생성한다. 인증값 누락/연결 실패 시 예외 발생."""
    return KisPaperBroker(
        app_key=settings.kis_app_key,
        app_secret=settings.kis_app_secret,
        account_no=settings.kis_account_no,
        product_code=settings.kis_product_code,
        symbol=settings.symbol,
        exchange=settings.exchange,
        env=settings.kis_env,
        show_full_account_no=settings.show_full_account_no,
    )


def build_broker(settings, broker_mode: str):
    if broker_mode == "connected":
        broker = _build_kis_broker(settings)
        return broker, "연결 계좌(API 연결 성공)"

    # sample 모드: 가상 자금 + 실시간 시세
    price_broker = _build_kis_broker(settings)
    broker = LivePriceSimBroker(
        initial_cash=settings.initial_cash_usd,
        price_broker=price_broker,
    )
    return broker, "모의투자 + 실시간 시세(API 연결 성공)"


def parse_targets(raw: str, fallback: str) -> list[str]:
    if not raw.strip():
        return [fallback.upper()]
    items = [x.strip().upper() for x in raw.split(",")]
    items = [x for x in items if x]
    return items or [fallback.upper()]


def main() -> None:
    settings = load_settings()
    targets = parse_targets(settings.target_symbols, settings.symbol)
    settings.symbol = targets[0]
    current_mode = settings.broker_mode

    dashboard_thread = threading.Thread(
        target=start_dashboard_server,
        args=(settings.dashboard_port,),
        daemon=True,
    )
    dashboard_thread.start()

    strategy_params = {
        "fast_ema_period": settings.fast_ema_period,
        "slow_ema_period": settings.slow_ema_period,
        "rsi_period": settings.rsi_period,
        "rsi_buy_threshold": settings.rsi_buy_threshold,
        "rsi_sell_threshold": settings.rsi_sell_threshold,
        "rsi_overbought": settings.rsi_overbought,
    }

    broker, api_status = build_broker(settings, current_mode)
    engine = MultiSymbolTradingEngine(
        broker=broker,
        symbols=targets,
        strategy_params=strategy_params,
        initial_equity=(0.0 if current_mode == "connected" else settings.initial_cash_usd),
        risk=RiskConfig(
            max_position_usd=settings.max_position_usd,
            daily_loss_limit_pct=settings.daily_loss_limit_pct,
            daily_profit_target_pct=settings.daily_profit_target_pct,
            max_entries_per_day=settings.max_entries_per_day,
            order_cooldown_seconds=settings.order_cooldown_seconds,
            buy_confirm_timeout_seconds=settings.buy_confirm_timeout_seconds,
            min_profit_to_sell_pct=settings.min_profit_to_sell_pct,
            take_profit_pct=settings.take_profit_pct,
            trailing_stop_pct=settings.trailing_stop_pct,
            stop_loss_pct=settings.stop_loss_pct,
        ),
        enable_trading=settings.enable_trading,
    )
    write_control_state(settings.enable_trading, current_mode)
    writer = DashboardWriter(max_history=settings.dashboard_history)
    account = broker.account_info()

    print("time     price   signal qty   avg      cash      equity      pnl    halt trade open")
    print("-" * 90)

    step = 0
    consecutive_errors = 0
    max_consecutive_errors = 10
    while True:
        step += 1
        try:
            desired_trading, desired_mode = read_control_state(engine.enable_trading, current_mode)
            if desired_mode != current_mode:
                current_mode = desired_mode
                broker, api_status = build_broker(settings, current_mode)
                engine = MultiSymbolTradingEngine(
                    broker=broker,
                    symbols=targets,
                    strategy_params=strategy_params,
                    initial_equity=(0.0 if current_mode == "connected" else settings.initial_cash_usd),
                    risk=RiskConfig(
                        max_position_usd=settings.max_position_usd,
                        daily_loss_limit_pct=settings.daily_loss_limit_pct,
                        daily_profit_target_pct=settings.daily_profit_target_pct,
                        max_entries_per_day=settings.max_entries_per_day,
                        order_cooldown_seconds=settings.order_cooldown_seconds,
                        buy_confirm_timeout_seconds=settings.buy_confirm_timeout_seconds,
                        min_profit_to_sell_pct=settings.min_profit_to_sell_pct,
                        take_profit_pct=settings.take_profit_pct,
                        trailing_stop_pct=settings.trailing_stop_pct,
                        stop_loss_pct=settings.stop_loss_pct,
                    ),
                    enable_trading=False,
                )
                account = broker.account_info()
                write_control_state(False, current_mode)
            else:
                engine.set_trading_enabled(desired_trading)
            row = engine.step()
            consecutive_errors = 0
            target_stats = row.get("target_stats", {})
            market_status = "약세장(신규진입중지)" if row.get("market_bear_mode") else "정상장"
            writer.write(
                symbol=row.get("focus_symbol", settings.symbol),
                targets=targets,
                target_stats=target_stats,
                exchange=settings.exchange,
                broker_mode=current_mode,
                api_status=f"{api_status} | 시장상태: {market_status} ({row.get('market_down_ratio', 0)}% 하락)",
                account=account,
                step=step,
                row=row,
            )

            print(
                f"{row['time']} {row['price']:>7.2f} {row['signal']:<5} {row['qty']:>3} "
                f"{row['avg']:>7.2f} {row['cash']:>9.2f} {row['equity']:>10.2f} "
                f"{row['pnl']:>8.2f} {str(row['halt']):>5} {str(row['trading_enabled']):>5} {row['open_positions']:>4}"
            )
        except KeyboardInterrupt:
            raise
        except Exception as e:
            consecutive_errors += 1
            print(f"[error] step {step} 실패 ({consecutive_errors}/{max_consecutive_errors}): {e}")
            if consecutive_errors >= max_consecutive_errors:
                print(f"[error] 연속 {max_consecutive_errors}회 실패 — 프로그램을 종료합니다.")
                raise

        if settings.max_ticks > 0 and step >= settings.max_ticks:
            break
        time.sleep(settings.loop_seconds)


if __name__ == "__main__":
    main()
