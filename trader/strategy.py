from collections import deque
from typing import Literal

from .models import Tick

Signal = Literal["BUY", "SELL", "HOLD"]


def _ema(prices: list[float], period: int) -> float:
    """지수이동평균 계산. prices 길이가 period 이상이어야 함."""
    k = 2.0 / (period + 1)
    ema = prices[0]
    for p in prices[1:]:
        ema = p * k + ema * (1 - k)
    return ema


def _rsi(prices: list[float], period: int) -> float:
    """RSI 계산. prices 길이가 period+1 이상이어야 함."""
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        diff = prices[i] - prices[i - 1]
        if diff >= 0:
            gains += diff
        else:
            losses -= diff
    avg_gain = gains / period
    avg_loss = losses / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


class TrendFollowStrategy:
    """추세 추종 전략 - 1% 일일 수익 최적화.

    월가 퀀트 방식: 강한 추세 확인 후 진입, 추세가 확실히 꺾일 때만 청산.
    수수료(왕복 ~0.5%)를 감안하여 1.5%+ 움직임을 포착하도록 설계.

    매수 조건 (모두 충족):
    1. fast_ema > slow_ema (상승 추세 확립)
    2. fast_ema 상승 중 (추세 가속)
    3. RSI > buy_threshold (모멘텀 존재)
    4. RSI 하락 아님 (모멘텀 유지/증가 — 꺾이는 구간 진입 방지)

    매도 조건 (1개 이상):
    1. fast_ema < slow_ema (확실한 추세 전환 = 데드크로스)
    2. RSI < sell_threshold AND fast_ema 하락 중 (모멘텀+추세 동시 약화 — 이중 확인)
    3. RSI 과매수 이탈 (차익실현 타이밍)
    """

    def __init__(
        self,
        fast_ema_period: int = 5,
        slow_ema_period: int = 13,
        rsi_period: int = 10,
        rsi_buy_threshold: float = 55.0,
        rsi_sell_threshold: float = 45.0,
        rsi_overbought: float = 70.0,
    ) -> None:
        if fast_ema_period >= slow_ema_period:
            raise ValueError("fast_ema_period must be smaller than slow_ema_period")
        self.fast_period = fast_ema_period
        self.slow_period = slow_ema_period
        self.rsi_period = rsi_period
        self.rsi_buy_threshold = rsi_buy_threshold
        self.rsi_sell_threshold = rsi_sell_threshold
        self.rsi_overbought = rsi_overbought

        self._min_prices = max(slow_ema_period, rsi_period + 1)
        self.prices: deque[float] = deque(maxlen=self._min_prices)
        self._prev_fast_ema: float | None = None
        self._prev_rsi: float | None = None

    def on_tick(self, tick: Tick) -> Signal:
        self.prices.append(tick.price)
        if len(self.prices) < self._min_prices:
            return "HOLD"

        price_list = list(self.prices)
        fast_ema = _ema(price_list, self.fast_period)
        slow_ema = _ema(price_list, self.slow_period)
        rsi = _rsi(price_list[-(self.rsi_period + 1) :], self.rsi_period)

        signal: Signal = "HOLD"

        if self._prev_fast_ema is not None and self._prev_rsi is not None:
            # === 매수: 추세 확인 + 모멘텀 증가 (엄격한 4조건) ===
            uptrend = fast_ema > slow_ema
            ema_rising = fast_ema > self._prev_fast_ema
            rsi_ok = rsi > self.rsi_buy_threshold
            rsi_not_falling = rsi >= self._prev_rsi

            if uptrend and ema_rising and rsi_ok and rsi_not_falling:
                signal = "BUY"

            # === 매도: 확실한 전환 신호만 (노이즈 무시) ===
            # 1) 확실한 추세 전환: EMA 데드크로스
            trend_reversed = fast_ema < slow_ema

            # 2) 모멘텀 + 추세 동시 약화 (이중 확인 — RSI만으로 매도 안 함)
            ema_declining = fast_ema < self._prev_fast_ema
            confirmed_weakness = rsi < self.rsi_sell_threshold and ema_declining

            # 3) 과매수 이탈 (차익실현)
            overbought_exit = (
                self._prev_rsi >= self.rsi_overbought and rsi < self.rsi_overbought
            )

            if trend_reversed or confirmed_weakness or overbought_exit:
                signal = "SELL"

        self._prev_fast_ema = fast_ema
        self._prev_rsi = rsi
        return signal
