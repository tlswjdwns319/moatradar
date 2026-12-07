import json
import os
from datetime import datetime, timedelta, timezone

from moatradar.aiinvest import execute as E, rules as R, store as S
from tests.test_aiinvest_execute import dec, fake, noev, put, asobs

UTC = timezone.utc
BUY_NOW = datetime(2026, 11, 30, 3, 0, tzinfo=UTC)
LIVE = datetime(2026, 11, 30, 15, 30, tzinfo=UTC)       # 월요일 뉴욕 10:30, 미국 정규장


def quote_at(price, age_min=5, now=LIVE):
    return lambda sym: {"price": price, "time": now - timedelta(minutes=age_min)}


def seeded(tmp_path):
    root = str(tmp_path)
    put(root, dec())
    E.run(root, ["claude"], BUY_NOW, fetch=fake, fetch_events=noev, received_at=asobs)        # VOO 보유 상태 만들기
    return root


def test_session_and_freshness_rules():
    mon = lambda h, m: datetime(2026, 11, 30, h, m, tzinfo=UTC)
    assert E.session_open("KR", mon(2, 0)) and not E.session_open("KR", mon(7, 0)) and not E.session_open("KR", mon(6, 40))   # 11:00 KST 열림, 15:40 KST 닫힘
    assert E.session_open("US", mon(15, 0)) and not E.session_open("US", mon(14, 0)) and not E.session_open("US", mon(21, 30))  # 겨울 EST 기준 10:00 열림
    assert not E.session_open("US", datetime(2026, 11, 29, 16, 0, tzinfo=UTC))                                                  # 일요일
    assert E.session_open("US", datetime(2026, 7, 1, 14, 0, tzinfo=UTC))                                                        # 여름(EDT) 10:00 뉴욕도 열림
    q = {"price": 100.0, "time": LIVE - timedelta(minutes=5)}
    assert E.quote_usable("US", LIVE, q)
    assert not E.quote_usable("US", LIVE, {"price": 100.0, "time": LIVE - timedelta(minutes=45)})           # 오래된 시세(휴장일 마지막 값 등)
    assert not E.quote_usable("US", LIVE, {"price": 100.0, "time": LIVE + timedelta(minutes=5)})            # 미래 시각
    assert not E.quote_usable("US", LIVE, None)


def test_now_sell_fills_at_live_price_during_session_and_waits_when_market_closed(tmp_path):
    root = seeded(tmp_path)
    put(root, dec(decision_id="claude-2026-11-30-voo-exit-01", action="sell", order_type="now", observed_at="2026-11-30T12:00:00+00:00",
                  expires_at="2026-12-02T12:00:00+00:00", target_weight=None))
    early = datetime(2026, 11, 30, 13, 0, tzinfo=UTC)                                   # 뉴욕 08:00, 개장 전
    summ, fills = E.run(root, ["claude"], early, fetch=fake, fetch_events=noev, quote=quote_at(560.0, now=early))
    assert fills == [] and summ == {}                                                  # 장 시작 전: 체결 없음, 요약 안 건드림
    summ, fills = E.run(root, ["claude"], LIVE, fetch=fake, fetch_events=noev, quote=quote_at(560.0))
    assert len(fills) == 1 and fills[0]["side"] == "sell" and fills[0]["effective_at"] == LIVE.isoformat()
    assert abs(fills[0]["price_krw"] - 560.0 * 1420.0 * (1 - 0.0005)) < 1e-6          # 장중 현재가와 최신 환율
    assert S.load_ledger(root, "claude")["positions"] == {}


def test_limit_buy_only_fills_when_price_at_or_below_limit_and_never_pays_above_it(tmp_path):
    root = str(tmp_path)
    put(root, dec(decision_id="claude-2026-11-30-voo-lim-01", order_type="limit", limit_price=500.0, observed_at="2026-11-30T15:00:00+00:00",
                  expires_at="2026-12-02T15:00:00+00:00", target_weight=None, target_amount=1_000_000))
    summ, fills = E.run(root, ["claude"], LIVE, fetch=fake, fetch_events=noev, quote=quote_at(510.0))
    assert fills == []                                                                 # 지정가보다 비싸면 안 산다
    summ, fills = E.run(root, ["claude"], LIVE + timedelta(minutes=15), fetch=fake, fetch_events=noev, quote=quote_at(498.0, now=LIVE + timedelta(minutes=15)))
    assert len(fills) == 1 and fills[0]["price_krw"] <= 500.0 * 1420.0 + 1e-6          # 슬리피지를 붙여도 한도 이하


def test_intraday_mode_fills_next_open_buys_at_live_price_during_session_and_waits_when_quote_is_stale(tmp_path):
    """2026-11-27 사용자 지시: 장 마감 뒤에 체결하지 말고 조건이 맞으면 실시간으로 거래한다. next_open 결정도 정규장 중 신선한 시세로 체결한다."""
    root = str(tmp_path)
    put(root, dec(observed_at="2026-11-30T15:00:00+00:00", expires_at="2026-12-02T15:00:00+00:00"))       # next_open
    summ, fills = E.run(root, ["claude"], LIVE, fetch=fake, fetch_events=noev, quote=quote_at(500.0, age_min=45))
    assert fills == []                                                                                      # 시세가 낡았으면 기다린다
    summ, fills = E.run(root, ["claude"], LIVE, fetch=fake, fetch_events=noev, quote=quote_at(500.0))
    assert len(fills) == 1 and fills[0]["effective_at"].startswith("2026-11-30T15:30")


