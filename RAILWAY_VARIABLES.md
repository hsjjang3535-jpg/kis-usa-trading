# Railway Variables — 미국주식 봇

국내 `kis-trading-bot`과 **별도 서비스**에 설정합니다.

## 필수

| Variable | 예시 | 설명 |
|----------|------|------|
| `KIS_MODE` | `실전` | 모의/실전 |
| `KIS_APP_KEY` | (국내와 동일 가능) | 앱키 |
| `KIS_APP_SECRET` | | 시크릿 |
| `KIS_ACCOUNT_NO` | `12345678-01` | 통합증거금 계좌 |
| `TELEGRAM_BOT_TOKEN` | | 봇 토큰 |
| `TELEGRAM_CHAT_ID` | | 채팅 ID |
| `PORT` | `8080` | Railway 헬스체크 (`/healthz`) |

## 권장

| Variable | 기본값 | 설명 |
|----------|--------|------|
| `ENABLE_US_SIM` | `true` | 미국 시뮬 ON |
| `ENABLE_US_LIVE_ORDERS` | `false` | 실주문 ON. 선별 통과분만 실전 |
| `US_FORCE_SIM_ONLY` | `true` | **전체 시뮬 강제**. `true`면 `ENABLE_US_LIVE_ORDERS`가 true여도 실전 OFF |
| `US_LIVE_MAX_POSITIONS` | `3` | 세션당 실전 진입 최대 횟수. 동시 보유는 `US_MAX_TOTAL_USD`로 ≈2종 |
| `US_LIVE_WARMUP_MIN` | `25` | 개장 후 N분 동안 실전 금지(시뮬만). 초반 슬롯 소진 방지 |
| `US_LIVE_MAX_PER_CHECK` | `1` | 점검(폴링)당 실전 최대 건수. 점수 1등만 실전 |
| `US_LIVE_MIN_SCORE` | `250` | 이 점수 미만은 시뮬만 (GapGo 위주) |
| `US_LIVE_BLOCK_S` | `true` | S·RVOL은 실전 안 씀(시뮬만) |
| `ENABLE_US_DEFENSE_MODE` | `true` | 연속손실·세션/주간 한도 시 실전 신규 중단 |
| `US_DEFENSE_MAX_CONSEC_LOSSES` | `2` | 연속 실전 손실 N건 → 당세션 실전 OFF |
| `US_DEFENSE_SESSION_LOSS_LIMIT` | `-40` | 세션 실전 손익 ≤ 이면 당세션 실전 OFF (USD) |
| `US_DEFENSE_WEEKLY_LOSS_LIMIT` | `-80` | NY 월~금 실전 합 ≤ 이면 금요까지 실전 OFF (USD) |
| `US_FILL_WAIT_SEC` | `45` | 실전 주문 후 잔고 체결 확인 대기(초) |
| `US_FILL_POLL_SEC` | `3` | 체결 확인 폴링 간격(초) |
| `US_LIVE_AMOUNT_USD` | `750` (미설정 시 시뮬과 동일) | 실전 1회 매수 예산(USD, ≈100만원) |
| `US_MAX_TOTAL_USD` | `1500` | 실전 총 투자 한도(USD, ≈200만원) |
| `US_DYNAMIC_WATCHLIST` | `true` | 동적 스크리너 |
| `US_MAX_WATCHLIST` | `10` | 유동 후보 상한 (점수 통과분만, 억지 채움 없음) |
| `US_SCREEN_MIN_SCORE` | `2.0` | 유동 TOP 점수 하한 |
| `US_SCREEN_MIN_RATE` | `2.0` | 스크린 등락률 하한(%) |
| `US_SCREEN_INTERVAL_MIN` | `30` | 후보 재갱신 주기(분) |
| `US_SCREEN_VOL_RANG` | `0` | 순위 거래량 조건 (0=전체. 3이면 개장 직후 빈 풀이 잦음) |
| `US_SCREEN_INCLUDE_NYS` | `true` | 뉴욕 순위 합치기 |
| `US_EXCLUDE_MEGA_CAP` | `true` | 시총 상위·초대형 블록 제외 |
| `US_EXCLUDE_ETP` | `true` | 해외 ETP(ETF/ETN/레버리지 등) 제외 — 일반주만 |
| `US_MEGA_CAP_RANK_CUTOFF` | `50` | 시총순위 이내 제외 |
| `US_FALLBACK_WATCHLIST` | `SOFI:NAS,...` | 1·2차 순위 모두 실패 시에만 |
| `US_SCREEN_MIN_RATE_RELAXED` | `0.5` | 풀 비면 등락 하한 완화 |
| `ENABLE_US_S_RULE` | `true` | S·RVOL 규칙 |
| `ENABLE_US_ORB` | `true` | ORB(오프닝 레인지 돌파) |
| `ENABLE_US_GAP_GO` | `true` | Gap & Go (시가갭+ORB고+RVOL) |
| `US_REQUIRE_ABOVE_VWAP` | `true` | 롱은 근사 VWAP 위만 |
| `US_GAP_MIN_PCT` | `2.5` | Gap&Go 최소 시가갭 % |
| `US_ORB_MINUTES` | `10` | ORB 레인지 분 |
| `US_SIM_MIN_RVOL` | `2.5` | S 시간보정 RVOL 하한 |
| `US_WATCHLIST` | `AAPL:NAS,...` | 동적 실패 시 폴백 / 고정 모드 |
| `US_POLL_INTERVAL_MIN` | `5` | 정규장 점검 주기(분) — 신규 진입·스크리너 |
| `US_EXIT_POLL_SEC` | `60` | 보유 종목 손절·익절만 (초). 매수 후에만 동작 |
| `US_SELL_FAIL_COOLDOWN_SEC` | `180` | 실전 매도 실패 후 같은 종목 재시도 대기(초) |
| `US_ERROR_NOTIFY_COOLDOWN_SEC` | `300` | 동일 오류 텔레그램 알림 최소 간격(초) |
| `US_SIM_AMOUNT_USD` | `750` | 시뮬 1회 가상 매수(USD, ≈100만원) |
| `US_SIM_STOP_LOSS_PCT` | `2.0` | 손절 % |
| `US_SIM_TAKE_PROFIT_PCT` | `6.0` | 익절 % (하드). 왕복수수료~0.5% 반영 기본 |
| `US_FEE_ONE_WAY_PCT` | `0.25` | 매수·매도 각 수수료 %. 알림 순손익·손익비 참고 |
| `US_PARALLEL_SIM` | `true` | 주포지션 보유 중 다른 종목 병렬 시뮬 |
| `US_MAX_SIM_POSITIONS` | `5` | 병렬 시뮬 최대 종목 수 |
| `US_SKIP_NOTIFY_INTERVAL_MIN` | `120` | 워치 스킵 사유 텔레그램 요약 주기(분). 개장 직후는 생략 |
| `US_MID_REPORT_HOUR_NY` | `12` | 정규장 중간 보고 (NY 시각 이후 세션 중 1회, 놓치면 재시도) |
| `ENABLE_US_SWING_SIM` | `true` | 20일선 눌림 스윙 시뮬. 실주문 없음 |
| `ENABLE_US_OVERNIGHT_SIM` | `true` | 종가 강도 오버나잇 시뮬. 다음 정규장 시가 청산 |
| `US_ALT_MAX_POSITIONS` | `4` | 스윙+오버나잇 동시 보유 상한 |
| `US_ALT_AMOUNT_USD` | `750` | 추가 시뮬 1회 가상 매수(USD) |
| `US_SWING_STOP_PCT` | `4.0` | 스윙 손절 % |
| `US_SWING_TAKE_PCT` | `8.0` | 스윙 익절 % |
| `US_SWING_MAX_HOLD` | `5` | 스윙 최대 보유 거래일 |
| `US_ALT_CLOSE_SCAN_MIN` | `375` | 개장 후 이 분이 지나면 장마감 스캔 1회 (15:45 ET) |
| `US_LOOP_STALE_SEC` | `300` | 정규장 중 루프 5분 무응답 시 헬스 503 → Railway 재시작 |
| `US_HEARTBEAT_HOUR_KST` | `22` | 일일 하트비트(KST) |
| `API_SECRET` | (임의) | `/health` 보호용 |

### 환전·수수료 운영

- 매수 시 원/달러 환율을 포지션에 기록하고, 매도 알림에서 비교합니다.
- 매도환율이 매수 때보다 **높으면** `환전 검토 가능`, **낮으면** `달러 보유 권장`을 안내합니다.
- **환전 주문은 봇이 넣지 않습니다.** 원할 때만 한투 앱에서 수동 환전하세요.
- 한투 앱 **자동환전**이 켜져 있으면 끄세요.
- `US_SIM_TAKE_PROFIT_PCT` 기본 `6.0`은 편도 `0.25%`×2 왕복을 감안한 값입니다. Railway에 `5.0`이 남아 있으면 삭제하거나 `6.0`으로 바꾸세요.

### 거래소 코드

- `NAS` 나스닥  
- `NYS` 뉴욕  
- `AMS` 아멕스  

## 체크리스트

- [ ] 국내 봇과 **다른** Railway 서비스/프로젝트
- [ ] `US_FORCE_SIM_ONLY=true` (전체 시뮬) 또는 실전 시 `false` + `ENABLE_US_LIVE_ORDERS=true`
- [ ] 통합증거금 신청된 계좌
- [ ] 시작 텔레그램에 `🇺🇸 미국주식 봇 시작` 표시
