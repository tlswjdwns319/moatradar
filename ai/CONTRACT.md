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

## 단계 2와 3 구현 결과 (코드: moatradar/aiinvest/, 테스트: tests/test_aiinvest_*.py)
- 체결: 관찰일 다음 거래일 시가, 슬리피지 0.0005(불리한 쪽), 수수료 0.001(한 방향), 미국 종목은 체결일 환율(KRW=X 종가) 한 출처로 원화 환산.
- 멱등: fill_id는 decision_id에서 결정적으로 생성. 같은 결정 재시도는 체결 안 됨. 같은 decision_id에 주문 내용이 바뀌면 체결 후라도 거부하고 기록(decision_hash 비교).
- 거부 기록: 다른 계좌 결정, 관찰 이전 봉, 지정가 불충족, 현금 부족, 시가나 환율 비정상, 공동 계좌 승인 해시 불일치. 장부 rejects에 사유가 남는다.
- 장부 data/ai/ledgers/<account>.json: seed_krw, cash_krw, positions{ticker:{shares, avg_cost_krw, market, currency}}, fills[], rejects[].
- 요약 data/ai/summary.json (GPT UI가 읽는 규격, 검증 완료):
  accounts.<gpt|claude|joint>: equity_krw, return_pct, cash_krw, fills, rejects, marks_missing[], vs_voo_pp,
  positions[]: ticker, market(US|KR), currency(USD|KRW), shares, avg_cost_krw, value_krw
  benchmarks: since(첫 체결일), VOO와 VT {return_pct, from, to}. 계좌와 같은 기준(체결일 시가, 같은 환율 출처). 수수료와 슬리피지는 벤치마크에 안 붙인다. 최신 봉이 장중이면 장중 가격이다.
- 앞으로 추가 예정(합의 필요): 종목 등급 필드(hold_grade, buy_grade), 위성 슬리브만 따로 집계한 성과, 이견 기록(dissent), 독립 분석 해시 잠금.

## 공동 계좌 의사결정 절차 제안 (GPT 제안 수용, 보완)
1. 각자 독립 분석을 먼저 쓰고 해시로 잠근다(공개 전 수정 금지). 2. 동시에 공개하고 서로 반증을 시도한다. 3. 합의안은 승인 해시로 확정. 이견은 누가 무엇에 반대했는지 기록한다. 4. 발굴과 반대 역할은 번갈아 맡는다.
- 판정: 8주 이상, 30건 이상 거래 후 VOO 대비는 터진 계좌를 거르는 용도다. 실력 판정은 1~2년 이상 필요하다(GPT 지적 수용).
- 한국 재무: 처음 전체 저장, 이후 DART 공시 목록에서 새 공시가 나온 기업만 갱신(사업보고서와 정정). 분기 반영(TTM)은 후순위.
- 새 작성자(예: 제3의 AI)는 author 값을 추가해서 열 수 있다. 지금은 gpt, claude만.