def test_take_profit_rules_and_now_exit_decisions():
    ledger = {"positions": {"AAA": {"shares": 10.0, "avg_cost_krw": 1000.0, "opened": "2026-11-20"}}}
    a = {"account_id": "claude", "author": "claude", "model_id": "m", "analysis_id": "an-1",
         "satellite": [{"ticker": "AAA", "kill_rules": [{"type": "price_above", "value": 120}, {"type": "gain_from_cost_pct", "value": 15}]}]}
    assert R.validate_kill_rules(a["satellite"][0]["kill_rules"]) == []
    assert R.triggered_exits(a, ledger, {"AAA": 110}, {"AAA": 10 * 1100.0}, "2026-11-30") == []
    hits = R.triggered_exits(a, ledger, {"AAA": 125}, {"AAA": 10 * 1100.0}, "2026-11-30")
    assert [h[1]["type"] for h in hits] == ["price_above"]
    hits = R.triggered_exits(a, ledger, {"AAA": 110}, {"AAA": 10 * 1200.0}, "2026-11-30")
    assert [h[1]["type"] for h in hits] == ["gain_from_cost_pct"]
    out = R.exit_decisions(a, hits, datetime(2026, 11, 30, 15, 30, tzinfo=UTC))
    assert out[0]["action"] == "sell" and out[0]["order_type"] == "now"


def test_live_fetch_patches_only_when_quote_is_usable():
    day = lambda s: {"2026-11-27": (500.0, 505.0, 10, 505.0), "2026-11-30": (510.0, 515.0, 10, 515.0)}
    q_ok, q_old = quote_at(560.0), quote_at(560.0, age_min=90)
    assert E.live_fetch(day, q_ok, LIVE)("VOO")["2026-11-30"][1] == 560.0
    assert E.live_fetch(day, q_old, LIVE)("VOO")["2026-11-30"][1] == 515.0              # 오래된 시세는 무시
    assert E.live_fetch(day, q_ok, LIVE)("KRW=X") == day("x")                           # 환율은 그대로
    assert E.live_fetch(day, q_ok, datetime(2026, 11, 30, 22, 0, tzinfo=UTC))("VOO")["2026-11-30"][1] == 515.0   # 장 마감 후


def test_mark_fetch_values_positions_with_live_quote_while_fills_stay_on_daily_bars(tmp_path):
    root = seeded(tmp_path)
    mark = E.live_fetch(fake, quote_at(600.0), LIVE)
    summ, _ = E.run(root, ["claude"], LIVE, fetch=fake, fetch_events=noev, mark_fetch=mark)
    base, _ = E.run(root, ["claude"], LIVE, fetch=fake, fetch_events=noev)
    pos = lambda s: s["accounts"]["claude"]["equity_krw"]
    assert pos(summ) > pos(base)                                                       # 평가는 실시간 600 기준으로 올라간다(기준 봉 종가보다 높게 가정)


def test_us_early_close_and_quote_time_in_session():
    day = lambda h, m: datetime(2026, 11, 27, h, m, tzinfo=UTC)          # 추수감사절 다음 날, EST 13:00 = 18:00 UTC 조기 마감
    assert E.session_open("US", day(17, 59)) and not E.session_open("US", day(18, 0)) and not E.session_open("US", day(19, 0))
    assert E.session_open("US", datetime(2026, 11, 30, 20, 0, tzinfo=UTC))                              # 다음 월요일은 정상 16:00 마감
    assert E.session_open("US", datetime(2026, 12, 24, 17, 0, tzinfo=UTC)) and not E.session_open("US", datetime(2026, 12, 24, 19, 0, tzinfo=UTC))
    assert not E.session_open("US", datetime(2026, 7, 3, 18, 30, tzinfo=UTC)) and E.session_open("US", datetime(2026, 7, 3, 16, 0, tzinfo=UTC))
    assert not E.quote_usable("US", day(18, 10), {"price": 100.0, "time": day(18, 5)})                 # 조기 마감 뒤 시세
    assert not E.quote_usable("US", day(15, 0), {"price": 100.0, "time": day(14, 20)})                 # 시세 시각이 개장 전(전일 값 따위)
    assert E.quote_usable("US", day(15, 0), {"price": 100.0, "time": day(14, 40)})
    assert not E.quote_usable("US", datetime(2026, 11, 30, 15, 0, tzinfo=UTC), {"price": 100.0, "time": datetime(2026, 11, 27, 17, 50, tzinfo=UTC)})  # 전 거래일 장중 값


def test_quote_stamped_after_run_start_fills_when_checked_against_fetch_time_clock(tmp_path):
    """2026-12-08: 실행 시작 시각을 먼저 찍고 10초쯤 뒤에 시세를 받으면, VOO처럼 초 단위로 갱신되는 시세는 시작 시각보다 뒤라서 전부 버려졌다.
    신선도는 시세를 받은 뒤의 시계로 본다. 그 시계보다도 미래인 시세는 계속 거부한다."""
    root = str(tmp_path)
    put(root, dec(observed_at="2026-11-30T15:00:00+00:00", expires_at="2026-12-02T15:00:00+00:00"))
    stamped = quote_at(500.0, age_min=0, now=LIVE + timedelta(seconds=10))
    clock = lambda: LIVE + timedelta(seconds=11)
    ahead = quote_at(500.0, age_min=0, now=LIVE + timedelta(minutes=5))
    _, fills = E.run(root, ["claude"], LIVE, fetch=fake, fetch_events=noev, quote=ahead, clock=clock)
    assert fills == []
    _, fills = E.run(root, ["claude"], LIVE, fetch=fake, fetch_events=noev, quote=stamped, clock=clock)
    assert len(fills) == 1 and fills[0]["effective_at"] == clock().isoformat()
    day = lambda s: {"2026-11-30": (510.0, 515.0, 10, 515.0)}
    assert E.live_fetch(day, stamped, LIVE, clock=clock)("VOO")["2026-11-30"][1] == 500.0
