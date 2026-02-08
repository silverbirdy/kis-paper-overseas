from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path

from .models import Position, Tick

_TOKEN_CACHE_DIR = Path(".kis_cache")


def _token_cache_path(app_key: str, env: str) -> Path:
    """앱 키+환경 조합으로 고유한 토큰 캐시 파일 경로를 생성한다."""
    key_hash = hashlib.sha256(f"{app_key}:{env}".encode()).hexdigest()[:12]
    return _TOKEN_CACHE_DIR / f"token_{key_hash}.json"


def _load_cached_token(path: Path) -> tuple[str, float]:
    """디스크에서 캐싱된 토큰을 읽어온다. 실패 시 빈 토큰 반환."""
    try:
        if not path.exists():
            return "", 0.0
        data = json.loads(path.read_text(encoding="utf-8"))
        token = str(data.get("access_token", ""))
        expire_at = float(data.get("expire_at", 0.0))
        if token and time.time() < expire_at - 60:
            return token, expire_at
    except (json.JSONDecodeError, OSError, ValueError, TypeError):
        pass
    return "", 0.0


def _save_cached_token(path: Path, token: str, expire_at: float) -> None:
    """토큰을 디스크에 저장한다. 실패해도 프로그램은 계속 동작."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"access_token": token, "expire_at": expire_at}
        path.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass


class Broker(ABC):
    @abstractmethod
    def get_tick(self, symbol: str) -> Tick:
        raise NotImplementedError

    @abstractmethod
    def get_cash(self) -> float:
        raise NotImplementedError

    @abstractmethod
    def get_position(self, symbol: str) -> Position:
        raise NotImplementedError

    @abstractmethod
    def buy_market(self, symbol: str, quantity: int) -> float:
        """매수 주문 후 체결/주문가를 반환한다."""
        raise NotImplementedError

    @abstractmethod
    def sell_market(self, symbol: str, quantity: int) -> float:
        """매도 주문 후 체결/주문가를 반환한다."""
        raise NotImplementedError

    @abstractmethod
    def suggest_buy_quantity(self, symbol: str, price: float, max_budget: float) -> int:
        raise NotImplementedError

    @abstractmethod
    def account_value(self, symbol: str, last_price: float) -> float:
        raise NotImplementedError

    @abstractmethod
    def account_info(self) -> dict:
        raise NotImplementedError

    @abstractmethod
    def get_target_stats(self, symbols: list[str]) -> dict[str, dict]:
        raise NotImplementedError


class SimBroker(Broker):
    def __init__(
        self,
        initial_cash: float,
        account_name: str = "모의투자 계좌",
        account_no_masked: str = "SIM-0000",
        account_type: str = "모의",
        currency: str = "USD",
    ) -> None:
        self._cash = initial_cash
        self._positions: dict[str, Position] = {}
        self._last_prices: dict[str, float] = {}
        self._account_name = account_name
        self._account_no_masked = account_no_masked
        self._account_type = account_type
        self._currency = currency
        self._prev_closes: dict[str, float] = {}

    def get_tick(self, symbol: str) -> Tick:
        last = self._last_prices.get(symbol)
        if last is None:
            raise RuntimeError(f"시세 데이터 없음: {symbol} (API 연결 필요)")
        return Tick(symbol=symbol, price=round(last, 2), timestamp=datetime.now())

    def get_cash(self) -> float:
        return self._cash

    def get_position(self, symbol: str) -> Position:
        p = self._positions.get(symbol)
        if p is None:
            return Position(symbol=symbol)
        return p

    def buy_market(self, symbol: str, quantity: int) -> float:
        if quantity <= 0:
            return 0.0
        price = self._last_prices.get(symbol)
        if price is None:
            return 0.0
        cost = price * quantity
        if cost > self._cash:
            return 0.0

        p = self.get_position(symbol)
        new_qty = p.quantity + quantity
        new_avg = ((p.avg_price * p.quantity) + cost) / new_qty
        self._positions[symbol] = Position(symbol=symbol, quantity=new_qty, avg_price=new_avg)
        self._cash -= cost
        return price

    def sell_market(self, symbol: str, quantity: int) -> float:
        if quantity <= 0:
            return 0.0
        p = self.get_position(symbol)
        sell_qty = min(quantity, p.quantity)
        if sell_qty <= 0:
            return 0.0

        price = self._last_prices.get(symbol)
        if price is None:
            return 0.0
        self._cash += price * sell_qty
        remain = p.quantity - sell_qty
        if remain > 0:
            self._positions[symbol] = Position(symbol=symbol, quantity=remain, avg_price=p.avg_price)
        else:
            self._positions.pop(symbol, None)
        return price

    def suggest_buy_quantity(self, symbol: str, price: float, max_budget: float) -> int:
        if price <= 0:
            return 0
        budget = min(max_budget, self._cash)
        return int(max(0.0, budget) // price)

    def account_value(self, symbol: str, last_price: float) -> float:
        total = self._cash
        for sym, p in self._positions.items():
            price = self._last_prices.get(sym)
            if price is not None:
                total += p.quantity * price
        return total

    def account_info(self) -> dict:
        return {
            "account_name": self._account_name,
            "account_no_masked": self._account_no_masked,
            "account_type": self._account_type,
            "currency": self._currency,
        }

    def get_target_stats(self, symbols: list[str]) -> dict[str, dict]:
        stats: dict[str, dict] = {}
        for symbol in symbols:
            price = self._last_prices.get(symbol, 0.0)
            if symbol not in self._prev_closes:
                self._prev_closes[symbol] = price
            prev_close = self._prev_closes[symbol]
            change_pct = ((price - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
            if change_pct > 0.02:
                updown = "UP"
            elif change_pct < -0.02:
                updown = "DOWN"
            else:
                updown = "FLAT"
            stats[symbol] = {
                "price": round(price, 2),
                "change_pct": round(change_pct, 2),
                "updown": updown,
            }
        return stats


class LivePriceSimBroker(SimBroker):
    """가상머니/가상체결 + 실시간 시세(API) 브로커."""

    def __init__(
        self,
        initial_cash: float,
        price_broker: "KisPaperBroker",
    ) -> None:
        super().__init__(
            initial_cash=initial_cash,
            account_name="모의투자 계좌(실시간 시세)",
            account_no_masked="SIM-API",
            account_type="모의(실시간 시세)",
            currency="USD",
        )
        self._price_broker = price_broker

    def get_tick(self, symbol: str) -> Tick:
        sym = symbol.upper()
        stats = self._price_broker.get_target_stats([sym]).get(sym, {})
        price = stats.get("price")
        if price is None:
            raise RuntimeError(f"실시간 시세 조회 실패: {sym}")
        self._last_prices[sym] = float(price)
        return Tick(symbol=sym, price=round(float(price), 2), timestamp=datetime.now())

    def get_target_stats(self, symbols: list[str]) -> dict[str, dict]:
        stats = self._price_broker.get_target_stats(symbols)
        for symbol, item in stats.items():
            p = item.get("price")
            if p is not None:
                self._last_prices[symbol.upper()] = float(p)
        return stats


class KisPaperBroker(Broker):
    """KIS 해외주식 연결 브로커.

    - 시세: 해외주식 현재체결가(v1_해외주식-009)
    - 계좌: 해외주식 체결기준현재잔고(v1_해외주식-008)
    - 주문: 해외주식 주문(v1_해외주식-001, 지정가)
    """

    def __init__(
        self,
        app_key: str,
        app_secret: str,
        account_no: str,
        product_code: str,
        symbol: str,
        exchange: str,
        env: str = "real",
        show_full_account_no: bool = False,
    ) -> None:
        missing = []
        if not app_key:
            missing.append("KIS_APP_KEY")
        if not app_secret:
            missing.append("KIS_APP_SECRET")
        if not account_no:
            missing.append("KIS_ACCOUNT_NO")
        if not product_code:
            missing.append("KIS_PRODUCT_CODE")
        if missing:
            raise ValueError(f"KIS 인증값 누락: {', '.join(missing)}")

        if env not in ("real", "demo"):
            raise ValueError("KIS_ENV must be 'real' or 'demo'")

        self.app_key = app_key
        self.app_secret = app_secret
        self.account_no = account_no
        self.product_code = product_code
        self.symbol = symbol
        self.exchange = exchange
        self.env = env
        self.show_full_account_no = show_full_account_no

        self.base_url = (
            "https://openapi.koreainvestment.com:9443"
            if env == "real"
            else "https://openapivts.koreainvestment.com:29443"
        )

        self._access_token = ""
        self._token_expire_at = 0.0
        self._token_cache_file = _token_cache_path(app_key, env)
        self._last_api_call_at = 0.0  # API 호출 간격 제어
        self._min_api_interval = 0.05  # 최소 50ms 간격 (초당 최대 20회)
        self._cash_usd = 0.0
        self._equity_usd = 0.0
        self._positions: dict[str, Position] = {}
        self._last_balance_at = 0.0
        self._target_price_cache: dict[str, float] = {}
        self._target_change_cache: dict[str, float] = {}
        self._target_price_cached_at_by_symbol: dict[str, float] = {}
        self._target_price_cached_at = 0.0

        # 연결 시점에 토큰 발급 검증
        self._ensure_token()

    def _http(self, method: str, path: str, headers: dict, params: dict | None = None, body: dict | None = None) -> dict:
        # API 호출 간격 제한 (Rate Limit 방어)
        now = time.monotonic()
        elapsed = now - self._last_api_call_at
        if elapsed < self._min_api_interval:
            time.sleep(self._min_api_interval - elapsed)
        self._last_api_call_at = time.monotonic()

        url = f"{self.base_url}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"

        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")

        req = urllib.request.Request(url=url, data=data, method=method)
        for k, v in headers.items():
            req.add_header(k, v)

        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw)
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", errors="ignore")
            raise RuntimeError(f"KIS HTTPError {e.code}: {msg}")
        except urllib.error.URLError as e:
            raise RuntimeError(f"KIS URLError: {e}")

    def _ensure_token(self) -> None:
        now = time.time()
        if self._access_token and now < self._token_expire_at - 60:
            return

        # 메모리에 없으면 디스크 캐시에서 복원 시도 (재시작 시 불필요한 재발급 방지)
        if not self._access_token:
            cached_token, cached_expire = _load_cached_token(self._token_cache_file)
            if cached_token:
                self._access_token = cached_token
                self._token_expire_at = cached_expire
                return

        # 캐시에도 없거나 만료 임박 → API로 신규 발급 (최대 3회 재시도)
        payload = {
            "grant_type": "client_credentials",
            "appkey": self.app_key,
            "appsecret": self.app_secret,
        }
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/plain",
            "charset": "UTF-8",
            "User-Agent": "kis-paper-overseas/1.0",
        }
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                data = self._http("POST", "/oauth2/tokenP", headers=headers, body=payload)
                token = data.get("access_token")
                expires_in = int(data.get("expires_in", 3600))
                if not token:
                    raise RuntimeError(f"토큰 발급 실패: {data}")

                self._access_token = token
                self._token_expire_at = time.time() + expires_in
                _save_cached_token(self._token_cache_file, token, self._token_expire_at)
                return
            except RuntimeError as e:
                last_err = e
                if attempt < 2:
                    time.sleep(1.0 * (attempt + 1))
        raise RuntimeError(f"토큰 발급 3회 실패: {last_err}")

    def _api_headers(self, tr_id: str, tr_cont: str = "") -> dict:
        self._ensure_token()
        return {
            "Content-Type": "application/json",
            "Accept": "text/plain",
            "charset": "UTF-8",
            "authorization": f"Bearer {self._access_token}",
            "appkey": self.app_key,
            "appsecret": self.app_secret,
            "tr_id": tr_id,
            "tr_cont": tr_cont,
            "custtype": "P",
            "User-Agent": "kis-paper-overseas/1.0",
        }

    def _map_exchange_for_price(self, exchange: str) -> str:
        mapping = {
            "NAS": "NAS",
            "NASD": "NAS",
            "NYS": "NYS",
            "NYSE": "NYS",
            "AMS": "AMS",
            "AMEX": "AMS",
            "HKS": "HKS",
            "HNX": "HNX",
            "HSX": "HSX",
            "TSE": "TSE",
            "SHS": "SHS",
            "SZS": "SZS",
        }
        return mapping.get(exchange.upper(), "NAS")

    def _fetch_price(self, symbol: str) -> tuple[float, float]:
        params = {
            "AUTH": "",
            "EXCD": self._map_exchange_for_price(self.exchange),
            "SYMB": symbol,
        }
        data = self._http(
            "GET",
            "/uapi/overseas-price/v1/quotations/price",
            headers=self._api_headers("HHDFS00000300"),
            params=params,
        )

        output = data.get("output") or {}
        last = output.get("last")
        if last is None:
            raise RuntimeError(f"현재가 조회 실패: {data}")
        last_f = float(last)
        rate = output.get("rate")
        base = output.get("base")
        if rate not in (None, ""):
            change_pct = float(rate)
        elif base not in (None, "", 0, "0"):
            base_f = float(base)
            change_pct = ((last_f - base_f) / base_f * 100.0) if base_f > 0 else 0.0
        else:
            change_pct = 0.0
        return last_f, change_pct

    def _refresh_price(self, symbol: str) -> None:
        now = time.monotonic()
        sym = symbol.upper()
        cached_at = self._target_price_cached_at_by_symbol.get(sym, 0.0)
        if now - cached_at < 1.0 and sym in self._target_price_cache:
            return

        price, change_pct = self._fetch_price(sym)
        self._target_price_cache[sym] = price
        self._target_change_cache[sym] = change_pct
        self._target_price_cached_at_by_symbol[sym] = now

    def _map_exchange_for_order(self, exchange: str) -> str:
        mapping = {
            "NAS": "NASD",
            "NASD": "NASD",
            "NYS": "NYSE",
            "NYSE": "NYSE",
            "AMS": "AMEX",
            "AMEX": "AMEX",
            "HKS": "SEHK",
            "SEHK": "SEHK",
            "SHS": "SHAA",
            "SHAA": "SHAA",
            "SZS": "SZAA",
            "SZAA": "SZAA",
            "TSE": "TKSE",
            "TKSE": "TKSE",
            "HNX": "HASE",
            "HASE": "HASE",
            "HSX": "VNSE",
            "VNSE": "VNSE",
        }
        return mapping.get(exchange.upper(), "NASD")

    def _currency_by_exchange(self, ovrs_excg_cd: str) -> str:
        mapping = {
            "NASD": "USD",
            "NYSE": "USD",
            "AMEX": "USD",
            "SEHK": "HKD",
            "SHAA": "CNY",
            "SZAA": "CNY",
            "TKSE": "JPY",
            "HASE": "VND",
            "VNSE": "VND",
        }
        return mapping.get(ovrs_excg_cd, "USD")

    @staticmethod
    def _to_int(value) -> int:
        if value in (None, "", " "):
            return 0
        try:
            return int(float(str(value).replace(",", "")))
        except (ValueError, TypeError):
            return 0

    @staticmethod
    def _to_float(value) -> float:
        if value in (None, "", " "):
            return 0.0
        try:
            return float(str(value).replace(",", ""))
        except (ValueError, TypeError):
            return 0.0

    def _extract_positions(self, rows: list[dict]) -> dict[str, Position]:
        positions: dict[str, Position] = {}
        for row in rows:
            sym = str(row.get("pdno") or row.get("ovrs_pdno") or row.get("std_pdno") or "").upper()
            if not sym:
                continue
            qty = self._to_int(row.get("cblc_qty13"))
            if qty <= 0:
                qty = self._to_int(row.get("ovrs_cblc_qty"))
            avg = self._to_float(row.get("avg_unpr3"))
            if avg <= 0:
                avg = self._to_float(row.get("pchs_avg_pric"))
            if qty > 0:
                positions[sym] = Position(symbol=sym, quantity=qty, avg_price=avg)
        return positions

    def _fetch_balance_fallback(self) -> dict[str, Position]:
        ovrs_excg_cd = self._map_exchange_for_order(self.exchange)
        tr_crcy_cd = self._currency_by_exchange(ovrs_excg_cd)
        tr_id = "TTTS3012R" if self.env == "real" else "VTTS3012R"
        params = {
            "CANO": self.account_no,
            "ACNT_PRDT_CD": self.product_code,
            "OVRS_EXCG_CD": ovrs_excg_cd,
            "TR_CRCY_CD": tr_crcy_cd,
            "CTX_AREA_FK200": "",
            "CTX_AREA_NK200": "",
        }
        data = self._http(
            "GET",
            "/uapi/overseas-stock/v1/trading/inquire-balance",
            headers=self._api_headers(tr_id),
            params=params,
        )
        out1 = data.get("output1") or []
        if isinstance(out1, dict):
            out1 = [out1]
        return self._extract_positions(out1)

    def _resolve_tr_id(self, side: str, ovrs_excg_cd: str) -> str:
        side = side.lower()
        if side not in ("buy", "sell"):
            raise ValueError("side must be 'buy' or 'sell'")

        if side == "buy":
            if ovrs_excg_cd in ("NASD", "NYSE", "AMEX"):
                tr_id = "TTTT1002U"
            elif ovrs_excg_cd == "SEHK":
                tr_id = "TTTS1002U"
            elif ovrs_excg_cd == "SHAA":
                tr_id = "TTTS0202U"
            elif ovrs_excg_cd == "SZAA":
                tr_id = "TTTS0305U"
            elif ovrs_excg_cd == "TKSE":
                tr_id = "TTTS0308U"
            elif ovrs_excg_cd in ("HASE", "VNSE"):
                tr_id = "TTTS0311U"
            else:
                raise RuntimeError(f"지원하지 않는 거래소 코드: {ovrs_excg_cd}")
        else:
            if ovrs_excg_cd in ("NASD", "NYSE", "AMEX"):
                tr_id = "TTTT1006U"
            elif ovrs_excg_cd == "SEHK":
                tr_id = "TTTS1001U"
            elif ovrs_excg_cd == "SHAA":
                tr_id = "TTTS1005U"
            elif ovrs_excg_cd == "SZAA":
                tr_id = "TTTS0304U"
            elif ovrs_excg_cd == "TKSE":
                tr_id = "TTTS0307U"
            elif ovrs_excg_cd in ("HASE", "VNSE"):
                tr_id = "TTTS0310U"
            else:
                raise RuntimeError(f"지원하지 않는 거래소 코드: {ovrs_excg_cd}")

        if self.env == "demo":
            tr_id = "V" + tr_id[1:]
        return tr_id

    def _place_order(self, side: str, symbol: str, quantity: int) -> float:
        """주문을 실행하고 주문가를 반환한다."""
        if quantity <= 0:
            return 0.0

        sym = symbol.upper()
        ovrs_excg_cd = self._map_exchange_for_order(self.exchange)
        tr_id = self._resolve_tr_id(side, ovrs_excg_cd)
        price, _ = self._fetch_price(sym)

        # KIS 규칙: 1달러 이상 주문가는 소수점 2자리까지 허용
        if price >= 1:
            ord_price = f"{price:.2f}"
        else:
            # 1달러 미만 종목은 더 세밀한 호가가 필요할 수 있어 4자리까지 전달
            ord_price = f"{price:.4f}"

        body = {
            "CANO": self.account_no,
            "ACNT_PRDT_CD": self.product_code,
            "OVRS_EXCG_CD": ovrs_excg_cd,
            "PDNO": sym,
            "ORD_QTY": str(int(quantity)),
            "OVRS_ORD_UNPR": ord_price,
            "CTAC_TLNO": "",
            "MGCO_APTM_ODNO": "",
            "SLL_TYPE": "00" if side == "sell" else "",
            "ORD_SVR_DVSN_CD": "0",
            "ORD_DVSN": "00",
        }
        data = self._http(
            "POST",
            "/uapi/overseas-stock/v1/trading/order",
            headers=self._api_headers(tr_id),
            body=body,
        )
        if str(data.get("rt_cd", "")) != "0":
            msg_cd = data.get("msg_cd", "")
            msg1 = data.get("msg1", "")
            raise RuntimeError(f"주문 실패({msg_cd}): {msg1}")

        # 주문 후 잔고를 강제 갱신해 대시보드와 내부 상태를 빠르게 일치시킵니다.
        self._last_balance_at = 0.0
        self._target_price_cache[sym] = price
        self._target_change_cache[sym] = self._target_change_cache.get(sym, 0.0)
        self._target_price_cached_at_by_symbol[sym] = time.monotonic()
        return price

    def _inquire_psamount_output(self, symbol: str, price: float) -> dict | None:
        sym = symbol.upper()
        ovrs_excg_cd = self._map_exchange_for_order(self.exchange)
        tr_id = "TTTS3007R" if self.env == "real" else "VTTS3007R"
        params = {
            "CANO": self.account_no,
            "ACNT_PRDT_CD": self.product_code,
            "OVRS_EXCG_CD": ovrs_excg_cd,
            "OVRS_ORD_UNPR": f"{price:.4f}",
            "ITEM_CD": sym,
        }
        data = self._http(
            "GET",
            "/uapi/overseas-stock/v1/trading/inquire-psamount",
            headers=self._api_headers(tr_id),
            params=params,
        )
        if str(data.get("rt_cd", "")) != "0":
            return None
        output = data.get("output")
        if isinstance(output, dict):
            return output
        return None

    def _refresh_balance(self) -> None:
        now = time.monotonic()
        if now - self._last_balance_at < 1.0:
            return

        tr_id = "CTRP6504R" if self.env == "real" else "VTRP6504R"
        params = {
            "CANO": self.account_no,
            "ACNT_PRDT_CD": self.product_code,
            "WCRC_FRCR_DVSN_CD": "02",
            "NATN_CD": "000",
            "TR_MKET_CD": "00",
            "INQR_DVSN_CD": "00",
        }
        data = self._http(
            "GET",
            "/uapi/overseas-stock/v1/trading/inquire-present-balance",
            headers=self._api_headers(tr_id),
            params=params,
        )

        out1 = data.get("output1") or []
        out2 = data.get("output2") or []
        if isinstance(out1, dict):
            out1 = [out1]
        if isinstance(out2, dict):
            out2 = [out2]

        # output1: 종목별 잔고
        positions = self._extract_positions(out1)
        if not positions:
            try:
                positions = self._fetch_balance_fallback()
            except RuntimeError:
                pass
        self._positions = positions

        # output2: 계좌 요약
        if out2:
            summary = out2[0]
            cash = summary.get("frcr_dncl_amt_2") or summary.get("tot_dncl_amt") or 0
            equity = summary.get("tot_asst_amt") or summary.get("evlu_amt_smtl") or 0
            self._cash_usd = float(cash or 0)
            self._equity_usd = float(equity or 0)

        self._last_balance_at = now

    def get_tick(self, symbol: str) -> Tick:
        sym = symbol.upper()
        self._refresh_price(sym)
        self._refresh_balance()
        price = self._target_price_cache.get(sym)
        if price is None:
            raise RuntimeError(f"현재가 조회 실패: {sym}")
        return Tick(symbol=sym, price=round(price, 2), timestamp=datetime.now())

    def get_cash(self) -> float:
        self._refresh_balance()
        return self._cash_usd

    def get_position(self, symbol: str) -> Position:
        self._refresh_balance()
        p = self._positions.get(symbol.upper())
        if p is None:
            return Position(symbol=symbol)
        return p

    def buy_market(self, symbol: str, quantity: int) -> float:
        qty = int(quantity)
        if qty <= 0:
            return 0.0
        sym = symbol.upper()
        price, _ = self._fetch_price(sym)
        safe_qty = self.suggest_buy_quantity(sym, price, price * qty)
        qty = min(qty, safe_qty)
        if qty <= 0:
            raise RuntimeError("주문가능수량이 0입니다.")

        try:
            order_price = self._place_order("buy", sym, qty)
            # 주문 성공 시 로컬 잔액 즉시 차감 (API 반영 지연 대비)
            self._cash_usd = max(0.0, self._cash_usd - order_price * qty)
            return order_price
        except RuntimeError as e:
            # 주문가능금액 초과 시 수량을 한 번 더 줄여 재시도
            msg = str(e)
            if "APBK0952" not in msg:
                raise
            retry_qty = self.suggest_buy_quantity(sym, price, price * max(1, qty - 1))
            retry_qty = min(retry_qty, max(0, qty - 1))
            if retry_qty <= 0:
                raise
            order_price = self._place_order("buy", sym, retry_qty)
            self._cash_usd = max(0.0, self._cash_usd - order_price * retry_qty)
            return order_price

    def sell_market(self, symbol: str, quantity: int) -> float:
        sym = symbol.upper()
        pos = self.get_position(sym)
        qty = min(int(quantity), int(pos.quantity))
        if qty <= 0:
            return 0.0
        order_price = self._place_order("sell", sym, qty)
        # 매도 후 로컬 잔액 즉시 가산 (API 반영 지연 대비)
        if order_price > 0:
            self._cash_usd += order_price * qty
        return order_price

    def suggest_buy_quantity(self, symbol: str, price: float, max_budget: float) -> int:
        if price <= 0:
            return 0

        budget_limit_qty = int(max(0.0, max_budget) // price)
        if budget_limit_qty <= 0:
            return 0

        try:
            output = self._inquire_psamount_output(symbol, price)
        except RuntimeError:
            output = None

        if not output:
            # 조회 실패 시에도 과대주문을 피하기 위해 보수적으로 산정
            fallback_qty = int(max(0.0, min(max_budget, self.get_cash() * 0.95)) // price)
            return min(budget_limit_qty, fallback_qty)

        qty_keys = (
            "ord_psbl_qty",
            "max_ord_psbl_qty",
            "ovrs_max_ord_psbl_qty",
            "echm_af_ord_psbl_qty",
        )
        amount_keys = (
            "ovrs_ord_psbl_amt",
            "ord_psbl_frcr_amt",
            "frcr_ord_psbl_amt1",
            "echm_af_ord_psbl_amt",
            "sll_ruse_psbl_amt",
        )

        qty_candidates = [self._to_int(output.get(k)) for k in qty_keys]
        qty_candidates = [q for q in qty_candidates if q > 0]

        amount_candidates = [self._to_float(output.get(k)) for k in amount_keys]
        amount_candidates = [a for a in amount_candidates if a > 0]

        limit_by_qty = min(qty_candidates) if qty_candidates else budget_limit_qty
        if amount_candidates:
            # 수수료/환율 지연 반영을 고려해 2% 여유를 둡니다.
            limit_by_amount = int((min(amount_candidates) * 0.98) // price)
        else:
            limit_by_amount = budget_limit_qty

        final_qty = min(budget_limit_qty, limit_by_qty, limit_by_amount)
        return max(0, final_qty)

    def account_value(self, symbol: str, last_price: float) -> float:
        self._refresh_balance()
        if self._equity_usd > 0:
            return self._equity_usd

        total = self._cash_usd
        for sym, p in self._positions.items():
            price = self._target_price_cache.get(sym)
            if price is not None:
                total += p.quantity * price
        return total

    def account_info(self) -> dict:
        return {
            "account_name": "한국투자 연결 계좌",
            "account_no_masked": format_account_no(self.account_no, self.product_code, self.show_full_account_no),
            "account_type": "실전" if self.env == "real" else "모의",
            "currency": "USD",
        }

    def get_target_stats(self, symbols: list[str]) -> dict[str, dict]:
        now = time.monotonic()
        if now - self._target_price_cached_at < 1.0 and self._target_price_cache:
            out: dict[str, dict] = {}
            for s in symbols:
                p = self._target_price_cache.get(s)
                c = self._target_change_cache.get(s)
                out[s] = {
                    "price": (round(p, 2) if p is not None else None),
                    "change_pct": (round(c, 2) if c is not None else None),
                    "updown": "UP" if (c or 0) > 0 else "DOWN" if (c or 0) < 0 else "FLAT",
                }
            return out

        out: dict[str, dict] = {}
        for symbol in symbols:
            try:
                price, change_pct = self._fetch_price(symbol)
                out[symbol] = {
                    "price": round(price, 2),
                    "change_pct": round(change_pct, 2),
                    "updown": "UP" if change_pct > 0 else "DOWN" if change_pct < 0 else "FLAT",
                }
                self._target_price_cache[symbol] = price
                self._target_change_cache[symbol] = change_pct
            except RuntimeError:
                out[symbol] = {"price": None, "change_pct": None, "updown": "N/A"}

        if out:
            self._target_price_cached_at = now
        return out


def mask_account_no(account_no: str, product_code: str) -> str:
    if not account_no:
        return "미입력"
    head = account_no[:2]
    tail = account_no[-2:] if len(account_no) >= 4 else ""
    core_len = max(0, len(account_no) - len(head) - len(tail))
    masked = f"{head}{'*' * core_len}{tail}"
    if product_code:
        return f"{masked}-{product_code}"
    return masked


def format_account_no(account_no: str, product_code: str, show_full: bool) -> str:
    if show_full:
        if product_code:
            return f"{account_no}-{product_code}"
        return account_no
    return mask_account_no(account_no, product_code)
