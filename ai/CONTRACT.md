# AI 투자 데이터 계약 초안 (단계 1, 초안이라 GPT 검토 후 확정)

구현 코드는 moatradar/aiinvest/ 에 있고 기존 3계좌 엔진(moatradar/paper.py)과 서로 import하지 않는다.
data/ai/ 아래 경로만 쓴다. 기존 data/paper/, docs/, .github/ 는 건드리지 않는다.

## 결정 파일 data/ai/decisions/<account_id>/<decision_id>.json
필수: decision_id, account_id(gpt, claude, joint), author(gpt, claude), model_id, strategy_version, ticker, market(US, KR),
currency(USD, KRW), action(buy, sell, hold), order_type(next_open, limit), observed_at, expires_at(시간대 포함, 최대 7일),
rationale, state(proposed, approved, rejected, filled, expired, canceled)
조건부: buy는 target_weight(0 초과 1 이하) 또는 target_amount 중 정확히 하나. limit이면 limit_price.
선택: source_ids, thesis_id, approvals[{author, decision_hash, approved_at}]
- 독립 계좌는 자기 계좌 author만. 공동 계좌는 두 AI가 현재 주문 조건과 같은 decision_hash로 승인해야 approved, filled 가능.
- decision_hash는 주문 조건 필드(account, ticker, market, currency, action, target, order_type, limit_price, expires_at, strategy_version)의 해시다. 근거 문구는 제외. 조건이 바뀌면 기존 승인은 무효.
- 해시는 내용 동일성만 본다. 작성자 신원 증명이 아니다(같은 계정이면 위조 가능). 공동 계좌는 독립 인증 검증 전 활성화 금지.
- fill_id는 decision_id에서 결정적으로 만들어 재시도 중복 체결을 막는다.
- 검증기: moatradar/aiinvest/decision.py validate_decision(decision, now). 장부는 쓰지 않는다.

## 화면용 필드(GPT 앱과 맞출 것, 제안)
- 종목마다 market(US, KR)로 국기 배지, instrument_type(equity, etf)로 ETF 배지. ETF 배지는 등급과 분리.
- 통화(USD, KRW)와 종목 코드 표기는 야후 심볼 기준(예: 005930.KS, 247540.KQ, NVDA).
- 계좌별 summary는 기존 summary.json과 같은 모양을 목표로 하되 market, currency 필드를 종목마다 추가.

## 시세 요약(단계 1 수집기가 만든다) 종목별
last_date, last_close, currency, bars, avg_vol20, avg_dollar_vol20, zero_vol20, high52, low52, ret_1m, ret_12m, type
- 전체 일봉 이력은 저장하지 않는다. 후보와 보유 종목만 필요 시 이력을 가져온다.
