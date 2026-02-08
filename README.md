# kis-paper-overseas

한국투자증권(KIS) 해외주식 대시보드/자동매매 템플릿. KIS OpenAPI를 사용하여 해외주식 실시간 시세 조회, 계좌 연동, 자동매매를 수행한다. 외부 의존성 없이 Python 표준 라이브러리만 사용.

## 빠른 실행

```bash
cp .env.example .env   # 최초 1회 — KIS API 키 입력 필수
python3 run.py         # 트레이더 + 대시보드 동시 실행
# 브라우저: http://localhost:8000
```

테스트 프레임워크 없음. import 검증: `python3 -c "from trader.engine import MultiSymbolTradingEngine"`

## Architecture

```
run.py                    # 진입점: HTTP 서버(스레드) + 메인 루프(step → dashboard write)
trader/
  config.py               # .env → Settings 데이터클래스
  models.py               # Tick, Position 데이터클래스
  strategy.py             # TrendFollowStrategy (Signal: BUY/SELL/HOLD)
  engine.py               # build_strategy() + MultiSymbolTradingEngine — 매매 로직, 리스크 관리, 엔진 P&L 추적
  kis_paper.py            # Broker ABC → SimBroker, LivePriceSimBroker, KisPaperBroker
  dashboard.py            # DashboardWriter → web/status.json, web/history.json
web/
  index.html              # 단일 파일 대시보드 (vanilla JS, status.json 폴링)
  control.json            # UI→엔진 제어 (trading_enabled, broker_mode)
```

### 핵심 흐름

`run.py main()` → 매 `LOOP_SECONDS`마다 `engine.step()` 호출 → step이 전 종목 시세/시그널/포지션 수집 → 매도 우선 평가 → 매수 판단 → events 반환 → `DashboardWriter`가 JSON 기록

### Broker 패턴

추상 `Broker` 클래스를 `LivePriceSimBroker`(모의투자+실시간 시세), `KisPaperBroker`(실계좌+실시간 시세) 2개가 구현. `BROKER_MODE`로 선택. **모든 모드에서 실시간 시세를 사용하며 KIS API 키 필수.**

- `buy_market()` / `sell_market()` → 체결/주문가(`float`)를 반환하여 엔진이 정확한 가격으로 PnL 추적

### 매매 순서

1. **매도 우선**: 전 종목 손절/익절/트레일링스탑을 먼저 전부 평가 (누락 방지)
2. **매수 후행**: 매도 완료 후 별도 루프에서 신규 매수 1회만 실행

### 엔진 P&L 추적

`_engine_buy_cost`/`_engine_buy_qty`/`_engine_realized_pnl`로 엔진이 직접 매매한 포지션만 별도 추적. 브로커가 반환한 **실제 주문가** 기준으로 기록. 일일 손익 한도 체크와 PnL 표시에 사용 (계좌 전체 equity 변동과 분리).

### 제어 흐름

웹 UI → POST `/api/trading` 또는 `/api/mode` → `control.json` 기록 → 메인 루프가 매 tick마다 읽어서 엔진 상태 반영. 모드 전환 시 엔진 재생성.

### 안정성

- **예외 복구**: 메인 루프가 API 오류 등 단발 예외 시 로그만 남기고 계속 실행. 연속 10회 실패 시에만 프로그램 종료.
- **API Rate Limit**: 모든 KIS API 호출에 최소 50ms 간격 제한 (초당 최대 20회).
- **토큰 재시도**: 토큰 발급 실패 시 최대 3회 재시도 (1초, 2초 간격).
- **매수가능금액 조회**: 잔고 API 대신 매수가능금액 조회 API(psamount)로 실제 주문 가능 금액을 확인하여 매수 판단.

## Environment Variables

`.env.example`를 복사해서 `.env`로 사용. 모든 모드에서 KIS API 키 필수.

```bash
cp .env.example .env
```

| 변수 | 설명 | 기본값 |
|------|------|--------|
| `BROKER_MODE` | `sample`(모의투자) / `connected`(연결 계좌). 둘 다 실시간 시세 | `sample` |
| `SYMBOL` | 기본 종목 | `AAPL` |
| `EXCHANGE` | 거래소 | `NASD` |
| `TARGET_SYMBOLS` | 감시 종목 (쉼표 구분) | |
| `INITIAL_CASH_USD` | 초기 자본 | `10000` |
| `MAX_POSITION_USD` | 종목당 최대 포지션 | `3000` |
| `DAILY_LOSS_LIMIT_PCT` | 일일 손실 제한 비율 | `0.05` |
| `DAILY_PROFIT_TARGET_PCT` | 일일 수익 목표 비율 | `0.01` |
| `MIN_PROFIT_TO_SELL_PCT` | 최소 수익률 도달 전 매도 신호 무시 (수수료 방어) | `0.01` |
| `TAKE_PROFIT_PCT` | 건별 익절: 평균가 대비 N% 상승 시 매도 | `0.02` |
| `TRAILING_STOP_PCT` | 트레일링스탑: 고점 대비 N% 하락 시 매도 (수익구간만) | `0.01` |
| `STOP_LOSS_PCT` | 손절: 평균가 대비 N% 하락 시 즉시 매도 | `0.03` |
| `MAX_ENTRIES_PER_DAY` | 일일 진입 횟수 (0=무제한) | `3` |
| `ORDER_COOLDOWN_SECONDS` | 주문 후 대기 시간 | `3` |
| `BUY_CONFIRM_TIMEOUT_SECONDS` | 매수 체결 확인 대기시간 | `20` |
| `FAST_EMA_PERIOD` / `SLOW_EMA_PERIOD` | 추세 추종 EMA 기간 | `5` / `13` |
| `RSI_PERIOD` / `RSI_BUY_THRESHOLD` / `RSI_SELL_THRESHOLD` / `RSI_OVERBOUGHT` | RSI 파라미터 | `10` / `55` / `45` / `70` |
| `LOOP_SECONDS` | 메인 루프 주기 | `1` |
| `ENABLE_TRADING` | 주문 실행 여부 | `false` |
| `KIS_APP_KEY` / `KIS_APP_SECRET` / `KIS_ACCOUNT_NO` / `KIS_PRODUCT_CODE` | KIS API 인증 | |
| `KIS_ENV` | `real`(실전) / `demo`(모의) | `real` |

