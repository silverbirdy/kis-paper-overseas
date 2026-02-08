from dataclasses import dataclass
from datetime import date
import time

from .kis_paper import Broker
from .strategy import Signal, TrendFollowStrategy


@dataclass
class RiskConfig:
    max_position_usd: float
    daily_loss_limit_pct: float
    daily_profit_target_pct: float
    max_entries_per_day: int
    order_cooldown_seconds: float
    buy_confirm_timeout_seconds: float
    min_profit_to_sell_pct: float
    take_profit_pct: float
    trailing_stop_pct: float
    stop_loss_pct: float


def build_strategy(params: dict) -> TrendFollowStrategy:
    """전략 파라미터로 TrendFollowStrategy 인스턴스를 생성한다."""
    return TrendFollowStrategy(
        fast_ema_period=params.get("fast_ema_period", 5),
        slow_ema_period=params.get("slow_ema_period", 13),
        rsi_period=params.get("rsi_period", 10),
        rsi_buy_threshold=params.get("rsi_buy_threshold", 55.0),
        rsi_sell_threshold=params.get("rsi_sell_threshold", 45.0),
        rsi_overbought=params.get("rsi_overbought", 70.0),
    )


class MultiSymbolTradingEngine:
    def __init__(
        self,
        broker: Broker,
        symbols: list[str],
        strategy_params: dict,
        initial_equity: float,
        risk: RiskConfig,
        enable_trading: bool,
    ) -> None:
        self.broker = broker
        self.symbols = symbols
        self.primary_symbol = symbols[0]
        self.strategy_params = strategy_params
        self.strategies = {s: build_strategy(strategy_params) for s in symbols}
        self.initial_equity = initial_equity
        self.risk = risk
        self.enable_trading = enable_trading
        self.halt = False
        self.halt_reason = ""
        self.entries_today = 0
        self.market_bear_mode = False
        self.market_down_ratio = 0.0
        self.last_order_at = 0.0
        self.pending_buy: dict | None = None

        # 엔진이 직접 매매한 포지션만 추적 (계좌 전체 수익이 아닌 프로그램 수익만 계산)
        self._engine_buy_cost: dict[str, float] = {}  # symbol -> 총 매수 금액
        self._engine_buy_qty: dict[str, int] = {}  # symbol -> 매수 수량
        self._engine_realized_pnl: float = 0.0  # 실현 손익 누적
        self._highest_since_entry: dict[str, float] = {}  # symbol -> 진입 후 최고가 (트레일링스탑용)
        self._trading_date = date.today()  # 일자 변경 감지용
        self._needs_cost_rebase = False  # 일자 변경 시 보유 포지션 원가 리베이스 플래그

    def set_trading_enabled(self, enabled: bool) -> None:
        self.enable_trading = bool(enabled)

    def _ensure_initial_equity(self, equity: float) -> None:
        if self.initial_equity <= 0 and equity > 0:
            self.initial_equity = equity

    def _engine_pnl(self, symbol_prices: dict[str, float]) -> float:
        """엔진이 직접 매매한 포지션의 손익만 계산."""
        unrealized = 0.0
        for sym, qty in self._engine_buy_qty.items():
            if qty <= 0:
                continue
            cost = self._engine_buy_cost.get(sym, 0.0)
            price = symbol_prices.get(sym, 0.0)
            unrealized += price * qty - cost
        return self._engine_realized_pnl + unrealized

    def _record_engine_buy(self, symbol: str, qty: int, price: float) -> None:
        prev_qty = self._engine_buy_qty.get(symbol, 0)
        prev_cost = self._engine_buy_cost.get(symbol, 0.0)
        self._engine_buy_qty[symbol] = prev_qty + qty
        self._engine_buy_cost[symbol] = prev_cost + qty * price

    def _record_engine_sell(self, symbol: str, qty: int, price: float) -> None:
        held_qty = self._engine_buy_qty.get(symbol, 0)
        held_cost = self._engine_buy_cost.get(symbol, 0.0)
        if held_qty <= 0:
            return
        sell_qty = min(qty, held_qty)
        avg_cost = held_cost / held_qty
        self._engine_realized_pnl += (price - avg_cost) * sell_qty
        remain = held_qty - sell_qty
        if remain > 0:
            self._engine_buy_qty[symbol] = remain
            self._engine_buy_cost[symbol] = avg_cost * remain
        else:
            self._engine_buy_qty.pop(symbol, None)
            self._engine_buy_cost.pop(symbol, None)

    def _check_limits(self, engine_pnl: float) -> bool:
        if self.initial_equity <= 0:
            return False

        pnl_pct = engine_pnl / self.initial_equity

        if pnl_pct <= -self.risk.daily_loss_limit_pct:
            self.halt = True
            self.halt_reason = f"일일 손실 제한 도달({pnl_pct * 100:+.2f}%)"
            return True

        if pnl_pct >= self.risk.daily_profit_target_pct:
            self.halt = True
            self.halt_reason = f"일일 수익 목표 도달({pnl_pct * 100:+.2f}%)"
            return True

        return False

    def _liquidate_all(self) -> list[dict]:
        liquidated: list[dict] = []
        self._highest_since_entry.clear()
        for symbol in self.symbols:
            pos = self.broker.get_position(symbol)
            if pos.quantity > 0:
                try:
                    fill_price = self.broker.sell_market(symbol, pos.quantity)
                    if fill_price and fill_price > 0:
                        self._record_engine_sell(symbol, pos.quantity, fill_price)
                    liquidated.append(
                        {
                            "symbol": symbol,
                            "type": "SELL",
                            "price": round(fill_price, 2) if fill_price else None,
                            "qty": pos.quantity,
                            "reason": "강제청산",
                        }
                    )
                except RuntimeError:
                    # 강제 청산 중 실패해도 엔진이 죽지 않도록 방어
                    continue
        return liquidated

    def step(self) -> dict:
        # 일자 변경 시 일일 카운터/손익 리셋
        today = date.today()
        if today != self._trading_date:
            self._trading_date = today
            self.entries_today = 0
            self._engine_realized_pnl = 0.0
            self._needs_cost_rebase = True
            if self.halt:
                self.halt = False
                self.halt_reason = ""

        events: list[dict] = []
        target_stats = self.broker.get_target_stats(self.symbols)
        valid = [v for v in target_stats.values() if v.get("updown") in ("UP", "DOWN", "FLAT")]
        downs = [v for v in valid if v.get("updown") == "DOWN"]
        self.market_down_ratio = (len(downs) / len(valid)) if valid else 0.0
        # 타겟 종목의 60% 이상이 하락이면 약세장으로 간주
        self.market_bear_mode = self.market_down_ratio >= 0.6

        symbol_data: dict[str, dict] = {}

        for symbol in self.symbols:
            tick = self.broker.get_tick(symbol)
            signal: Signal = self.strategies[symbol].on_tick(tick)
            pos = self.broker.get_position(symbol)
            symbol_data[symbol] = {
                "tick": tick,
                "signal": signal,
                "pos": pos,
            }

        target_signals: dict[str, str] = {}
        for symbol in self.symbols:
            target_signals[symbol] = str(symbol_data[symbol]["signal"])

        pending_buy_active = False
        pending_buy_symbol = ""
        if self.pending_buy:
            pending_buy_symbol = str(self.pending_buy.get("symbol", ""))
            base_qty = int(self.pending_buy.get("base_qty", 0))
            now_qty = self.broker.get_position(pending_buy_symbol).quantity if pending_buy_symbol else 0
            if now_qty > base_qty:
                events.append(
                    {
                        "symbol": pending_buy_symbol,
                        "type": "BUY_CONFIRMED",
                        "price": round(symbol_data[pending_buy_symbol]["tick"].price, 2) if pending_buy_symbol in symbol_data else None,
                        "qty": now_qty - base_qty,
                        "reason": "체결 확인 완료",
                    }
                )
                self.pending_buy = None
            else:
                elapsed = time.monotonic() - float(self.pending_buy.get("placed_at", 0.0))
                if elapsed >= self.risk.buy_confirm_timeout_seconds:
                    events.append(
                        {
                            "symbol": pending_buy_symbol,
                            "type": "BUY_CONFIRM_TIMEOUT",
                            "price": round(symbol_data[pending_buy_symbol]["tick"].price, 2) if pending_buy_symbol in symbol_data else None,
                            "qty": int(self.pending_buy.get("expected_qty", 0)),
                            "reason": "체결 확인 대기시간 초과",
                        }
                    )
                    self.pending_buy = None
                else:
                    pending_buy_active = True

        primary_tick = symbol_data[self.primary_symbol]["tick"]
        equity_before = self.broker.account_value(self.primary_symbol, primary_tick.price)
        self._ensure_initial_equity(equity_before)

        # 현재 종목별 시세로 엔진 P&L 계산
        symbol_prices = {s: symbol_data[s]["tick"].price for s in self.symbols}

        # 일자 변경 시 보유 포지션 원가를 현재 시가로 리베이스
        # → 전일 미실현 손익이 당일 일일 손익에 포함되지 않도록 방어
        if self._needs_cost_rebase:
            self._needs_cost_rebase = False
            for sym in list(self._engine_buy_qty.keys()):
                qty = self._engine_buy_qty.get(sym, 0)
                if qty > 0 and sym in symbol_prices:
                    self._engine_buy_cost[sym] = symbol_prices[sym] * qty

        engine_pnl = self._engine_pnl(symbol_prices)

        # halt 이전 상태 기록 (이번 스텝에서 새로 halt가 발생했는지 판별용)
        was_halted = self.halt

        if self.enable_trading and not self.halt:
            self._check_limits(engine_pnl)

        if self.enable_trading and not self.halt:
            cooldown_active = (
                self.risk.order_cooldown_seconds > 0
                and (time.monotonic() - self.last_order_at) < self.risk.order_cooldown_seconds
            )

            if not cooldown_active:
                # === 매도 우선: 전 종목 손절/익절/트레일링스탑 평가 (누락 방지) ===
                for symbol in self.symbols:
                    info = symbol_data[symbol]
                    tick = info["tick"]
                    signal: Signal = info["signal"]
                    pos = self.broker.get_position(symbol)

                    if pos.quantity <= 0:
                        continue

                    # 최고가 추적 (트레일링스탑용)
                    prev_high = self._highest_since_entry.get(symbol, pos.avg_price)
                    self._highest_since_entry[symbol] = max(prev_high, tick.price)
                    high = self._highest_since_entry[symbol]

                    profit_pct = (tick.price - pos.avg_price) / pos.avg_price if pos.avg_price > 0 else 0.0

                    # 1) 손절: 평균가 대비 N% 하락 → 즉시 매도 (최소수익 무시)
                    stop_loss_hit = self.risk.stop_loss_pct > 0 and profit_pct <= -self.risk.stop_loss_pct

                    # 2) 익절: 평균가 대비 N% 상승 → 목표 수익 확보
                    take_profit_hit = self.risk.take_profit_pct > 0 and profit_pct >= self.risk.take_profit_pct

                    # 3) 트레일링스탑: 고점 대비 N% 하락 → 수익 보호
                    #    최소 수익(min_profit_to_sell_pct) 이상일 때만 작동
                    #    → 익절 도달 전 조기 청산 방지
                    trailing_drop = (high - tick.price) / high if high > 0 else 0.0
                    trailing_stop_hit = (
                        self.risk.trailing_stop_pct > 0
                        and profit_pct >= self.risk.min_profit_to_sell_pct
                        and trailing_drop >= self.risk.trailing_stop_pct
                    )

                    # 4) 추세이탈: 전략 시그널 SELL + 최소 수익 확보
                    min_profit_met = profit_pct >= self.risk.min_profit_to_sell_pct
                    trend_exit = signal == "SELL" and min_profit_met

                    sell_reason = ""
                    if stop_loss_hit:
                        sell_reason = f"손절({profit_pct * 100:+.1f}%)"
                    elif take_profit_hit:
                        sell_reason = f"익절({profit_pct * 100:+.1f}%)"
                    elif trailing_stop_hit:
                        sell_reason = f"트레일링스탑(고점대비-{trailing_drop * 100:.1f}%)"
                    elif trend_exit:
                        sell_reason = f"추세이탈({profit_pct * 100:+.1f}%)"

                    if sell_reason:
                        try:
                            fill_price = self.broker.sell_market(symbol, pos.quantity)
                            self._record_engine_sell(symbol, pos.quantity, fill_price or tick.price)
                            self._highest_since_entry.pop(symbol, None)
                            self.last_order_at = time.monotonic()
                            events.append(
                                {
                                    "symbol": symbol,
                                    "type": "SELL",
                                    "price": round(tick.price, 2),
                                    "qty": pos.quantity,
                                    "reason": sell_reason,
                                }
                            )
                        except RuntimeError as e:
                            events.append(
                                {
                                    "symbol": symbol,
                                    "type": "ERROR",
                                    "price": round(tick.price, 2),
                                    "qty": pos.quantity,
                                    "reason": str(e),
                                }
                            )

                # === 매수: 매도 평가 완료 후 1회만 ===
                if not pending_buy_active:
                    for symbol in self.symbols:
                        info = symbol_data[symbol]
                        tick = info["tick"]
                        signal: Signal = info["signal"]
                        pos = self.broker.get_position(symbol)

                        current = pos.quantity * tick.price
                        cap = max(0.0, self.risk.max_position_usd - current)

                        if (
                            pos.quantity == 0
                            and signal == "BUY"
                            and not self.market_bear_mode
                            and (self.risk.max_entries_per_day <= 0 or self.entries_today < self.risk.max_entries_per_day)
                            and cap > tick.price
                        ):
                            # 실제 매수가능금액은 broker.suggest_buy_quantity가 API로 조회
                            qty = self.broker.suggest_buy_quantity(symbol, tick.price, cap)
                            if qty > 0:
                                try:
                                    fill_price = self.broker.buy_market(symbol, qty)
                                    actual_price = fill_price or tick.price
                                    self._record_engine_buy(symbol, qty, actual_price)
                                    self._highest_since_entry[symbol] = actual_price
                                    self.entries_today += 1
                                    self.last_order_at = time.monotonic()
                                    self.pending_buy = {
                                        "symbol": symbol,
                                        "base_qty": int(pos.quantity),
                                        "expected_qty": int(qty),
                                        "placed_at": self.last_order_at,
                                    }
                                    events.append(
                                        {
                                            "symbol": symbol,
                                            "type": "BUY",
                                            "price": round(tick.price, 2),
                                            "qty": qty,
                                        }
                                    )
                                    # 한 틱에서는 신규 매수 1회만 허용
                                    break
                                except RuntimeError as e:
                                    events.append(
                                        {
                                            "symbol": symbol,
                                            "type": "ERROR",
                                            "price": round(tick.price, 2),
                                            "qty": qty,
                                            "reason": str(e),
                                        }
                                    )
                                    continue

        equity = self.broker.account_value(self.primary_symbol, primary_tick.price)
        self._ensure_initial_equity(equity)

        # 매매 후 엔진 P&L 재계산
        engine_pnl = self._engine_pnl(symbol_prices)

        if self.enable_trading and not self.halt:
            self._check_limits(engine_pnl)

        # 이번 스텝에서 새로 halt가 발생했으면 강제 청산 + 이벤트 생성
        if self.halt and not was_halted:
            liquidated = self._liquidate_all()
            events.extend(liquidated)
            equity = self.broker.account_value(self.primary_symbol, primary_tick.price)
            engine_pnl = self._engine_pnl(symbol_prices)
            events.append(
                {
                    "symbol": "ALL",
                    "type": "HALT",
                    "price": None,
                    "qty": None,
                    "reason": self.halt_reason,
                }
            )

        open_positions = 0
        focus_symbol = self.primary_symbol
        active_symbols: list[str] = []
        for symbol in self.symbols:
            if self.broker.get_position(symbol).quantity > 0:
                open_positions += 1
                active_symbols.append(symbol)

        # 메인 카드 기준 종목:
        # 1) 현재 보유(거래 활성) 중 종목 우선
        # 2) 없으면 이번 스텝 이벤트가 발생한 종목
        # 3) 없으면 첫 타겟 종목
        if active_symbols:
            focus_symbol = max(
                active_symbols,
                key=lambda s: self.broker.get_position(s).quantity * symbol_data[s]["tick"].price,
            )
        else:
            trade_events = [e for e in events if e.get("symbol") and e.get("symbol") != "ALL"]
            if trade_events:
                focus_symbol = str(trade_events[-1]["symbol"])

        focus_tick = symbol_data[focus_symbol]["tick"]
        focus_signal = symbol_data[focus_symbol]["signal"]
        focus_pos = self.broker.get_position(focus_symbol)

        return {
            "time": focus_tick.timestamp.strftime("%H:%M:%S"),
            "focus_symbol": focus_symbol,
            "active_symbols": active_symbols,
            "price": round(focus_tick.price, 2),
            "signal": focus_signal,
            "qty": focus_pos.quantity,
            "avg": round(focus_pos.avg_price, 2),
            "cash": round(self.broker.get_cash(), 2),
            "equity": round(equity, 2),
            "pnl": round(engine_pnl, 2),
            "halt": self.halt,
            "halt_reason": self.halt_reason,
            "trading_enabled": self.enable_trading,
            "entries_today": self.entries_today,
            "open_positions": open_positions,
            "total_symbols": len(self.symbols),
            "market_bear_mode": self.market_bear_mode,
            "market_down_ratio": round(self.market_down_ratio * 100.0, 2),
            "target_stats": target_stats,
            "target_signals": target_signals,
            "pending_buy_active": pending_buy_active,
            "pending_buy_symbol": pending_buy_symbol,
            "events": events,
        }