## KIS 연결 계좌 설정

`BROKER_MODE=connected`로 두고 아래 인증값을 채우면 내 계좌 조회에 사용한다.

- `KIS_APP_KEY`, `KIS_APP_SECRET`, `KIS_ACCOUNT_NO`, `KIS_PRODUCT_CODE`
- `KIS_ENV` (`real` 실전 / `demo` 모의)

주의: `BROKER_MODE=connected` + `KIS_ENV=real` + `ENABLE_TRADING=true` 조합이면 실제 계좌로 주문이 전송된다.

---

## 프로젝트 설계 규칙

### 우선순위

**안전 > 정확성 > 사용성 > 미관**

### 언어/표현 규칙

- 사용자에게 보이는 문구는 반드시 한국어로 작성한다.
- 초보자가 이해하기 쉬운 용어를 먼저 쓴다.
- 전문용어는 괄호 안에 병기한다.
  - 예: 모의투자 모드(sample)
  - 예: 연결 계좌 모드(connected)

### 대시보드 문구 규칙

- 카드 제목은 짧고 쉬운 단어를 사용한다.
- 각 카드에는 한 줄 설명(쉬운 말)을 함께 넣는다.
- 상태 값은 YES/NO 대신 의미가 드러나는 단어를 사용한다.
  - 예: 중단/정상, 활성/중지

### 설정값 명명 규칙

- 환경변수 값도 가능한 쉬운 용어를 기본값으로 사용한다.
- 하위 호환이 필요한 기존 값은 내부에서만 허용하고, 문서/화면에는 괄호로만 노출한다.

### 안전 규칙

- 기본값은 주문 비활성화로 유지한다 (`ENABLE_TRADING=false`).
- 실계좌 정보는 반드시 마스킹해서 표시한다.
- 손실 제한/주문 제한/연결 실패 시 안전 폴백이 동작하는지 확인한다.
- 실계좌 데이터와 모의 데이터가 혼동되지 않도록 명확히 구분 표시한다.

### UI/UX 점검 사항

- 사용자가 가장 먼저 봐야 할 상태(API 연결 상태, 주문 가능 여부)를 상단에 노출
- 핵심 행동(설정 확인, 실행, 중지)을 1~2단계 안에 끝나게 구성
- 에러/실패 상태는 원인과 다음 행동을 한 문장으로 안내
- 숫자/통화/시간 표기 형식을 화면 전체에서 일관되게 유지

### 투자 전략 반영 규칙

구현 시 아래 순서로 전략을 설계/적용한다.

1. **진입 조건**: 추세/모멘텀/거래량 중 최소 2개 조건 결합 (단일 지표 단독 진입 금지)
2. **청산 조건**: 손절/익절/시간기반 청산 중 최소 1개 이상 포함
3. **포지션 크기**: 계좌의 고정 비율(예: 1~5%) 기반으로 계산
4. **리스크 상한**: 1일 손실 제한, 종목당 최대 비중, 연속 손실 제한 적용

기본 전략: 추세 추종(TrendFollow) — EMA 크로스 + RSI 모멘텀 결합

전략 적용 원칙:
- 단일 지표 단독 진입 금지(오탐 방지)
- 백테스트/페이퍼 검증 없이 실주문 활성화 금지
- 파라미터는 코드 하드코딩보다 설정값(.env)으로 노출
- 신호 근거(예: 이동평균 교차)를 로그에 남긴다
- 성과 수치(PnL)는 시작자산 기준과 산식이 명확해야 한다
- 과장 표현(고수익 보장, 확정 수익 등)은 금지

### 검증 기준 (실전 전 필수)

최소 체크:
- 구간별(상승/횡보/하락) 샘플 테스트
- 주문 불가/지연/부분체결 가정 테스트
- API 실패 시 재시도 및 안전 중지 동작 확인

실전 전환 게이트:
- 1주 이상 페이퍼 운용 로그 확보
- 최대낙폭/승률/손익비 지표 확인
- 사용자 승인 후에만 `ENABLE_TRADING=true` 허용

### 구현 체크리스트

기능 추가/수정 시 아래를 완료해야 한다.
- UI/UX 관점 점검 1회
- 투자 안전 관점 점검 1회
- 대시보드 표시 문구(초보자 기준) 재확인
- 연결 실패/권한 실패/빈 데이터 케이스 확인
