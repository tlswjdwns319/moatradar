"""모의투자 엔진. 진짜 주문은 없다. 장부(ledger)에 가상 거래만 적는다.

판단은 코드 규칙이 한다(엔진 선정 종목 -> 분할매수, 탈락하면 매도). 숫자는 전부 장부의 거래에서 계산하고, 추정하지 않는다.
UI는 summary.json만 읽는다. 오르면 빨강, 내리면 파랑 같은 표시는 UI 몫이다.
"""
import json
import math
import os
from datetime import date, datetime, timezone
from pathlib import Path

START_KRW = 10_000_000   # 가상 시드는 1,000만원. 원화 그대로 들고 있다가 사고팔 때만 그날 환율로 바꾼다
START_CASH = 10_000.0     # 환율을 못 쓰는 테스트용 달러 시드
BUFFETT_MAX = 12      # 8자리가 차도 확신 점수 만점(5/5)에 A급인 후보는 12종목까지 더 산다(버핏식: 정말 좋은 건 자리를 만든다)
BUFFETT_N = 8         # 버핏 계좌만 집중: 8종목(S6 규칙의 SLOTS와 같음), 종목당 목표 비중 12.5%
N_MAX = 20            # 목표 비중 = 총자산 / N_MAX (5%)
FIRST_FRAC = 1 / 3    # 첫 매수는 목표 금액의 3분의 1
GAP_DAYS = 14         # 추가매수 최소 간격
DIP = 0.05            # 평단보다 5% 이상 내리면 추가매수 후보(눌림목)
RISE = 0.05           # 평단보다 5% 이상 오르면 추가매수 후보(상승 확인)
ADD_FRAC = 0.5        # 추가매수는 남은 목표의 절반, 단 최소 첫 매수 크기
BROKEN_SELL = "loose"    # 버핏 계좌 매도: 사업 악화(느슨한 기준)일 때만. "strict"면 점수표 탈락 기준, None이면 예전 60거래일 탈락 매도
BUFFETT_ADD_DD = None    # 버핏은 사업이 멀쩡한 채로 값이 빠지면 더 산다(코카콜라 1988, 애플). 사업 악화는 위 매도 문이 막는다
BUFFETT_SWAP = True      # 슬롯이 꽉 찼고 보유 종목이 비싸졌는데(FCF 수익률 6% 미만) 만점 후보의 FCF 수익률이 그 두 배 이상(최소 10%)이면 바꾼다(버핏, 멍거: 더 나은 기회, 높은 문턱)
SWAP_MIN_HOLD = 180      # 산 지 이만큼(일) 안 된 종목은 안 바꾼다(잦은 교체 방지)
BROKEN = {"roic": 0.06, "roic5min": 0.05, "de": 2.0, "revcagr3": -0.05, "opm_chg3": -0.06}   # 사업 악화 기준. 내가 정한 값(사 때 기준의 거의 절반), 백테스트 전에 고정
STOP_ADD_DD = 0.20    # 평단보다 20% 넘게 빠지면 더 안 산다(물타기 중단)
LOOSE_CONV_MIN = 2   # 기본, 타이밍 계좌의 근거 충족 최소 점수(2026-11-25 완화: 엔진 재생 백테스트에서 3/5와 FCF 6% 문은 현금만 40% 놀게 했다)
LOOSE_FCFY = -1.0    # 기본, 타이밍 계좌의 FCF 수익률 하한은 -100%라서 사실상 없다(값이 없으면 여전히 대기). 버핏 계좌만 A급 6% 하한 유지
CONV_MIN = 3          # 타이밍, 버핏 계좌는 근거 충족이 이 값 미만이면 후보여도 대기(사용자 요청으로 무턱대고 사지 않게, 내가 정한 값, 검증 전). 기본 계좌는 비교 기준이라 적용 안 함
ROIC_CAP = 1.0         # ROIC가 100%를 넘으면 투하자본이 너무 작아 숫자가 부풀려진 것으로 보고 믿지 않는다(내가 정한 상식선, 백테스트 전)
MAX_HOLD = 25          # 개별 종목 보유 수 상한(계좌가 지저분해지지 않게). ETF, 파킹은 제외
MAX_BUYS = 6          # 한 종목 최대 매수 횟수(안전장치)
DROP_SELL = 60        # 선정에서 빠진 채로 이만큼(거래일, 약 한 분기) 이어지면 매도. 장기 보유가 기본이라 일시 탈락으로는 안 판다
COST = 0.001          # 슬리피지 + 수수료 한쪽
BENCH = "VOO"
TRADE_FROM_UTC, TRADE_TO_UTC = 15, 21   # 미국 장중에만 매매(15시 UTC = 한국 0시). 보고는 21시 UTC 이후 아침 실행
MIN_BARS = 201        # 200일선을 계산할 최소 일봉 수
EXTENDED = 0.15       # 50일선보다 15% 넘게 위면 과열로 보고 대기
CRASH5 = -0.07        # 최근 5거래일 -7% 이하면 급락 중으로 보고 대기
MAX_NEW = 2           # 모든 계좌(기본, 타이밍, 버핏)가 하루에 새로 사는 건 최대 2건(확신 없으면 안 산다, 매일 안 사도 된다)
ETFS = ("VOO", "QQQ", "QQQM", "SCHD", "VTI", "SCHG", "VUG", "VIG", "BRK-B", "RSP", "VTV", "QUAL", "VYM", "DGRO", "IJH", "IJR")   # 개별주 말고 담을 수 있는 것. 미국 대형주를 넓게 담는 평범한 ETF만(레버리지, 인버스, 테마, 채권, 원자재 제외). 버크셔 자체 주식도 포함
ETF_DIP = 0.05        # 기본, 타이밍 계좌 ETF는 1년 고점보다 5% 이상 싸졌을 때 첫 매수. 36개월 과거 시험(etfentry): -10%는 12개월 안 전액 편입이 46%뿐이고 하위 10% 성적이 -24%였다
ETF_TIMEOUT_DAYS = 180  # 눌림을 이만큼(일) 기다려도 없으면 시장 참여 차원에서 첫 매수(E7, 시험에서 12개월 내 편입 96%, 중앙값 -1.2%로 즉시 매수와 거의 같다). 버핏 계좌는 해당 없음
ETF_BARS = 252
BUFFETT_ETF_DIP = 0.10   # VOO는 1년 고점 대비 -10% 눌림에서만. 국채 세트 T2(-10%)가 T1(-20%)보다 연 0.3점 낫고 낙폭 낮음. 2026-11-25 동결
BUFFETT_TOP_FCFY = None   # 값을 주면 버핏 계좌에서 근거 5/5 종목은 FCF 수익률 하한을 이 값까지 낮춘다(백테스트 후 결정)
BUFFETT_ETFS = tuple(ETFS)   # 버핏 계좌도 기본/타이밍과 같은 ETF를 -10% 눌림에서 산다(2026-11-25 사용자 지시로 VOO 하나에서 확대). 백테스트 B1: 연 11.7%, VOO만일 때 8.1%
HEDGES = ("GLD",)   # 방어자산(금만, 은은 사용자 지시로 뺌). 배당이 없어서 가격만으로 평가가 맞는 것만 넣는다. 배당/이자가 나오는 채권, 현금성은 배당 장부 반영 뒤에 넣는다
PARK_CASH = "SGOV"      # 버핏 계좌의 비상금(단기 국채 ETF). 사용자 지시, 과거 시험 전, EXPERIMENTAL
DRY_POWDER = 1.0        # 버핏 계좌는 쉬는 현금을 전부 단기 국채 ETF(SGOV)에 둔다. 버크셔 방식. 국채 세트 T1이 비상금 10%(T0)보다 연 0.4점 낫고 낙폭 동일, T2가 5개 중 1위(6.3%, 낙폭 -19.3). 2026-11-25 동결
PARK_VOO = False       # True면 쉬는 현금을 VOO에 매일 분할 파킹. 기본은 끔: 이유 없이 매일 VOO만 사면 엔진이 아니라 VOO 적립 기계가 된다(사용자 지적). VOO는 ETF 눌림 규칙으로만 산다
PARK_DAILY = 0.05       # VOO 파킹은 하루에 총자산의 5%씩만 늘린다(천만원을 하루에 다 넣지 않는다, 사용자 지시, 과거 시험 전, 내가 정한 임시 값)
PARK_RESERVE = 0.02     # 파킹할 때 현금으로 남겨둘 비율(총자산 대비). 미리 정한 값, 검증 안 됨
PARK_MIN = 0.01         # 파킹/회수 한 번의 최소 규모(총자산 대비). 푼돈 매매로 비용을 내지 않으려는 문턱
HEDGE_OVERRIDE = ("GLD",)   # 과거 시험(hedgetest)을 통과하지 못해도 사용자가 허용한 자산. 사유에 시험 탈락을 그대로 적는다
HEDGE_CAP = 0.15        # 방어자산 합계는 원가 기준 총자산의 15%까지(미리 정한 값, 검증 안 됨)
SAME_CO = {"GOOGL": "GOOG", "BRK-A": "BRK-B"}   # 같은 회사 다른 주식 클래스는 한 종목으로 센다


def timing_ok(closes):
    """타이밍 규칙 3개를 전부 통과해야 매수(미리 정한 규칙, 결과 보고 고치지 않는다).
    1) 종가가 200일 평균 이상(추세 위), 2) 50일 평균 대비 과열 아님, 3) 최근 5거래일 급락 아님.
    반환 (통과 여부, 사유). 일봉이 모자라면 대기."""
    if len(closes) < MIN_BARS:
        return False, "대기: 시세 이력 부족"
    last = closes[-1]
    ma200 = sum(closes[-200:]) / 200
    ma50 = sum(closes[-50:]) / 50
    r5 = last / closes[-6] - 1
    if last < ma200:
        return False, f"대기: 200일선 아래 ({(last / ma200 - 1) * 100:+.1f}%)"
    if last > ma50 * (1 + EXTENDED):
        return False, f"대기: 과열 (50일선 대비 {(last / ma50 - 1) * 100:+.1f}%)"
    if r5 <= CRASH5:
        return False, f"대기: 5일 급락 ({r5 * 100:+.1f}%)"
    return True, f"타이밍 통과(종가가 200일선 대비 {(last / ma200 - 1) * 100:+.1f}%, 50일선 대비 {(last / ma50 - 1) * 100:+.1f}%, 최근 5일 {r5 * 100:+.1f}%)"


def etf_ok(closes, dip=None):
    """ETF 눌림 규칙(미리 정함, 결과 보고 고치지 않음): 1년 고점 대비 -10% 이하(버핏 계좌는 -20%)이고, 5일 급락 중이 아닐 때만 산다."""
    dip = ETF_DIP if dip is None else dip
    if len(closes) < ETF_BARS + 1:
        return False, "대기: 시세 이력 부족"
    hi = max(closes[-ETF_BARS:])
    dd = closes[-1] / hi - 1
    r5 = closes[-1] / closes[-6] - 1
    if dd > -dip:
        return False, f"대기: 1년 고점 대비 {dd * 100:+.1f}% (아직 안 쌈, 기준 -{dip * 100:.0f}%)"
    if r5 <= CRASH5:
        return False, f"대기: 5일 급락 ({r5 * 100:+.1f}%)"
    return True, f"ETF 눌림 (1년 고점 대비 {dd * 100:+.1f}%)"


def gold_krw_ok(krw_closes, look=252):
    """금은 원화(KRX 금현물 대용) 가격의 12개월 수익률이 0을 넘을 때만 산다. 2005~2026 원화 시험(goldkrw)에서 연 12.6%, 낙폭 -26%로
    주식만(12.2%, -30%)보다 낫고, 금이 크게 오른 해 시작일에 92%가 켜져 있었다. 다만 2016년 이후 구간은 주식만보다 낮아(15.0 대 15.6)
    미리 정한 통과 조건은 못 채웠다. 사용자 허용으로 쓴다."""
    if len(krw_closes) <= look:
        return False, "원화 금값 자료 부족"
    r = krw_closes[-1] / krw_closes[-1 - look] - 1
    return r > 0, f"원화 금값 12개월 {r * 100:+.1f}% (0 초과여야 매수)"


def hedge_entry(t, closes, passed, krw=None):
    """방어자산 매수 판단 항목. 시험 통과 자산이거나 사용자가 허용한 자산만 판단하고, 나머지는 None(사지 않는다)."""
    if t not in passed and t not in HEDGE_OVERRIDE:
        return None
    ok, msg = gold_krw_ok(krw) if krw else hedge_ok(closes)
    if ok and t not in passed:
        msg += ", 과거 시험은 탈락(VOO 수익률 미달)이나 사용자 지시로 허용"
    return ok, msg


def hedge_ok(closes):
    """방어자산(금, 은) 매수 규칙(미리 정한 규칙, 결과 보고 고치지 않는다): 타이밍 규칙과 같은 추세 기준을 그대로 쓴다.
    200일선 위, 50일선 대비 과열 아님, 5거래일 급락 아님. 새 임계값을 만들지 않는다. 반환 (통과 여부, 사유)."""
    ok, why = timing_ok(closes)
    return ok, ("방어자산 추세 통과" if ok else why)


def bench_qty(ledger):
    """VOO 비교 수량. 시작일에 시드 전부를 계좌 매수와 같은 기준(체결가 = 시세 x (1+COST))으로 한 번 산 것으로 센다.
    예전 장부에 저장된 bench_qty는 수량에 (1-COST)를 곱한 다른 기준이라, 장부 파일은 안 고치고 시작 시드와 시작 가격에서 다시 센다."""
    p0 = ledger.get("bench_start_price")
    if p0 and ledger.get("start_cash"):
        return ledger["start_cash"] / (p0 * (1 + COST))
    return ledger["bench_qty"]


def bench_value(ledger, prices):
    """VOO 비교 평가액 = 수량 x 시세 + 받은 배당(재투자 없이 현금). 계좌 배당도 재투자 없이 현금이라 같은 기준이다."""
    return bench_qty(ledger) * prices[BENCH] + ledger.get("bench_div", 0.0)


def qty_before(ledger, t, d):
    """배당락일 d 전날 장 마감 때 들고 있던 수량(체결 기록에서 다시 센다)."""
    q = 0.0
    for tr in ledger["trades"]:
        if tr["ticker"] == t and tr["date"] < d:
            q += tr["qty"] if tr["side"] == "BUY" else -tr["qty"]
    return max(q, 0.0)


def apply_dividends(ledger, divs, fx=None):
    """Yahoo 시세 응답에 실제로 찍힌 배당만 반영한다(추정 없음). 시작일 이후 배당락, 같은 배당은 한 번만.
    세금은 안 뗀다(VOO 비교도 같은 기준). 원화 장부는 환율이 없으면 다음으로 미룬다.
    반환: 이번에 받은 건수."""
    done = ledger.setdefault("div_done", [])
    started, n = ledger["started"], 0
    krw_mode = ledger.get("cash_krw") is not None
    for d, amt in divs.get(BENCH, []):   # VOO 비교용: 시작일에 산 수량 기준
        key = f"BENCH|{d}"
        if d > started and key not in done:
            ledger["bench_div"] = ledger.get("bench_div", 0.0) + bench_qty(ledger) * amt
            done.append(key)
    for t, items in divs.items():
        for d, amt in items:
            key = f"{t}|{d}"
            if d <= started or key in done:
                continue
            q = qty_before(ledger, t, d)
            if q <= 0:
                continue   # 그날 안 들고 있었으면 아무 일 없다(나중에 사도 이 배당은 안 받는다)
            if krw_mode and not fx:
                continue
            total = q * amt
            ledger["cash"] += total
            if krw_mode:
                ledger["cash_basis_krw"] = ledger.get("cash_basis_krw", 0.0) + total * fx   # 받은 날 환율로 원화 기준 고정
            ledger.setdefault("dividends", []).append({"date": d, "ticker": t, "qty": q, "per_share": amt, "total": total, **({"fx": fx, "total_krw": total * fx} if krw_mode else {})})
            done.append(key)
            n += 1
    return n


def fees_paid(ledger):
    """체결 기록에서 낸 비용을 거꾸로 센다. 매수 체결가는 시세x(1+c), 매도는 시세x(1-c)라 비용은 (금액 x c/(1+c)), (금액 x c/(1-c)).
    반환: (달러, 원화). 원화는 체결 때 환율이 기록된 거래만 센다(없으면 0, 추정 안 함)."""
    usd = krw = 0.0
    for tr in ledger["trades"]:
        amt = tr["qty"] * tr["price"]
        fee = amt * COST / (1 + COST) if tr["side"] == "BUY" else amt * COST / (1 - COST)
        usd += fee
        if tr.get("fx"):
            krw += fee * tr["fx"]
    return usd, krw


def bench_fee(ledger):
    """VOO 비교용 시작 매수 비용(달러). 계좌 매수와 같은 기준."""
    return ledger["start_cash"] * COST / (1 + COST)


def _pay(ledger, spend, fx, krw_mode):
    """매수 대금 차감. 달러 예수금부터 쓰고 모자라면 원화를 그날 환율로 환전. 반환: 원화 원가."""
    if not krw_mode:
        ledger["cash"] -= spend
        return spend * fx if fx else 0.0
    u = min(spend, ledger["cash"])
    b = 0.0
    if u > 0:
        b = ledger.get("cash_basis_krw", 0.0) * (u / ledger["cash"])
        ledger["cash_basis_krw"] = ledger.get("cash_basis_krw", 0.0) - b
        ledger["cash"] -= u
    ledger["cash_krw"] -= (spend - u) * fx
    return b + (spend - u) * fx


def park_buy(ledger, prices, today, fx, strategy, eq, tk=BENCH, why=None, cap=None):
    """안 쓰는 현금(총자산의 PARK_RESERVE 초과분)을 tk(기본 VOO)에 둔다. 가격이나 환율을 모르면 안 한다."""
    krw_mode = ledger.get("cash_krw") is not None
    if tk not in prices or (krw_mode and not fx):
        return
    spend = cash_usd(ledger, fx) - eq * PARK_RESERVE
    if cap is not None:
        spend = min(spend, cap)
    if spend < max(1.0, eq * PARK_MIN):
        return
    px = prices[tk] * (1 + COST)
    qty = spend / px
    krw_cost = _pay(ledger, spend, fx, krw_mode)
    pos = ledger["positions"].setdefault(tk, {"qty": 0.0, "avg_cost": 0.0, "opened": today})
    pos["kind"] = "etf"
    pos["avg_cost"] = (pos["qty"] * pos["avg_cost"] + qty * px) / (pos["qty"] + qty)
    pos["qty"] += qty
    pos["park_qty"] = pos.get("park_qty", 0.0) + qty
    if fx:
        pos["cost_krw"] = pos.get("cost_krw", 0.0) + krw_cost
    ledger["trades"].append({"date": today, "ticker": tk, "side": "BUY", "qty": qty, "price": px,
                             "reason": why or f"현금 파킹: 쓰지 않는 현금을 {tk}에 둠 (현금은 총자산의 {PARK_RESERVE * 100:.0f}%만 남김)",
                             "strategy": strategy, **({"fx": fx, "krw": krw_cost} if fx else {})})


def park_sell(ledger, need, prices, today, fx, strategy, tk=BENCH, why=None):
    """종목 매수에 달러가 모자라면 파킹한 VOO(park_qty)만큼만 판다. 원가와 원화 기준은 판 비율만큼 덜어낸다."""
    pos = ledger["positions"].get(tk)
    if not pos or tk not in prices or need <= 0:
        return
    if ledger.get("cash_krw") is not None and not fx:
        return
    px = prices[tk] * (1 - COST)
    qty = min(pos.get("park_qty", 0.0), pos["qty"], need / px)
    if qty * px < 1:
        return
    proceeds, frac = qty * px, qty / pos["qty"]
    pnl = proceeds - qty * pos["avg_cost"]
    krw = {}
    ck = None
    if pos.get("cost_krw") is not None:
        ck = pos["cost_krw"] * frac
        pos["cost_krw"] -= ck
        krw = {"fx": fx, "krw": ck, "pnl_krw": ck * proceeds / (qty * pos["avg_cost"]) - ck} if fx else {}
    ledger["cash"] += proceeds
    if ledger.get("cash_krw") is not None:
        ledger["cash_basis_krw"] = ledger.get("cash_basis_krw", 0.0) + (ck * proceeds / (qty * pos["avg_cost"]) if ck is not None else proceeds * fx)
    pos["qty"] -= qty
    pos["park_qty"] = max(pos.get("park_qty", 0.0) - qty, 0.0)
    ledger["trades"].append({"date": today, "ticker": tk, "side": "SELL", "qty": qty, "price": px,
                             "reason": why or f"종목 매수 자금 마련: 파킹한 {tk} 일부 매도", "strategy": strategy,
                             "pnl_usd": pnl, "pnl_pct": px / pos["avg_cost"] - 1, **krw})
    if pos["qty"] < 1e-9:
        ledger["positions"].pop(tk, None)


def new_ledger(today, prices, fx=None):
    """fx가 있으면 시드는 1,000만원을 원화 예수금(cash_krw)으로 그대로 둔다. 환전은 매수/매도하는 날 그날 환율로만 한다.
    VOO 비교용만 시작일에 한 번 샀다고 치고 시작일 환율을 쓴다. fx가 없으면(테스트) 달러 시드."""
    cash = START_KRW / fx if fx else START_CASH
    q = cash / (prices[BENCH] * (1 + COST))   # 계좌 매수와 같은 기준: 체결가 = 시세 x (1+COST)
    return {"start_cash": cash, "start_krw": START_KRW if fx else None, "start_fx": fx, "cash": 0.0 if fx else cash,
            "cash_krw": float(START_KRW) if fx else None, "last_fx": fx, "started": today,
            "trades": [], "closed": [], "positions": {}, "plans": {}, "dropped": {}, "bench_qty": q,
            "bench_start_price": prices[BENCH]}


def rebase_bench(ledger, prices, today):
    """VOO 비교의 시작가를 계좌가 실제로 처음 거래할 수 있는 날의 가격으로 다시 잡는다.
    장부는 개장 전에 만들어져 전 거래일 종가로 시작가가 잡혔는데, 첫 거래일에 가격이 크게 움직이면 계좌는 시작부터 몇 퍼센트 앞서거나 뒤처진 채 출발한다(같은 시점에 못 사는 것을 비교하는 불공정).
    거래가 한 번도 없고 한 번도 매매 단계를 안 돈 장부만 다시 잡는다. 기록(history)은 비우고 이유를 남긴다."""
    if ledger["trades"] or ledger.get("last_step") is not None or ledger.get("bench_rebased") or BENCH not in prices:
        return False
    ledger["bench_start_price_created"] = ledger["bench_start_price"]
    ledger["bench_start_price"] = prices[BENCH]
    ledger["bench_qty"] = ledger["start_cash"] / (prices[BENCH] * (1 + COST))
    ledger["history"] = []
    ledger["bench_rebased"] = today
    return True


ETF_FAMILIES = (("QQQM", "QQQ"), ("SCHG", "VUG"), ("VOO", "VTI"))   # 거의 같은 지수를 따라가는 ETF 묶음. 묶음 안에서는 앞쪽 하나만 산다(중복 매수로 한쪽에 쏠리는 것 방지)


def dedupe_etf(etf, held):
    """같은 묶음의 ETF는 이미 보유한 것이 있으면 그것만, 없으면 앞쪽 하나만 매수 후보로 남긴다. 이미 가진 종목의 추가매수는 막지 않는다."""
    out = dict(etf)
    for fam in ETF_FAMILIES:
        have = [t for t in fam if t in held]
        keep = have[0] if have else next((t for t in fam if t in out), None)
        for t in fam:
            if t != keep and t in out and t not in held:
                out.pop(t)
    return out


def _days(a, b):
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def cash_usd(ledger, fx=None):
    """달러로 본 예수금. 원화 장부는 원화 예수금을 지금 환율로 본 값(환율을 모르면 마지막으로 실제 받은 환율)."""
    if ledger.get("cash_krw") is None:
        return ledger["cash"]
    f = fx or ledger.get("last_fx")
    return ledger["cash"] + (ledger["cash_krw"] / f if f else 0.0)   # 판 돈(달러) + 원화 예수금을 지금 환율로 본 값


def held_price(ledger, t, prices):
    """보유 종목 평가가: 이번에 받은 시세, 없으면 장부에 남아 있는 마지막으로 실제 받은 시세(last_price). 둘 다 없으면 None.
    가격이 없다고 0원으로 치지 않는다."""
    if t in prices:
        return prices[t], False
    lp = ledger["positions"][t].get("last_price")
    return (lp, True) if lp else (None, False)


def unpriced(ledger, prices):
    """이번 시세도 마지막 검증가도 없어서 평가할 수 없는 보유 종목."""
    return sorted(t for t in ledger["positions"] if held_price(ledger, t, prices)[0] is None)


def stamp_prices(ledger, prices, today):
    """이번에 실제로 받은 보유 종목 시세를 장부에 남긴다(다음에 시세를 못 받아도 가짜 0원이 되지 않게)."""
    for t, p in ledger["positions"].items():
        if t in prices:
            p["last_price"], p["last_price_date"] = prices[t], today


def equity(ledger, prices, fx=None):
    """총자산. 평가할 수 없는 보유 종목은 합계에서 빠지니, 쓰기 전에 unpriced()가 비었는지 확인해야 한다."""
    tot = cash_usd(ledger, fx)
    for t, p in ledger["positions"].items():
        px = held_price(ledger, t, prices)[0]
        if px is not None:
            tot += p["qty"] * px
    return tot


def new_today(ledger, today):
    """오늘 종목, ETF를 새로 산 건수. 파킹, 비상금, 분할 투입 거래는 세지 않는다."""
    skip = ("현금 파킹", "비상금", "분할 투입")
    return sum(1 for t in ledger["trades"] if t["date"] == today and t["side"] == "BUY" and not str(t.get("reason", "")).startswith(skip))


def step(ledger, picks, prices, today, strategy="S2", allow=None, note="", fx=None, etf=None, max_new=None, notes=None, park=False, buys_only=False, n_max=N_MAX, extra_ok=None, hard_cap=None, add_dd=STOP_ADD_DD, sell_only_forced=False):
    """하루치 판단. buys_only면 장중 재확인용: 매도 판정(탈락 일수)과 파킹은 건너뛰고 오늘 남은 신규 매수 자리만 본다. prices에 없는 종목은 건드리지 않는다(가격을 모르면 사지도 팔지도 않는다)."""
    picks = [t for t in picks if t in prices and t not in (ledger.get("force_sell") or {})]   # 강제 정리 대상은 같은 날 다시 사지 않는다
    krw_mode = ledger.get("cash_krw") is not None
    if krw_mode and not fx:
        return ledger   # 환율을 모르면 환전을 못 하니 매매 안 한다
    if fx:
        ledger["last_fx"] = fx
    for t in (list(ledger["positions"]) if not buys_only else []):
        if t not in prices:
            continue
        if ledger["positions"][t].get("kind") == "etf":
            continue   # ETF는 선정 탈락으로 안 판다(장기 보유)
        if t in picks and t not in (ledger.get("force_sell") or {}):
            ledger["dropped"][t] = 0
            continue
        ledger["dropped"][t] = ledger["dropped"].get(t, 0) + 1
        forced = (ledger.get("force_sell") or {}).get(t)
        if forced or (ledger["dropped"][t] >= DROP_SELL and not sell_only_forced):   # 버핏 계좌는 선정에서 빠졌다고 안 판다. 사업이 나빠졌을 때만
            pos = ledger["positions"].pop(t)
            px = prices[t] * (1 - COST)
            proceeds = pos["qty"] * px
            if krw_mode:
                ledger["cash"] += proceeds   # 판 돈은 환전 안 하고 달러 예수금으로 둔다
                cu = pos["qty"] * pos["avg_cost"]
                ledger["cash_basis_krw"] = ledger.get("cash_basis_krw", 0.0) + (pos["cost_krw"] * proceeds / cu if pos.get("cost_krw") is not None and cu else proceeds * fx)   # 산 날 환율 기준 원화가치
            else:
                ledger["cash"] += proceeds
            pnl = proceeds - pos["qty"] * pos["avg_cost"]
            krw = {}
            if fx and pos.get("cost_krw") is not None:
                bk = pos["cost_krw"] * proceeds / (pos["qty"] * pos["avg_cost"])   # 산 날 환율 기준이라 환율 손익은 안 잡힌다
                krw = {"fx": fx, "krw": bk, "pnl_krw": bk - pos["cost_krw"]}
            ledger["closed"].append({"ticker": t, "pnl_usd": pnl, "pnl_pct": px / pos["avg_cost"] - 1,
                                     "days": _days(pos["opened"], today), "closed": today,
                                     **({"pnl_krw": krw["pnl_krw"]} if krw else {})})
            ledger["trades"].append({"date": today, "ticker": t, "side": "SELL", "qty": pos["qty"], "price": px,
                                     "reason": forced or f"엔진 선정에서 {DROP_SELL}거래일 연속 탈락해서 매도", "strategy": strategy,
                                     "pnl_usd": pnl, "pnl_pct": px / pos["avg_cost"] - 1, **krw})
            ledger["plans"].pop(t, None)
            ledger["dropped"].pop(t, None)
    eq = equity(ledger, prices, fx)
    ledger["n_max"] = n_max   # 계좌마다 목표 종목 수가 달라서 장부에 같이 적는다(요약의 채운 비율 계산용)
    target = eq / n_max
    waiting = ledger.setdefault("waiting", {})
    etf_given = etf is not None   # 파킹 규칙이 VOO 가격 판단을 쓸지(운영) 옛 동작으로 갈지(테스트) 가른다
    etf = dedupe_etf(etf or {}, set(ledger["positions"]))
    order = [t for t in picks if t not in etf] + [t for t in etf if t in prices]
    n_new = new_today(ledger, today)   # 오늘 이미 새로 산 건수(장중에 여러 번 확인해도 하루 한도는 그대로)
    for t in order:
        is_etf = t in etf
        if max_new is not None and n_new >= max_new:
            break
        if is_etf:
            if t not in ledger["positions"]:   # 첫 매수는 눌렸을 때만, 추가매수는 아래 분할 규칙
                ok, wmsg = etf[t]
                if not ok:
                    waiting[t] = wmsg
                    continue
                waiting.pop(t, None)
        elif allow is not None:   # 타이밍 계좌: 확실한 타이밍일 때만 매수
            ok, wmsg = allow.get(t, (False, "대기: 시세 이력 부족"))
            if not ok:
                waiting[t] = wmsg
                continue
            waiting.pop(t, None)
        if not is_etf and t not in ledger["positions"] and sum(1 for k, q in ledger["positions"].items() if q.get("kind") != "etf" and k not in (BENCH, PARK_CASH)) >= min(MAX_HOLD, hard_cap if (hard_cap and t in (extra_ok or ())) else n_max):
            waiting[t] = f"대기: 개별 종목 보유 {min(MAX_HOLD, n_max)}개 상한" + (f" (만점 후보만 {hard_cap}개까지)" if hard_cap else "")
            continue
        plan = ledger["plans"].setdefault(t, {"done": 0, "last": None})
        pos = ledger["positions"].get(t)
        px_now = prices[t]
        tgt = eq * HEDGE_CAP if t in HEDGES else target   # 금 목표는 백테스트(goldkrw)와 같은 총자산의 15%
        if pos is None:
            spend, why = tgt * FIRST_FRAC, f"첫 매수 (목표의 {FIRST_FRAC * 100:.0f}%)"
        else:
            if plan["done"] >= MAX_BUYS or (plan["last"] and _days(plan["last"], today) < GAP_DAYS):
                continue
            chg = px_now / pos["avg_cost"] - 1
            remaining = tgt - pos["qty"] * pos["avg_cost"]
            if (add_dd is not None and chg <= -add_dd) or remaining < tgt * 0.05:
                continue
            if chg <= -DIP:
                why = f"하락 추가매수 (평단 대비 {chg * 100:+.1f}%)"
            elif chg >= RISE and not is_etf:   # ETF는 싸졌을 때만 더 산다
                why = f"상승 확인 추가매수 (평단 대비 {chg * 100:+.1f}%)"
            else:
                continue
            spend = min(max(tgt * FIRST_FRAC, remaining * ADD_FRAC), remaining)
        if park and spend > cash_usd(ledger, fx):
            park_sell(ledger, spend - cash_usd(ledger, fx), prices, today, fx, strategy, tk=PARK_CASH)   # 단기 국채 파킹분부터 팔아 자금 마련
            if t != BENCH and spend > cash_usd(ledger, fx):
                park_sell(ledger, spend - cash_usd(ledger, fx), prices, today, fx, strategy)   # 모자라면 파킹한 VOO
        spend = min(spend, cash_usd(ledger, fx))
        if t in HEDGES:   # 방어자산은 합계 한도(원가 기준)를 넘기지 않는다
            used = sum(q["qty"] * q["avg_cost"] for k, q in ledger["positions"].items() if k in HEDGES)
            room = eq * HEDGE_CAP - used
            if room < 1:
                waiting[t] = f"대기: 방어자산 한도 (총자산의 {HEDGE_CAP * 100:.0f}%)"
                continue
            spend = min(spend, room)
        if spend < 1:
            continue
        px = px_now * (1 + COST)
        qty = spend / px
        pos = ledger["positions"].setdefault(t, {"qty": 0.0, "avg_cost": 0.0, "opened": today})
        if is_etf:
            pos["kind"] = "etf"
        pos["avg_cost"] = (pos["qty"] * pos["avg_cost"] + qty * px) / (pos["qty"] + qty)
        pos["qty"] += qty
        krw_cost = spend * fx if fx else 0.0
        if krw_mode:
            u = min(spend, ledger["cash"])   # 달러 예수금부터 쓰고, 모자라면 원화를 그날 환율로 환전
            if u > 0:
                b = ledger.get("cash_basis_krw", 0.0) * (u / ledger["cash"])
                ledger["cash_basis_krw"] = ledger.get("cash_basis_krw", 0.0) - b
                ledger["cash"] -= u
            else:
                b = 0.0
            ledger["cash_krw"] -= (spend - u) * fx
            krw_cost = b + (spend - u) * fx
        else:
            ledger["cash"] -= spend
        if fx:
            pos["cost_krw"] = pos.get("cost_krw", 0.0) + krw_cost
        plan["done"] += 1
        n_new += 1
        plan["last"] = today
        ledger["trades"].append({"date": today, "ticker": t, "side": "BUY", "qty": qty, "price": px,
                                 "reason": f"{plan['done']}회차, {why}" + (f", {(notes or {}).get(t, note)}" if (notes or {}).get(t, note) else "")
                                 + (f", {etf[t][1]}" if is_etf and etf[t][0] and plan["done"] == 1 else ""), "strategy": strategy,
                                 **({"fx": fx, "krw": krw_cost} if fx else {})})
    if buys_only:
        return ledger
    if park is True and PARK_CASH in prices:   # 비상금(단기 국채 ETF)은 버핏 계좌만(park=True). 총자산의 DRY_POWDER까지
        eq = equity(ledger, prices, fx)
        held = ledger["positions"].get(PARK_CASH)
        have = held["qty"] * prices.get(PARK_CASH, 0.0) if held else 0.0
        park_buy(ledger, prices, today, fx, strategy, eq, tk=PARK_CASH, cap=eq * DRY_POWDER - have,
                 why=f"비상금: 싸 보이는 종목이 나왔을 때 쓸 실탄을 단기 국채 ETF {PARK_CASH}에 둠 (총자산의 {DRY_POWDER * 100:.0f}%까지, 사용자 지시, 과거 시험 전)")
    if park == "cash" or (park and not PARK_VOO):   # 쉬는 현금은 현금으로 둔다. 이미 파킹한 VOO는 현금으로 돌려놓고 새로 파킹하지 않는다(VOO는 눌림 규칙으로만 산다)
        park_sell(ledger, float("inf"), prices, today, fx, strategy, why="이유 없는 VOO 적립은 안 한다(사용자 지시): 파킹한 VOO를 현금으로 되돌림")
    elif park:
        ledger["park_days"] = ledger.get("park_days", 0) + 1   # 매매 단계를 돈 날 수(하루 한 번)
        eq = equity(ledger, prices, fx)
        cap_val = min(1.0, PARK_DAILY * ledger["park_days"]) * eq   # 오늘까지 VOO 파킹 한도
        vp = ledger["positions"].get(BENCH)
        park_val = vp.get("park_qty", 0.0) * prices.get(BENCH, 0.0) if vp else 0.0
        if park_val > cap_val + eq * PARK_MIN:   # 한도를 넘게 담긴 부분은 현금으로 돌려놓는다
            park_sell(ledger, park_val - cap_val, prices, today, fx, strategy,
                      why=f"분할 투입: VOO 파킹은 하루 {PARK_DAILY * 100:.0f}%씩만 늘림, 한도 초과분을 현금으로 되돌림")
        else:
            park_buy(ledger, prices, today, fx, strategy, eq, cap=cap_val - park_val,
                     why=f"현금 파킹: 쓰지 않는 현금 중 오늘 한도({PARK_DAILY * 100:.0f}%씩 분할 투입)만큼 {BENCH}에 둠")
    return ledger


def activity_feed(ledger, limit=100):
    """거래 내역 한 목록: 매수, 매도, 배당 입금을 날짜 최신순으로. 금액은 장부 값 그대로(수수료 제외, 부호는 내 현금 기준). 잔액은 원화와 달러가 섞여 있어 넣지 않는다."""
    rows = []
    for i, t in enumerate(ledger.get("trades", [])):
        amt = t["qty"] * t["price"]
        sign = -1 if t["side"] == "BUY" else 1
        rows.append({"date": t["date"], "kind": "매수" if t["side"] == "BUY" else "매도", "ticker": t["ticker"], "qty": t["qty"], "price": t["price"],
                     "usd": sign * amt, "krw": (sign * t["krw"]) if t.get("krw") is not None else None, "fx": t.get("fx"), "fee_usd": amt * COST, "_o": (t["date"], 1, i)})
    for i, d in enumerate(ledger.get("dividends", [])):
        rows.append({"date": d["date"], "kind": "배당", "ticker": d["ticker"], "qty": d["qty"], "price": d["per_share"],
                     "usd": d["total"], "krw": d.get("total_krw"), "fx": d.get("fx"), "fee_usd": 0.0, "_o": (d["date"], 0, i)})
    rows.sort(key=lambda r: r["_o"], reverse=True)
    for r in rows:
        r.pop("_o")
    return rows[:limit]


def summary(ledger, prices, today, fx_now=None):
    fxe = fx_now or ledger.get("last_fx")
    pos = []
    stale, missing = [], unpriced(ledger, prices)
    for t, p in sorted(ledger["positions"].items()):
        px, is_stale = held_price(ledger, t, prices)
        if px is None:
            continue   # 평가가가 전혀 없으면 목록에서 빼되 아래 valuation_complete=False와 unpriced로 드러낸다
        if is_stale:
            stale.append(t)
        val = p["qty"] * px
        cost = p["qty"] * p["avg_cost"]
        pos.append({"ticker": t, "qty": p["qty"], "avg_cost": p["avg_cost"], "price": px, "value": val,
                    **({"stale": True, "price_date": p.get("last_price_date")} if is_stale else {}),
                    **({"park_qty": p["park_qty"]} if p.get("park_qty") else {}),   # 현금 파킹으로 둔 VOO 수량(UI 구분 표시용)
                    "pnl_usd": val - cost, "pnl_pct": val / cost - 1 if cost else None,
                    "tranches": f"{ledger['plans'].get(t, {}).get('done', 0)}회",
                    "fill_pct": cost / (equity(ledger, prices, fxe) / ledger.get("n_max", N_MAX))})
        if fx_now and p.get("cost_krw") is not None and cost:   # 산 날 환율 기준: 원화 원가에 주가 등락률만 곱한다
            vk = p["cost_krw"] * val / cost
            pos[-1].update({"value_krw": vk, "cost_krw": p["cost_krw"], "pnl_krw": vk - p["cost_krw"],
                            "pnl_pct_krw": vk / p["cost_krw"] - 1 if p["cost_krw"] else None})
    eq = equity(ledger, prices, fxe)
    bench_eq = bench_value(ledger, prices)
    closed = ledger["closed"]
    wins = [c for c in closed if c.get("pnl_krw", c["pnl_usd"]) > 0]
    out = {"date": today, "valuation_complete": not missing, "unpriced": missing, "stale_prices": stale,
            "start_cash": ledger["start_cash"], "cash": cash_usd(ledger, fxe), "equity": eq,
            "pnl_usd": eq - ledger["start_cash"], "return_pct": eq / ledger["start_cash"] - 1,
            "bench": BENCH, "bench_equity": bench_eq, "bench_qty": bench_qty(ledger), "bench_start_price": ledger.get("bench_start_price"), "bench_price": prices.get(BENCH), "bench_return_pct": bench_eq / ledger["start_cash"] - 1,
            "excess_pct": eq / ledger["start_cash"] - bench_eq / ledger["start_cash"],
            "positions": pos, "closed_trades": len(closed),
            "win_rate": (len(wins) / len(closed)) if closed else None,
            "realized_pnl_usd": sum(c["pnl_usd"] for c in closed),
            "recent_trades": ledger["trades"][-20:], "history": ledger.get("history", []),
            "position_history": ledger.get("position_history", {}),
            "dividends": ledger.get("dividends", [])[-50:],   # 배당 일지(최근 50건). 달러와 받은 날 환율 기준 원화
            "activity": activity_feed(ledger),   # 토스식 거래 내역(매수, 매도, 배당 입금). 최신순
            "dividend_total_usd": sum(d["total"] for d in ledger.get("dividends", [])),
            "dividend_total_krw": sum(d.get("total_krw", 0) for d in ledger.get("dividends", [])),
            "waiting": [{"ticker": k, "reason": v} for k, v in sorted(ledger.get("waiting", {}).items())]}
    fu, fk = fees_paid(ledger)
    bf = bench_fee(ledger)
    sc = ledger["start_cash"]
    out.update({"fees_usd": fu, "bench_fee_usd": bf,   # 수수료 제외 비교: 낸 비용을 양쪽에 다시 더해서 본다
                "return_gross_pct": (eq + fu) / sc - 1, "bench_return_gross_pct": (bench_eq + bf) / sc - 1,
                "excess_gross_pct": ((eq + fu) - (bench_eq + bf)) / sc})
    sk = ledger.get("start_krw")
    if fx_now and sk:   # 원화 기준: 시드는 1,000만원. 보유 주식은 지금 환율, 판 돈(달러 예수금)은 판 날 환율로 고정해서 센다
        stocks_krw = sum(p.get("value_krw", p["value"] * fx_now) for p in pos)
        bench_krw = bench_eq * (ledger.get("start_fx") or fx_now)   # VOO도 시작일 환율로 고정
        usd_krw = ledger.get("cash_basis_krw", 0.0)
        cash_k = ledger.get("cash_krw") or 0.0
        tot = cash_k + usd_krw + stocks_krw
        out.update({"start_krw": sk, "fx_now": fx_now, "equity_krw": tot, "cash_krw": cash_k + usd_krw,
                    "cash_krw_only": ledger.get("cash_krw"), "cash_usd_only": ledger["cash"], "cash_usd_krw": usd_krw,
                    "total_assets_krw": tot, "pnl_krw": tot - sk, "return_krw_pct": tot / sk - 1,
                    "bench_equity_krw": bench_krw, "bench_return_krw_pct": bench_krw / sk - 1,
                    "excess_krw_pct": (tot - bench_krw) / sk,
                    "realized_pnl_krw": sum(c.get("pnl_krw", 0.0) for c in closed)})
        bfk = bf * (ledger.get("start_fx") or fx_now)
        out.update({"fees_krw": fk, "bench_fee_krw": bfk,
                    "excess_krw_gross_pct": ((tot + fk) - (bench_krw + bfk)) / sk,
                    "return_krw_gross_pct": (tot + fk) / sk - 1, "bench_return_krw_gross_pct": (bench_krw + bfk) / sk - 1})
    return out


MILESTONE_STEP = 0.05   # 수익률이 5% 단위 새 구간에 처음 들어가면 알림
DAY_MARKS = (30, 90, 180, 365)


def alert_texts(ledger, new_trades, s):
    """울릴 알림 문장. 새 매수/매도, 수익률 새 5% 구간 돌파, 운영 30/90/180/365일 도달. 전부 장부 숫자로만 쓴다."""
    out = []
    for t in new_trades:
        side = "매수" if t["side"] == "BUY" else "매도"
        out.append(f"[모의투자 {side}] {t['ticker']} {t['qty']:.3f}주 @ ${t['price']:,.2f}\n사유: {t['reason']}\n(가상 거래, 진짜 주문 아님)")
    ret = s.get("return_krw_pct", s["return_pct"])
    step_no = int(ret // MILESTONE_STEP)
    if step_no > ledger.get("milestone", 0):
        ledger["milestone"] = step_no
        out.append(f"[모의투자 체급 상승] 누적 {ret * 100:+.2f}% (VOO {s.get('bench_return_krw_pct', s['bench_return_pct']) * 100:+.2f}%), 총자산 ${s['equity']:,.0f}")
    days = _days(ledger["started"], s["date"])
    done = ledger.setdefault("day_marks", [])
    for m in DAY_MARKS:
        if days >= m and m not in done:
            done.append(m)
            wr = "아직 없음" if s["win_rate"] is None else f"{s['win_rate'] * 100:.0f}%"
            out.append(f"[모의투자 {m}일 성적] 내 {s['return_pct'] * 100:+.2f}% vs VOO {s['bench_return_pct'] * 100:+.2f}%, 청산 {s['closed_trades']}건 승률 {wr}")
    return out


KEEP_INTRADAY_DAYS = 7


def add_history(hist, now_iso, eq, bench_eq, eq_krw=None, bench_krw=None, *, bench_price=None, bench_qty=None, bench_div=None):
    """시각(ts)별 점을 쌓는다. 7일 지난 날은 그날 마지막 점 하나만 남긴다."""
    hist = [dict(h, ts=h.get("ts") or h["date"] + "T00:00Z") for h in hist]   # 예전 기록(ts 없음) 호환
    hist = [h for h in hist if h["ts"] != now_iso]
    pt = {"ts": now_iso, "date": now_iso[:10], "equity": eq, "bench_equity": bench_eq}
    if _positive_quote(bench_price):
        pt["bench_price"] = bench_price
    if _positive_quote(bench_qty):
        pt["bench_qty"] = bench_qty
    if isinstance(bench_div, (int, float)) and math.isfinite(bench_div) and bench_div >= 0:
        pt["bench_div"] = bench_div
    if eq_krw is not None:
        pt["equity_krw"], pt["bench_equity_krw"] = eq_krw, bench_krw
    hist.append(pt)
    cut = (date.fromisoformat(now_iso[:10]).toordinal() - KEEP_INTRADAY_DAYS)
    last_of = {}
    for h in hist:
        last_of[h["date"]] = h["ts"]
    return [h for h in hist if date.fromisoformat(h["date"]).toordinal() > cut or last_of[h["date"]] == h["ts"]]


def _positive_quote(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def record_position_history(existing, positions, prices, now_iso, seed=None):
    """Persist actual paired evaluation quotes, independent of browser visits and account valuation completeness."""
    existing = existing if isinstance(existing, dict) else {}
    seed = seed if isinstance(seed, dict) else {}
    now = datetime.fromisoformat(now_iso.replace("Z", "+00:00"))
    if now.tzinfo is None:
        raise ValueError("price history timestamp must include a timezone")
    now = now.astimezone(timezone.utc)
    targets = set(existing) | set(positions) | {BENCH}
    out = {}
    for ticker in sorted(targets):
        by_time = {}
        # Existing persisted records take precedence over recovery seeds at the same timestamp.
        for rows in (seed.get(ticker, []), existing.get(ticker, [])):
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict) or not _positive_quote(row.get("price")) or not _positive_quote(row.get("bench_price")):
                    continue
                try:
                    stamp = datetime.fromisoformat(row["ts"].replace("Z", "+00:00"))
                    if stamp.tzinfo is None or stamp > now:
                        continue
                    stamp = stamp.astimezone(timezone.utc)
                except (KeyError, TypeError, ValueError, AttributeError):
                    continue
                ts = stamp.strftime("%Y-%m-%dT%H:%MZ")
                by_time[ts] = {"ts": ts, "price": row["price"], "bench_price": row["bench_price"]}
        # Do not turn a held fallback price into a fresh quote or keep collecting sold positions.
        if (ticker in positions or ticker == BENCH) and _positive_quote(prices.get(ticker)) and _positive_quote(prices.get(BENCH)):
            by_time[now.strftime("%Y-%m-%dT%H:%MZ")] = {
                "ts": now.strftime("%Y-%m-%dT%H:%MZ"), "price": prices[ticker], "bench_price": prices[BENCH]}
        rows = sorted(by_time.values(), key=lambda row: row["ts"])
        if rows:
            last_of_day = {row["ts"][:10]: row["ts"] for row in rows}
            cutoff = now.date().toordinal() - KEEP_INTRADAY_DAYS
            first = rows[0]["ts"]   # The fixed comparison baseline must survive compaction.
            out[ticker] = [row for row in rows if row["ts"] == first or
                           date.fromisoformat(row["ts"][:10]).toordinal() > cutoff or
                           last_of_day[row["ts"][:10]] == row["ts"]]
    return out


def load_position_history_seed(path):
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as ex:
        print(f"[paper] price history recovery seed unavailable: {type(ex).__name__}")
        return {}
    return payload.get("position_history", {}) if isinstance(payload, dict) and payload.get("version") == 1 else {}


def fx_krw(opener=None, now=None):
    """원달러 기준 환율: 한국시간 오전 9시(00:00 UTC) 시각의 야후 1시간봉 시가를 하루 종일 쓴다.
    아직 오늘 9시 전이면 전날 9시 값. 주말 등으로 그 봉이 없으면 그 이전 가장 가까운 봉. 못 받으면 None(추정 안 함).
    반환: (환율, 기준 봉 시각 ISO) 또는 (None, None)."""
    import urllib.request
    op = opener or urllib.request.urlopen
    now = now or datetime.now(timezone.utc)
    try:
        req = urllib.request.Request("https://query1.finance.yahoo.com/v8/finance/chart/KRW=X?range=5d&interval=1h",
                                     headers={"User-Agent": "Mozilla/5.0"})
        with op(req, timeout=30) as r:
            res = json.loads(r.read().decode("utf-8"))["chart"]["result"][0]
        ts, opens = res["timestamp"], res["indicators"]["quote"][0]["open"]
        ref = now.replace(hour=0, minute=0, second=0, microsecond=0)   # 오늘 09:00 KST
        best = None
        for t, o in zip(ts, opens):
            if o is None or o <= 0:
                continue
            if t <= ref.timestamp() and (best is None or t > best[0]):
                best = (t, float(o))
        if best is None:
            return None, None
        return best[1], datetime.fromtimestamp(best[0], tz=timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    except Exception as ex:
        print(f"[paper] 환율 실패 {type(ex).__name__} (원화 표시 없음)")
        return None, None


def pin_text(s, url=None, label=None):
    k = s.get("equity_krw")
    ret = s.get("return_krw_pct", s["return_pct"])
    arrow = "상승" if ret > 0 else "하락" if ret < 0 else "보합"
    head = f"MoatRadar 모의투자{' / ' + label + ' 계좌' if label else ''} (가상, 진짜 주문 아님)"
    if k:
        return (f"{head}\n총자산 {k:,.0f}원 {arrow} {ret * 100:+.2f}%\n손익 {s['pnl_krw']:+,.0f}원, VOO {s['bench_return_krw_pct'] * 100:+.2f}%, 보유 {len(s['positions'])}종목\n"
                f"예수금 {s['cash_krw']:,.0f}원 (환율 {s['fx_now']:,.2f})\n갱신 {s.get('updated', s['date'])}")
    return (f"{head}\n총자산 ${s['equity']:,.2f} {arrow} {s['return_pct'] * 100:+.2f}%\n"
            f"손익 ${s['pnl_usd']:+,.2f}, VOO {s['bench_return_pct'] * 100:+.2f}%, 보유 {len(s['positions'])}종목\n갱신 {s.get('updated', s['date'])}")


ACCOUNTS = [("기본", "ledger.json", "summary.json", "base"), ("타이밍", "ledger_timing.json", "summary_timing.json", "timing"),
            ("버핏", "ledger_buffett.json", "summary_buffett.json", "buffett")]
BUFFETT_NOTE = "버핏식 선정(점수표 통과, FCF 수익률 6% 이상), 가격 추세는 안 보고 삼(버핏식), 8종목 집중"
TIMING_NOTE = "엔진 S2 선정 + 타이밍 통과(200일선 위, 과열 아님, 5일 급락 아님)"


def ledger_matches_seed(ledger, fx=None):
    """시드 호환 판정. 원화 시드가 적힌 장부는 환율 유무와 상관없이 그 값으로 판단한다(환율 장애 때 정상 장부를 보관하지 않게).
    원화 시드가 없는 옛 달러 장부는 환율이 있으면 옛 동작대로 호환 불가(보관 후 원화 장부로 새로 시작), 없으면 달러 시드로 비교한다."""
    if ledger.get("start_krw") is not None:
        return ledger["start_krw"] == START_KRW
    if fx:
        return False
    return abs(ledger.get("start_cash", 0) - START_CASH) < 1e-6


def load_or_new(lp, prices, today, fx=None):
    """장부를 읽는다. 시드 기준(1,000만원)이 다르면 옛 장부는 보관 파일로 옮기고 새로 시작한다. 환율이 없으면 새 장부는 만들지 않는다(None)."""
    if lp.exists():
        old = json.loads(lp.read_text(encoding="utf-8"))
        if ledger_matches_seed(old, fx):
            return old
        lp.with_name(f"{lp.stem}_archive_{today}.json").write_text(json.dumps(old, ensure_ascii=False, indent=1), encoding="utf-8")
    if fx is None and not os.environ.get("PAPER_ALLOW_USD_SEED"):
        return None
    return new_ledger(today, prices, fx)


# 한글 표기는 확실한 것만. 없으면 티커 그대로 쓴다(없는 이름을 지어내지 않는다).
TICKER_KO = {"RSP": "S&P500 동일가중 ETF", "VTV": "미국 대형 가치 ETF", "QUAL": "미국 대형 우량(퀄리티) ETF", "VYM": "고배당 ETF(뱅가드)", "DGRO": "배당성장 ETF(아이셰어즈)", "IJH": "미국 중형주 ETF(S&P 400)", "IJR": "미국 소형주 ETF(S&P 600)", "VOO": "뱅가드 S&P500 ETF", "QQQ": "나스닥100 ETF", "QQQM": "나스닥100 ETF(저렴한 판)", "VTI": "미국 전체시장 ETF", "SCHG": "미국 대형 성장 ETF", "VUG": "미국 대형 성장 ETF(뱅가드)", "VIG": "배당성장 ETF(뱅가드)", "SCHD": "배당성장 ETF", "BRK-B": "버크셔 해서웨이", "GLD": "금 ETF", "SGOV": "단기 국채 ETF", "SLV": "은 ETF",
             "NVDA": "엔비디아", "GOOG": "알파벳", "GOOGL": "알파벳", "AAPL": "애플", "ADBE": "어도비", "HUM": "휴매나", "CTAS": "신타스",
             "TSCO": "트랙터 서플라이", "PYPL": "페이팔", "LDOS": "레이도스", "MSFT": "마이크로소프트", "AMZN": "아마존", "META": "메타", "KO": "코카콜라"}


def tlabel(t):
    return f"{TICKER_KO[t]}({t})" if t in TICKER_KO else t


def _bar(pct, up="\U0001F7E5", down="\U0001F7E6", width=10):
    """게이지 막대. 변화율 절대값 100퍼센트에서 가득 참(notify.bar와 같은 모양, 색만 한국식)."""
    n = min(width, int(round(abs(pct) * width)))
    return (up if pct >= 0 else down) * n + "\u2B1C" * (width - n)


def _safe_comment(comment, facts):
    """AI 한 줄 해설. 이미 계산된 사실만 풀어주고, 실패하거나 예외가 나면 해설 없이 간다. 매수 이유 자체에는 안 쓴다."""
    try:
        return comment(facts)
    except Exception as ex:
        print(f"[paper] 해설 실패 {type(ex).__name__} (해설 없이 보냄)")
        return None


def _fallback_total(gap, n):
    """재미나이가 실패해도 한 줄은 나간다. 이미 계산된 부호와 건수로만 말하고 새 숫자는 안 만든다."""
    if gap is None:
        return "격차 숫자가 아직 없다 게이야, 기다려라"
    if gap > 0:
        return "VOO 이기는 중이다 게이야, 근데 초반 며칠 차이는 운빨이다"
    if gap < 0:
        return "VOO한테 지는 중이다 게이야, 몇 주는 원래 이러니 숫자만 봐라"
    return "VOO랑 똑같다 게이야, 아직 이긴 것도 진 것도 아니다"


def _fallback_trade(side, pnl_pct=None):
    if side == "BUY":
        return "규칙 통과해서 산 거다 게이야, 기분매매 아니다"
    if pnl_pct is not None and pnl_pct > 0:
        return "먹고 나왔다 게이야, 운일 수도 있으니 까불지 마라"
    return "규칙대로 손절했다 게이야, 미련 버려라"


def _why_line(t):
    """거래마다 왜 샀는지, 왜 팔았는지 한 줄. 장부 사유에 적힌 규칙 이름과 숫자만 옮기고 새 숫자는 안 만든다. AI가 죽어도 항상 나간다."""
    import re
    rs, tk = str(t.get("reason", "")), t.get("ticker", "")
    if rs.startswith("비상금"):
        return "싸게 나올 때 쓸 실탄 쟁이는 거다 게이야, 종목 산 거 아니다"
    if rs.startswith("현금 파킹") or rs.startswith("분할 투입"):
        return "놀고 있는 현금 잠깐 맡겨둔 거다 게이야, 종목 산 거 아니다"
    if rs.startswith("이유 없는") or rs.startswith("종목 매수 자금"):
        return "임시로 맡겨둔 걸 현금으로 빼는 거다 게이야, 손익 아니다"
    if "연속 탈락" in rs:
        return "엔진 후보에서 계속 빠져서 정리했다 게이야, 감정 없다"
    if t.get("side") == "SELL":
        return "규칙이 팔라 해서 팔았다 게이야"
    m = re.search(r"\b(S\d)\b", rs)
    rule = m.group(1) if m else None
    nums = []
    for k in ("FCF 수익률", "ROIC"):
        mm = re.search(k + r" (-?[\d.,]+%)", rs)
        if mm:
            nums.append(f"{k} {mm.group(1)}")
    tail = (", " + " / ".join(nums)) if nums else ""
    if "하락 추가매수" in rs:
        mm = re.search(r"평단 대비 ([+-][\d.]+%)", rs)
        return f"평단보다 싸져서 규칙대로 더 담았다 게이야" + (f", 평단 대비 {mm.group(1)}" if mm else "")
    if "상승 확인 추가매수" in rs:
        mm = re.search(r"평단 대비 ([+-][\d.]+%)", rs)
        return f"올라서 맞았다 확인되니 더 담았다 게이야" + (f", 평단 대비 {mm.group(1)}" if mm else "")
    first = "첫 매수 " if "첫 매수" in rs else ""
    return f"{first}{rule + ' ' if rule else ''}규칙 통과해서 산 거다 게이야{tail}"


def _man(krw):
    return f"{krw / 10000:,.1f}만원"


def _pretty_reason(reason):
    """긴 매수 이유 한 줄을 단계, 규칙, 재무, 타이밍 줄로 나눈다. 글자는 하나도 안 바꾸고 나눠 담기만 한다(못 나누면 원문 그대로)."""
    import re
    main, tm = str(reason), None
    if " + 타이밍 통과(" in main:
        main, tm = main.split(" + 타이밍 통과(", 1)
        tm = tm.rstrip(")")
    head, rule, fin = [], [], []
    for seg in [x.strip() for x in main.split(", ") if x.strip()]:
        if ": " in seg and not seg.startswith(("ROIC", "FCF", "부채", "3년", "근거")):
            r, seg = seg.split(": ", 1)
            rule.append(r)
        if any(k in seg for k in ("ROIC", "FCF 수익률", "부채비율", "매출", "근거 충족")):
            fin.append(seg)
        elif re.match(r"^\d+회차", seg) or seg.startswith(("첫 매수", "하락 추가매수", "상승 확인 추가매수")):
            head.append(seg)
        else:
            rule.append(seg)
    if not head and not fin and not tm:
        return [str(reason)]   # 단순한 사유(비상금, 파킹 등)는 원문 그대로
    out = []
    if head:
        out.append("단계: " + ", ".join(head))
    if rule:
        out.append("규칙: " + " / ".join(rule))
    if fin:
        out.append("재무: " + " \u00b7 ".join(fin))
    if tm:
        out.append("타이밍: " + tm.replace("종가가 ", "").replace(", ", " \u00b7 "))
    return out or [str(reason)]


_SHORT = (("ROIC ", "굴린돈이익률 "), ("부채비율 ", "빚 "), ("3년 매출 연평균 ", "매출성장(3년) "),
          ("200일선 대비 ", "200일평균 "), ("50일선 대비 ", "50일평균 "), ("200일선", "200일 평균가"), ("50일선", "50일 평균가"),
          ("근거 충족 ", "점수 "), ("최근 5일 ", "5일 "))


def _plain(text):
    """전문용어를 짧은 쉬운 말로 바꾼다. 숫자와 규칙 이름은 그대로 둔다."""
    for k, v in _SHORT:
        text = text.replace(k, v)
    return text


_FUND_SET = set(ETFS) | set(HEDGES) | {PARK_CASH, BENCH}


import re


def _conv_lines(tk, s, rs=""):
    """종목마다 확신 점수 게이지를 빠짐없이 낸다. 사유에 적힌 점수가 있으면 그것, 없으면 지금 기준 점수, 둘 다 없으면 값이 없다고 적는다(지어내지 않는다)."""
    def bar(n, m):   # 10칸. 항목 하나가 칸 (10/m)개
        k = round(n / m * 10)
        return "\U0001F7E9" * k + "\u2B1C" * (10 - k)
    items = (s.get("conv_items") or {}).get(tk)
    detail = []
    if items:
        ok = [f"{a} {b}" for a, b, c in items if c]
        no = [f"{a} {b}" for a, b, c in items if not c]
        detail = ([f"통과: {', '.join(ok)}"] if ok else []) + ([f"미달: {', '.join(no)}"] if no else [])
    mc = re.search(r"근거 충족 (\d)/(\d)", rs or "")
    if mc:
        n, m = int(mc.group(1)), int(mc.group(2))
        return [f"엔진 확신 점수 {n}/{m} (샀을 때 기록, 재무 조건 {m}개 중 {n}개 통과)", bar(n, m)] + detail
    cv = (s.get("conv") or {}).get(tk)
    if cv:
        return [f"엔진 확신 점수 {cv[0]}/{cv[1]} (지금 기준으로 다시 센 값)", bar(cv[0], cv[1])] + detail
    return ["엔진 확신 점수 값 없음 (지금 후보 명단에 없어서 못 셈)"]


def _stock_trade_lines(t, s, tgt, rs, amt, won):
    """종목 거래 한 건을 3줄로. 첫 줄 무엇을, 둘째 줄 몇 주와 단계, 셋째 줄 이유. 새 숫자는 안 만들고 장부 사유와 요약에 있는 것만 옮긴다."""
    tk = t["ticker"]
    pp = t.get("pnl_pct")
    out = [f"{'\U0001F7E2 샀다' if t['side'] == 'BUY' else '\U0001F534 팔았다'} {tlabel(tk)} {won}"
           + (f" ({pp * 100:+.1f}%)" if t["side"] == "SELL" and pp is not None else "")]
    if t["side"] == "SELL":
        return out + _sell_lines(rs)
    mt = re.match(r"(\d+)회차", rs)
    n = int(mt.group(1)) if mt else 1
    if "하락 추가매수" in rs:
        out.append(f"{n}회차 추가 매수: 평단보다 싸져서")
    elif "상승 확인 추가매수" in rs:
        out.append(f"{n}회차 추가 매수: 올라서 맞는 걸 확인하고")
    if "추가매수" in rs:
        return out
    items = (s.get("conv_items") or {}).get(tk)
    if items:
        n = sum(1 for _, _, ok in items if ok)
        out.append(_conv_gauge(n, len(items)))
        good, bad = _dc_reasons(tk, s, items)
        out += ["이유:"] + [f"\u00b7 {x}" for x in good] + [f"\u00b7 (찜찜) {x}" for x in bad]
        g = (s.get("grades") or {}).get(tk)
        extra = ([f"등급 {g}"] if g else []) + (["가격 흐름도 통과"] if "타이밍 통과" in rs else [])
        if extra:
            out.append(" \u00b7 ".join(extra))
        out.append("\U0001F4AC " + _dc_bubble(tk, s, items, good))
        return out
    mc = re.search(r"근거 충족 (\d)/(\d)", rs)
    mf = re.search(r"(FCF|순이익) 수익률 (-?[\d.]+%)(?! 이상)", rs)   # "6% 이상" 기준 문구는 건너뛰고 실제 값을 잡는다
    why = []
    if mc:
        why.append(f"사업 점수 {mc.group(1)}/{mc.group(2)}")
        out.append(_conv_gauge(int(mc.group(1)), int(mc.group(2))))
    if mf:
        why.append(f"{mf.group(1)} 수익률 {mf.group(2)}(높을수록 쌈)")
    g = (s.get("grades") or {}).get(tk)
    if g:
        why.append(f"등급 {g}")
    if "타이밍 통과" in rs:
        why.append("가격 흐름도 통과")
    out.append("이유: " + (", ".join(why) if why else _why_line(t)))
    return out


def _fund_trade_lines(t, rs, won, label):
    """ETF, 금, 임시 보관 거래: 왜 샀는지 게이지(눌림 깊이, 금값 오름폭), 통과한 조건, 말풍선. 장부 사유에 있는 숫자만 옮긴다."""
    tk = t["ticker"]
    out = [f"{'\U0001F7E2 샀다' if t['side'] == 'BUY' else '\U0001F534 팔았다'} {tlabel(tk)} {won}"]
    g = lambda k: "\U0001F7E9" * k + "\u2B1C" * (10 - k)
    if t["side"] == "SELL":
        if "파킹한 VOO" in rs:
            return out + ["이유: 임시로 맡겨둔 VOO를 현금으로 회수 (손익 아님)"]
        return out + ["이유: " + rs[:70]]
    if rs.startswith("비상금"):
        return out + ["이유: 쉬는 현금 보관용 단기 국채 (비상금)"]
    if rs.startswith("현금 파킹"):
        return out + ["이유: 쉬는 현금 임시 보관"]
    md = re.search(r"1년 고점 대비 (-?[\d.]+)%", rs)
    mg = re.search(r"원화 금값 12개월 ([+-]?[\d.]+)%", rs)
    mt = re.search(r"타이밍 통과\(([^)]*)\)", rs)
    conds = [x.strip() for x in mt.group(1).split(", ")] if mt else []
    if md:
        dd = abs(float(md.group(1)))
        th = 10.0 if label == "버핏" else 5.0
        out += [f"눌림 {g(max(0, min(10, round(dd / th * 5))))} 1년 고점에서 -{dd:.1f}% (기준 -{th:.0f}%부터 삼)", "이유:", f"\u00b7 고점 대비 -{dd:.1f}% 빠져서 싸졌다"]
        out += [f"\u00b7 {x}" for x in conds]
        out.append(f"\U0001F4AC 고점에서 -{dd:.1f}% 빠졌다. 시장에 참여하려고 나눠서 담는다 게이야")
        return out
    if mg:
        r = float(mg.group(1))
        out += [f"금 추세 {g(max(0, min(10, round(r / 3))))} 원화 금값 12개월 {r:+.1f}% (0 넘으면 삼)", "이유:", f"\u00b7 원화 기준 1년 {r:+.1f}% 올라 추세가 살아 있다",
                "\U0001F4AC 금이 원화로 오르는 중이라 일부만 담는다. 헤지용이다 게이야"]
        return out
    return out + ["이유: " + _why_line(t)]


def _conv_gauge(n, m):
    k = n * 10 // m if m else 0
    return "확신 " + "\U0001F7E9" * k + "\u2B1C" * (10 - k) + f" {n}/{m}"


def _dc_reasons(tk, s, items):
    """재무 5항목의 실제 값으로 이유를 쓴다. 값 크기에 따라 말이 달라지고, 통과는 이유로, 미달은 찜찜한 점으로 나눈다. 새 숫자는 안 만든다."""
    vals = {c["key"]: c.get("value") for c in ((s.get("grade_details") or {}).get(tk) or {}).get("checks", [])}
    pc = lambda v: f"{v * 100:.1f}%"
    pp = lambda v: f"{v * 100:+.1f}%p"
    good, bad = [], []
    for (key, ok) in zip(("fcfy", "de", "revcagr3", "opm_chg3", "roic5min"), (i[2] for i in items)):
        v = vals.get(key)
        if v is None:
            bad.append({"fcfy": "현금 수익률 값 없음", "de": "빚 값 없음", "revcagr3": "매출 성장 값 없음",
                        "opm_chg3": "이익률 변화 값 없음", "roic5min": "5년치 ROIC 자료 없음"}[key])
            continue
        if key == "fcfy":
            (good if ok else bad).append((f"번 현금이 시총의 {pc(v)}다. 헐값 수준" if v >= 0.12 else f"번 현금이 시총의 {pc(v)}라 싼 편" if v >= 0.08
                                          else f"번 현금이 시총의 {pc(v)}, 비싼 값은 아님") if ok else f"번 현금이 시총의 {pc(v)}뿐이라 싸진 않음")
        elif key == "de":
            (good if ok else bad).append((f"빚 {v:.2f}배, 사실상 무차입" if v <= 0.3 else f"빚 {v:.2f}배, 감당 가능") if ok else f"빚 {v:.2f}배, 좀 무겁다")
        elif key == "revcagr3":
            fl = "플로트" in items[2][0]
            nm = "플로트(남의 돈)가" if fl else "3년 매출"
            (good if ok else bad).append((f"{nm} 연 {pc(v)}씩 폭주 중" if v >= 0.15 else f"{nm} 연 {pc(v)}씩 꾸준히 큼") if ok else f"{nm} 연 {pc(v)}라 성장은 약함")
        elif key == "opm_chg3":
            (good if ok else bad).append((f"이익률 {pp(v)} 올랐다" if v >= 0.02 else "이익률 안 깎임") if ok else f"이익률 {pp(v)} 깎임")
        else:
            (good if ok else bad).append((f"5년 최저 ROIC도 {pc(v)}, 해자 확실" if v >= 0.20 else f"5년 최저 ROIC {pc(v)}, 꾸준히 번다") if ok else f"5년 최저 ROIC {pc(v)}로 들쭉날쭉")
    return good, bad


def _dc_bubble(tk, s, items, good):
    """말풍선 한 줄: 값이 싼지(첫 항목)로 말이 갈린다. 싸면 얼마나 싼지, 안 싸면 안 싸다고 먼저 말하고 사업이 괜찮은 점을 붙인다. 끝말은 종목마다 다르다."""
    vals = {c["key"]: c.get("value") for c in ((s.get("grade_details") or {}).get(tk) or {}).get("checks", [])}
    cheap, fy = items[0][2], vals.get("fcfy")
    quality = next((x for x in good if x.startswith(("5년 최저", "3년 매출", "빚", "이익률"))), None)
    n = sum(1 for _, _, ok in items if ok)
    seed = sum(map(ord, tk))
    if cheap and fy is not None:
        end = ("싸게 주워 담는다 게이야", "이 값이면 안 살 이유가 없다", "나눠서 담는다 게이야")[seed % 3]
        return f"번 현금이 시총의 {fy * 100:.1f}%나 된다. " + (f"{quality}. " if quality else "") + end
    if fy is not None:
        end = ("그래서 1/3만 찔러본다", "값은 눈감고 사업 보고 조금만 담는다")[seed % 2]
        return f"값이 싸진 않다(번 현금 {fy * 100:.1f}%). " + (f"{quality}. " if quality else "") + end
    return "현금 수익률 값이 없어서 사업 점수만 보고 1/3만 담는다"


_BROKEN_LIMIT = (("5년 최저 ROIC", "5% 미만"), ("5년 안에 FCF", "적자 해가 있으면"), ("ROIC", "6% 미만"), ("부채비율", "2배 초과"),
                 ("3년 매출", "-5% 미만"), ("영업이익률", "-6%p 미만"))


def _sell_lines(rs):
    """왜 팔았는지: 게이지 한 줄, 실제 값과 기준, 말풍선. 장부 사유에 있는 숫자만 옮긴다."""
    red = lambda k: "\U0001F7E5" * k + "\u2B1C" * (10 - k)
    if "사업 악화" in rs:
        bad = [x.strip() for x in rs.split(":", 1)[-1].split(", ") if x.strip()]
        out = ["악화 " + red(min(10, round(len(bad) * 10 / 6))) + f" {len(bad)}/6", "이유:"]
        for x in bad:
            lim = next((l for k, l in _BROKEN_LIMIT if x.startswith(k)), None)
            out.append(f"\u00b7 {x}" + (f" (기준 {lim}이면 악화)" if lim else ""))
        out.append("\U0001F4AC " + ("사업이 기준선 밑으로 꺾였다. 들고 있을 이유 없어서 정리한다 게이야", "버틸 근거가 사라졌다. 미련 없이 던진다")[len(bad) % 2])
        return out
    if "교체" in rs:
        m = re.search(r"(\S+) FCF 수익률 (-?[\d.]+)%로 비싸졌고 (\S+)는 ([\d.]+)%", rs)
        if m:
            old, new = float(m.group(2)), float(m.group(4))
            ratio = new / old if old > 0 else None
            k = 10 if ratio is None else max(0, min(10, round(ratio / 2 * 10)))
            return [("교체 " + "\U0001F7E5" * k + "\u2B1C" * (10 - k) + (f" {ratio:.1f}배 (2배 넘으면 갈아탄다)" if ratio else " 비교 불가")), "이유:",
                    f"\u00b7 {m.group(1)}는 FCF 수익률 {old:.1f}%로 비싸졌다", f"\u00b7 {m.group(3)}는 {new:.1f}%(만점 후보)",
                    "\U0001F4AC 같은 돈이면 훨씬 싼 놈이 따로 있다. 갈아탄다 게이야"]
        return ["이유: " + _sell_why(rs)]
    if "연속 탈락" in rs:
        m = re.search(r"(\d+)(?:거래일|회) 연속 탈락", rs)
        d = int(m.group(1)) if m else DROP_SELL
        return [f"탈락 {red(min(10, round(d * 10 / DROP_SELL)))} {d}/{DROP_SELL}거래일", "이유:", f"\u00b7 엔진 후보 명단에서 {d}번 연속 빠졌다", "\U0001F4AC 계속 후보에서 밀렸다. 정리한다"]
    return ["이유: " + _sell_why(rs)]


def _sell_why(rs):
    if "사업 악화" in rs:
        return rs.split(":", 1)[-1].strip() if ":" in rs else "사업이 나빠져서"
    if "교체" in rs:
        return rs.split(":", 1)[-1].strip() if ":" in rs else "더 좋은 기회로 교체"
    if "연속 탈락" in rs:
        return "후보 명단에서 오래 빠져서 정리"
    if "ROIC" in rs or "신뢰" in rs:
        return "ROIC 자료를 믿을 수 없어서 정리"
    return rs[:60]


_SPLIT = "\x00"   # 보고를 메시지 여러 개로 나누는 자리 표시


def _morning_raw(label, today, s, queue, extras, comment=None):
    """아침 보고. 짧게, 게이지는 남기고, 한 거래는 4줄 안쪽. 해설 한 줄은 AI가 될 때만 거래에 붙는다."""
    import re
    k = s.get("equity_krw")
    gap = s.get("excess_krw_gross_pct", s.get("excess_gross_pct"))
    lines = [f"{label} 계좌 {today} (가상)", ""]
    if k:
        lines += [f"내 돈 {k:,.0f}원 ({s['return_krw_pct'] * 100:+.2f}%)", f"VOO만 샀다면 {s['bench_return_krw_pct'] * 100:+.2f}%",
                  f"현금 {_man(s['cash_krw'])}" + (f" (전체의 {s['cash_krw'] / k * 100:.0f}%)" if k > 0 else "")]
    else:
        lines += [f"내 돈 ${s['equity']:,.2f} ({s['return_pct'] * 100:+.2f}%)", f"VOO만 샀다면 {s['bench_return_pct'] * 100:+.2f}%", f"현금 ${s['cash']:,.2f}"]
    if gap is not None:
        lines += ["", "VOO보다 " + (f"{gap * 100:.2f}%p 앞섬" if gap > 0 else f"{-gap * 100:.2f}%p 뒤짐" if gap < 0 else "똑같음") + " (빨강 앞섬, 파랑 뒤짐)",
                  _bar(gap * 10, '\U0001F7E5', '\U0001F7E6')]
    note = comment and _safe_comment(comment, f"총자산 {s.get('equity_krw') or s['equity']:,.0f} 수익률 {s.get('return_krw_pct', s['return_pct']) * 100:+.2f}퍼센트 "
                                  f"VOO {s.get('bench_return_krw_pct', s['bench_return_pct']) * 100:+.2f}퍼센트 밤사이 거래 {len(queue)}건")
    lines += ["", f"\U0001F4AC {note or _fallback_total(gap, len(queue))}"]
    if queue:
        lines += [_SPLIT, f"어젯밤 거래 {len(queue)}건"]
        tgt = (s["equity"] / BUFFETT_N if label == "버핏" else s["equity"] / N_MAX) if s.get("equity") else None
        for i, t in enumerate(queue):
            amt = t["qty"] * t["price"]
            won = _man(t["krw"]) if t.get("krw") else f"${amt:,.2f}"
            rs = str(t.get("reason", ""))
            why = _pretty_reason(rs)
            head = next((x[4:] for x in why if x.startswith("단계: ")), "")
            why = [x for x in why if not x.startswith("단계: ")]
            lines.append("")
            if t["ticker"] not in _FUND_SET:   # 종목 거래는 읽기 쉬운 짧은 형식(게이지와 재무 나열 없음)
                lines += _stock_trade_lines(t, s, tgt, rs, amt, won)
            else:
                lines += _fund_trade_lines(t, rs, won, label)
            if i < 3 and comment:   # AI 조롱 한마디는 되는 날만 덧붙인다
                note = _safe_comment(comment, f"{t['ticker']} {t['qty']:.2f}주 {'매수' if t['side'] == 'BUY' else '매도'} 체결가 {t['price']:.2f}달러 "
                                              f"금액 {amt:.2f}달러 사유 {t['reason']}")
                if note:
                    lines.append(f"\U0001F4AC {note}")
    else:
        lines += ["", "어젯밤엔 거래가 없었다"]
    held = [p for p in s.get("positions", []) if p["ticker"] not in _FUND_SET]
    etfs = [p for p in s.get("positions", []) if p["ticker"] in _FUND_SET]
    if held or etfs:
        lines += [_SPLIT, f"지금 들고 있는 종목 {len(held)}개"]
        for p in held:
            pp = p.get("pnl_pct_krw", p.get("pnl_pct"))
            val = _man(p["value_krw"]) if p.get("value_krw") else f"${p['value']:,.2f}"
            lines += ["", f"{tlabel(p['ticker'])} {val}" + (f" ({pp * 100:+.1f}%)" if pp is not None else "")]
            g = (s.get("grades") or {}).get(p["ticker"])
            fp = p.get("fill_pct")
            cv = (s.get("conv") or {}).get(p["ticker"])
            hg = (s.get("hold_grades") or {}).get(p["ticker"])
            if hg is not None:
                hs = hg.get("grade") or "미평가"
                ss = (s.get("sell_states") or {}).get(p["ticker"]) or {}
                lines.append(f"보유 {hs}" + (f" \u00b7 매수 {g}" if g else "") + (f" \u00b7 {ss['label']}" if ss.get("label") else ""))
                if ss.get("state"):
                    lines.append(("매도 조건 충족: " if ss["state"] == "F" else "관찰: ") + ", ".join(ss.get("reasons") or []))
                if hg.get("warning") and ss.get("state") != "F":
                    lines.append(f"경고: 매도 조건 {hg['warning']}" if s.get("hold_sells_on_warning")
                                 else f"참고: {hg['warning']} (이 계좌는 이 기준으로는 안 팔고, 선정에서 60일 연속 빠지면 판다)")
            elif g:
                lines.append(f"등급 {g}")
            if cv:
                lines.append(_conv_gauge(cv[0], cv[1]))
        if etfs:
            lines += ["", "ETF: " + ", ".join(f"{tlabel(p['ticker'])} {_man(p['value_krw']) if p.get('value_krw') else '$' + format(p['value'], ',.2f')}" for p in etfs)]
    if extras:
        lines += [_SPLIT] + list(extras)
    return "\n".join(lines)


def morning_parts(label, today, s, queue, extras, comment=None):
    """보고를 읽기 좋게 덩어리로 나눈다: 요약, 어젯밤 거래, 보유 종목, 못 산 종목과 알림. 빈 덩어리는 뺀다."""
    return [p.strip("\n") for p in _morning_raw(label, today, s, queue, extras, comment).split(_SPLIT) if p.strip()]


def morning_text(label, today, s, queue, extras, comment=None):
    """나누기 전 한 덩어리 보고(테스트와 미리보기용)."""
    return "\n\n".join(morning_parts(label, today, s, queue, extras, comment))


def morning_messages(label, today, s, queue, extras, comment=None):
    """텔레그램에 보낼 메시지들. 첫 덩어리는 계좌 이름이 이미 있고, 나머지는 앞에 [계좌 이름]을 붙여 어느 계좌인지 한눈에 보이게 한다."""
    parts = morning_parts(label, today, s, queue, extras, comment)
    return parts[:1] + [f"[{label} 계좌 {today}]\n" + p for p in parts[1:]]


def preview_reports(base, send, comment=None, sample=False):
    """저장된 장부와 요약으로 가장 최근 거래일 보고를 다시 만들어 보낸다(형식 확인용). 장부, 요약, 보고 완료 표시는 건드리지 않는다."""
    out = []
    for label, lname, sname in (("기본", "ledger.json", "summary.json"), ("타이밍", "ledger_timing.json", "summary_timing.json"), ("버핏", "ledger_buffett.json", "summary_buffett.json")):
        lp, sp = base / "paper" / lname, base / "paper" / sname
        if not (lp.exists() and sp.exists()):
            continue
        L, s = json.loads(lp.read_text(encoding="utf-8")), json.loads(sp.read_text(encoding="utf-8"))
        day = L.get("last_step") or s.get("date") or ""
        q = [t for t in L.get("trades", []) if t.get("date") == day]
        if sample:   # 화면 확인용 가짜 점수. 첫 매수 사유에 점수 4/5를 붙여 만든 샘플이며 장부 값이 아니다
            q = [dict(t, reason=t["reason"].replace(" + 타이밍 통과(", ", 근거 충족 4/5 + 타이밍 통과(", 1) if " + 타이밍 통과(" in t["reason"] else t["reason"] + ", 근거 충족 4/5") if (i == 0 and t["side"] == "BUY") else t for i, t in enumerate(q)]
        msgs = morning_messages(label, day, s, q, [], comment=comment)
        tag = "[샘플 화면, 첫 매수의 확신 점수 4/5는 보여주려고 임의로 붙인 값]" if sample else "[형식 미리보기, 이미 보낸 보고를 다시 만든 것]"
        for j, m in enumerate(msgs):
            send((tag + "\n\n" if j == 0 else "") + m)
        out.append(label)
    return out


def apply_etf_timeout(ledger, etf, today):
    """눌림 대기 중인 ETF가 ETF_TIMEOUT_DAYS를 넘기면 매수 허용으로 바꾼다. 급락 대기와 시세 부족은 시한과 무관."""
    since = ledger.setdefault("etf_since", {})
    out = dict(etf)
    for t, (ok, msg) in etf.items():
        if t in HEDGES:
            continue
        if t in ledger["positions"]:
            since.pop(t, None)
            continue
        if ok or "아직 안 쌈" not in msg:
            continue
        s0 = since.setdefault(t, today)
        if _days(s0, today) >= ETF_TIMEOUT_DAYS:
            out[t] = (True, f"시한 매수: {ETF_TIMEOUT_DAYS}일 기다렸지만 눌림이 없어 시장 참여 차원에서 첫 매수")
    return out


def advance_account(ledger, mode, picks, prices, timing, today, now, fx, market_open_today, etf=None, notes=None, divs=None, dets=None):
    if etf and mode != "buffett" and ETF_TIMEOUT_DAYS:
        etf = apply_etf_timeout(ledger, etf, today)
    """Shared live/replay transition. Mutates only the supplied ledger; no I/O or notifications."""
    if mode not in {"base", "timing", "buffett"}:
        raise ValueError("unknown account mode")
    extra = {t for t, d in (dets or {}).items() if mode == "buffett" and conviction(d)[0] == conviction(d)[1]}   # 8자리 초과를 허용할 만점 후보
    if divs:
        nd0 = len(ledger.get("dividends", []))
        apply_dividends(ledger, divs, fx)
        for dv in ledger.get("dividends", [])[nd0:]:   # 새로 받은 배당은 아침 보고에 한 줄씩 적는다
            ledger.setdefault("report_extra", []).append(f"배당 받았다: {tlabel(dv['ticker'])} ${dv['total']:,.2f}" + (f" (약 {dv['total_krw']:,.0f}원)" if dv.get("total_krw") else "")
                                                         + f", {dv['qty']:.4f}주 x 주당 ${dv['per_share']:.4f}, 배당락일 {dv['date']}")
    stamp_prices(ledger, prices, today)
    missing = unpriced(ledger, prices)   # 시세도 마지막 검증가도 없는 보유 종목이 있으면 총자산을 못 구하니 매매와 기록을 멈춘다
    n0 = len(ledger["trades"])
    # 매매는 미국 장중(한국 밤)에 하루 한 번. 휴장일(오늘 봉 없음)이면 안 한다
    can_fx = fx is not None or ledger.get("start_krw") is None   # 원화 장부는 환율이 있어야 거래한다(그날 환율로 원가를 잡기 때문)
    if market_open_today and can_fx and not missing and TRADE_FROM_UTC <= now.hour < TRADE_TO_UTC and ledger.get("last_step") != today:
        rebase_bench(ledger, prices, today)   # 첫 거래일에만(거래 0건, 매매 단계 미실행 장부)
        ledger["force_sell"] = {t: "ROIC 신뢰 불가(자본 0 이하이거나 100% 초과로 숫자가 부풀려짐)라 정리, 필터 적용 전에 산 종목"
                                for t, q in ledger["positions"].items() if q.get("kind") != "etf" and (dets or {}).get(t) and not roic_trusted(dets[t])}
        if mode == "buffett" and BUFFETT_SWAP:   # 더 좋은 기회로 교체: 하루 한 번만, 슬롯이 꽉 찼을 때만
            sw = swap_pair(ledger, picks, timing, dets, today)
            if sw:
                ledger["force_sell"][sw[0]] = f"더 좋은 기회로 교체: {sw[1]}"
        if mode == "buffett" and BROKEN_SELL:   # 사업이 나빠진 보유 종목은 정리한다(가격 때문에 선정에서 빠진 건 안 판다)
            for t, q in ledger["positions"].items():
                r = q.get("kind") != "etf" and broken_reason((dets or {}).get(SAME_CO.get(t, t)) or (dets or {}).get(t), strict=(BROKEN_SELL == "strict"))
                if r and t not in ledger["force_sell"]:
                    ledger["force_sell"][t] = r
        if mode == "base":
            ledger = step(ledger, picks, prices, today, allow=timing, fx=fx, max_new=MAX_NEW, notes=base_notes(notes, timing), etf=etf, park="voo")
        elif mode == "timing":
            ledger = step(ledger, picks, prices, today, allow=timing, note=TIMING_NOTE, fx=fx, max_new=MAX_NEW, notes=timing_notes(notes, timing), etf=etf, park="cash")
        else:
            ledger = step(ledger, picks, prices, today, strategy="BUFFETT", allow=timing, note=BUFFETT_NOTE, fx=fx,
                          etf=etf, max_new=MAX_NEW, notes=buffett_notes(notes, timing), park=True, n_max=BUFFETT_N, extra_ok=extra, hard_cap=BUFFETT_MAX, add_dd=BUFFETT_ADD_DD, sell_only_forced=bool(BROKEN_SELL))
        ledger["last_step"] = today
    elif market_open_today and can_fx and not missing and TRADE_FROM_UTC <= now.hour < TRADE_TO_UTC and ledger.get("last_step") == today:
        # 하루 한 번 정해진 판단 뒤에도 장중에는 계속 확인한다. 가격이 괜찮아져서 살 만해지면 오늘 남은 신규 자리만큼만 산다
        if mode == "base":
            ledger = step(ledger, picks, prices, today, allow=timing, fx=fx, max_new=MAX_NEW, notes=base_notes(notes, timing), etf=etf, park="voo", buys_only=True)
        elif mode == "timing":
            ledger = step(ledger, picks, prices, today, allow=timing, note=TIMING_NOTE, fx=fx, max_new=MAX_NEW, notes=timing_notes(notes, timing), etf=etf, park="cash", buys_only=True)
        else:
            ledger = step(ledger, picks, prices, today, strategy="BUFFETT", allow=timing, note=BUFFETT_NOTE, fx=fx,
                          etf=etf, max_new=MAX_NEW, notes=buffett_notes(notes, timing), park=True, buys_only=True, n_max=BUFFETT_N, extra_ok=extra, hard_cap=BUFFETT_MAX, add_dd=BUFFETT_ADD_DD, sell_only_forced=bool(BROKEN_SELL))
    ledger.pop("force_sell", None)
    stamp_prices(ledger, prices, today)  # Include positions bought in this transition.
    ledger.setdefault("report_queue", []).extend(ledger["trades"][n0:])
    return missing


def mark_account(ledger, prices, today, now, fx, fx_ref=None, label="", dets=None, seed=None, grades=None, holds=None, sells_on_warning=False, mode=None, swap_ctx=None):
    """Shared live/replay valuation and history, using the same frozen acquisition FX."""
    missing = unpriced(ledger, prices)
    now_iso = now.strftime("%Y-%m-%dT%H:%MZ")
    ledger["position_history"] = record_position_history(
        ledger.get("position_history", {}), ledger["positions"], prices, now_iso,
        seed)
    eqv, bv = equity(ledger, prices, fx), bench_value(ledger, prices)
    s = summary(ledger, prices, today, fx if ledger.get("start_krw") else None)
    if dets:   # 보유 종목의 확신 점수(지금 기준). 최신 스크린 숫자로 다시 센 값이고 값이 없는 종목은 넣지 않는다
        s["conv"] = {t: list(conviction(dets[t])) for t in ledger["positions"] if dets.get(t)}
        s["conv_items"] = {t: [list(x) for x in conv_items(dets[t])] for t in ledger["positions"] if dets.get(t)}
    k = (s["equity_krw"], s["bench_equity_krw"]) if "equity_krw" in s else (None, None)   # 그래프도 같은 총자산(원화+달러+주식) 기준
    if not missing:   # 불완전한 평가는 성과 기록, 알림, 고정 메시지에 남기지 않는다(가짜 낙폭 방지)
        ledger["history"] = add_history(ledger.get("history", []), now_iso, eqv, bv, *k,
                                        bench_price=prices.get(BENCH), bench_qty=bench_qty(ledger),
                                        bench_div=ledger.get("bench_div", 0.0))
    s["history"] = ledger.get("history", [])
    s["updated"], s["fx_krw"], s["fx_ref_time"], s["account"] = now_iso, fx, fx_ref, label
    if grades is not None:
        names = set(ledger["positions"]) | {w["ticker"] for w in s.get("waiting", [])}
        details = {t: grades[SAME_CO.get(t, t)] for t in sorted(names) if grades.get(SAME_CO.get(t, t))}
        s["grade_scheme"] = GRADE_SCHEME
        s["grades"] = {t: v["grade"] for t, v in details.items()}
        s["grade_details"] = details
        s["grade_legend"] = GRADE_LEGEND
    if holds is not None:   # 보유 종목 표시용 보유등급. 매수등급(grades)과 따로 두고 매매에는 안 쓴다
        waits = {w["ticker"]: w["reason"] for w in s.get("waiting", [])}
        hg = {}
        for p in s.get("positions", []):
            t = p["ticker"]
            if t == PARK_CASH:
                hg[t] = {"grade": None, "label": "현금 대기용"}
            elif t in _FUND_SET:
                hg[t] = {"grade": None, "label": "보유평가 미정"}   # ETF, 금은 보유 평가 기준을 따로 설계한 뒤에 채운다
            else:
                hg[t] = dict(holds.get(SAME_CO.get(t, t)) or {"grade": None, "unrated": True, "label": "미평가"})
            if t in waits:
                hg[t]["add_wait"] = waits[t]
        s["hold_scheme"], s["hold_legend"], s["hold_grades"] = HOLD_SCHEME, HOLD_LEGEND, hg
        ss = {}
        sw = swap_pair(ledger, swap_ctx[0], swap_ctx[1], dets, today) if (mode == "buffett" and BUFFETT_SWAP and swap_ctx) else None   # 읽기만 한다(장부를 안 바꿈)
        for p in s.get("positions", []):
            t = p["ticker"]
            if t not in _FUND_SET:
                ss[t] = sell_state(mode, ledger, t, (dets or {}).get(SAME_CO.get(t, t)) or (dets or {}).get(t), sw)
        s["sell_states"], s["sell_legend"] = ss, SELL_LEGEND
        s["hold_sells_on_warning"] = bool(sells_on_warning)   # 실제로 이 사유로 파는 계좌는 버핏뿐. 기본, 타이밍은 이 기준으로 안 팔고 선정 탈락(60거래일 연속)으로 판다
    return s


def _run_account(base, label, lname, sname, mode, picks, prices, timing, today, now, fx, fx_ref, site, pin, market_open_today, etf=None, notes=None, divs=None, dets=None, grades=None, holds=None):
    lp = base / "paper" / lname
    ledger = load_or_new(lp, prices, today, fx)
    if ledger is None:
        return f"모의투자 {label}: 환율을 못 받아 새 장부 생성을 보류했다(다음 실행에서 다시 시도)"
    missing = advance_account(ledger, mode, picks, prices, timing, today, now, fx, market_open_today, etf, notes, divs, dets)
    s = mark_account(ledger, prices, today, now, fx, fx_ref, label, dets,
                     load_position_history_seed(lp.parent / "position_history_seed.json"), grades, holds, mode == "buffett" and bool(BROKEN_SELL), mode, (picks, timing))
    if missing:
        print(f"[paper] {label}: 시세 없는 보유 종목 {missing}, 평가 불완전이라 매매/기록/알림을 건너뜀")
    else:
        ledger.setdefault("report_extra", []).extend(alert_texts(ledger, [], s))
    if not missing and pin and os.environ.get("MOATRADAR_TG_TOKEN") and os.environ.get("MOATRADAR_TG_CHAT_ID"):
        try:
            from . import notify
            ledger["pin_id"] = notify.upsert_pinned(pin_text(s, site, label), ledger.get("pin_id"), site)
        except Exception as ex:
            print(f"[paper] 고정 메시지 실패 {type(ex).__name__}: {ex}")
    if not missing and now.hour >= TRADE_TO_UTC and ledger.get("reported") != today:   # 아침 보고는 하루 한 번
        try:
            from . import notify
            for msg in morning_messages(label, today, s, ledger["report_queue"], ledger["report_extra"], comment=notify.ai.comment):
                notify.send(msg)
            ledger["report_queue"], ledger["report_extra"], ledger["reported"] = [], [], today
        except Exception as ex:
            print(f"[paper] 아침 보고 전송 실패 {type(ex).__name__}: {ex}")
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text(json.dumps(ledger, ensure_ascii=False, indent=1), encoding="utf-8")
    (lp.parent / sname).write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")
    return (f"모의투자 {label} {today}: 총자산 ${s['equity']:,.0f} ({s['return_pct'] * 100:+.2f}%), {BENCH} {s['bench_return_pct'] * 100:+.2f}%, "
            f"보유 {len(s['positions'])}종목, 대기 {len(s['waiting'])}종목, 청산 {s['closed_trades']}건")


CONV_CHECKS = (   # 근거 충족도: 실제 수치가 기준을 넘는 항목 수(기준 값은 내가 정했고 백테스트 전). 값이 없으면 못 채운 것으로 센다
    ("FCF 수익률 5%+", lambda d: d.get("fcfy") is not None and d["fcfy"] >= 0.05),
    ("부채비율 1배 이하", lambda d: d.get("de") is not None and d["de"] <= 1.0),
    ("3년 매출 연평균 +5%+", lambda d: d.get("revcagr3") is not None and d["revcagr3"] >= 0.05),
    ("영업이익률 안 줄어듦", lambda d: d.get("opm_chg3") is not None and d["opm_chg3"] >= 0),
    ("5년 최저 ROIC 10%+", lambda d: d.get("roic5min") is not None and d["roic5min"] >= 0.10),
)


def conviction(d):
    """(충족 수, 전체 수). 확률이 아니라 규칙 항목을 몇 개 채웠는지 센 값이다."""
    d = d or {}
    return sum(1 for _, f in CONV_CHECKS if f(d)), len(CONV_CHECKS)


GRADE_SCHEME = "checklist5-v2"
GRADE_LEVELS = ("C0", "C+", "B0", "B+", "A0", "A+")
GRADE_LEGEND = ("종합등급: 5개 A+, 4개 A0, 3개 B+, 2개 B0, 1개 C+, 0개 C0. "
                "FCF 수익률 6% 이상, 부채비율 1배 이하, 3년 매출 연평균 5% 이상 성장, 영업이익률 유지 또는 개선, "
                "5년 최저 ROIC 10% 이상을 각 1점으로 센다. 값 없음은 미충족이며 전체 값이 없으면 등급 없음. "
                "최신 채점표 기준이며 매수 당시 등급이 아니다. 검증된 수익률 순위나 매수 추천이 아니다.")


def grade_detail(d):
    """표시용 종합 채점표. 매매 판단의 conviction이나 FCF 하한은 바꾸지 않는다."""
    d = d or {}
    checks = (("fcfy", "FCF 수익률 6% 이상", lambda v: v >= 0.06),
              ("de", "부채비율 1배 이하", lambda v: v <= 1.0),
              ("revcagr3", "3년 플로트 연평균 5% 이상" if d.get("fin") == "float" else "3년 매출 연평균 5% 이상", lambda v: v >= 0.05),
              ("opm_chg3", "영업이익률 유지 또는 개선", lambda v: v >= 0),
              ("roic5min", "5년 최저 ROIC 10% 이상", lambda v: v >= 0.10))
    items = []
    for key, label, rule in checks:
        v = d.get(key)
        available = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
        items.append({"key": key, "label": label, "value": v if available else None,
                      "passed": bool(available and rule(v))})
    if all(item["value"] is None for item in items):
        return None
    score = sum(item["passed"] for item in items)
    return {"grade": GRADE_LEVELS[score], "score": score, "total": 5, "checks": items}


def grade(d):
    detail = grade_detail(d)
    return detail["grade"] if detail else None


HOLD_SCHEME = "hold-quality4-v1"
HOLD_LEVELS = ("C+", "B0", "B+", "A0", "A+")   # 충족 0~4개
HOLD_LEGEND = ("보유등급: 사업 품질 4개(부채비율 1배 이하, 3년 매출 연평균 5% 이상, 영업이익률 감소 없음, 5년 최저 ROIC 10% 이상) 중 "
               "충족 개수로 4개 A+, 3개 A0, 2개 B+, 1개 B0, 0개 C+. 기존 매도 조건이 하나라도 걸리면 C0와 경고가 우선한다. "
               "필수 자료가 비면 미평가이며, 매도 조건이 확인되면 자료 누락과 관계없이 경고한다. 가격은 보지 않는다. "
               "표시용이며 매매 판단은 바꾸지 않는다. 사업 건전성 체크일 뿐 수익률이나 보유 안전을 보증하지 않는다.")


def hold_grade_detail(d, basis=None):
    """보유 종목 표시용 사업 품질 등급. 매수등급(grade_detail)과 따로 센다. 값이 하나도 없고 경고도 없으면 None."""
    d = d or {}
    fin = bool(d.get("fin"))
    checks = (("de", "부채비율 1배 이하", lambda v: v <= 1.0),
              ("revcagr3", "3년 플로트 연평균 5% 이상" if d.get("fin") == "float" else "3년 매출 연평균 5% 이상", lambda v: v >= 0.05),
              ("opm_chg3", "순이익률 감소 없음" if fin else "영업이익률 감소 없음", lambda v: v >= 0),
              ("roic5min", "5년 최저 ROE 10% 이상" if fin else "5년 최저 ROIC 10% 이상", lambda v: v >= 0.10))
    items = []
    for key, label, rule in checks:
        v = d.get(key)
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
        items.append({"key": key, "label": label, "value": v if ok else None, "passed": bool(ok and rule(v))})
    warn = broken_reason(d)
    missing = [i["key"] for i in items if i["value"] is None]
    if warn is None and len(missing) == len(items):
        return None
    score = sum(i["passed"] for i in items)
    grade = "C0" if warn else (None if missing else HOLD_LEVELS[score])
    return {"grade": grade, "score": score, "total": len(items), "checks": items, "warning": warn,
            "unrated": grade is None, "missing": missing, "basis_date": basis}


SELL_WATCH_FROM = 45   # 기본, 타이밍: 선정에서 빠진 지 45~59거래일이면 D 관찰(60일째에 매도 조건 충족). 표시용이며 조기 매도는 없다
BROKEN_MARGIN = {"roic": 0.02, "roic5min": 0.02, "de": 0.5, "revcagr3": 0.03, "opm_chg3": 0.02}   # 버핏 D 관찰: 사업 악화 기준(BROKEN)에서 이만큼 안쪽까지 다가온 상태. 미리 정한 표시용 폭이며 백테스트 값이 아니다
SELL_LEGEND = ("매도 상태 배지(사업 보유등급과 별개): D 관찰은 매도 조건에 가까워진 상태, F 매도 대기는 현재 장부와 최신 자료로 평가했을 때 해당 계좌의 실제 매도 조건이 충족된 상태(장 밖에도 같은 규칙으로 계산하고 실제 처리는 다음 매매일). "
               "기본, 타이밍은 선정 제외 45~59/60거래일이 D, 60일이나 ROIC 신뢰 불가 강제 정리가 F. "
               "버핏은 사업 악화 기준이나 교체 규칙(swap_pair)이 충족되면 F, 사업 악화 기준에 미리 정한 폭(ROIC 2%p, 5년 최저 ROIC 2%p, 부채비율 0.5배, 매출 3%p, 이익률 2%p) 안으로 다가오면 D. "
               "표시용이며 D는 조기 매도를 실행하지 않는다. 매도가 끝나면 거래 목록에서 매도 완료로 본다.")


def sell_state(mode, ledger, t, d, swap=None):
    """보유 주식 한 종목의 매도 상태. 반환 {state: None|"D"|"F", label, reasons, dropped, drop_limit, watch_from}.
    F는 엔진이 실제로 쓰는 조건과 같다: 장부의 강제 정리 표시, ROIC 신뢰 불가(필터 전 매수), 기본/타이밍은 선정 제외 60거래일, 버핏은 사업 악화 기준."""
    reasons, state = [], None
    forced = (ledger.get("force_sell") or {}).get(t)
    dropped = ledger.get("dropped", {}).get(t, 0)
    if forced:
        state, reasons = "F", [forced]
    elif d and not roic_trusted(d):
        state, reasons = "F", ["ROIC 신뢰 불가라 다음 매매일에 정리"]
    elif mode == "buffett" and swap and swap[0] == t:   # 교체 대상은 실행 때만 force_sell에 들어가므로 같은 규칙(swap_pair)을 읽기만 해서 다시 평가한다
        state, reasons = "F", [f"더 좋은 기회로 교체 대상: {swap[1]}"]
    elif mode == "buffett":
        r = broken_reason(d) if BROKEN_SELL else None
        if r:
            state, reasons = "F", [r]
        elif d:
            m, g, near = BROKEN_MARGIN, d.get, []
            if g("roic") is not None and BROKEN["roic"] <= g("roic") < BROKEN["roic"] + m["roic"]: near.append(f"ROIC {g('roic') * 100:.1f}% (기준 {BROKEN['roic'] * 100:.0f}%)")
            if g("roic5min") is not None and BROKEN["roic5min"] <= g("roic5min") < BROKEN["roic5min"] + m["roic5min"]: near.append(f"5년 최저 ROIC {g('roic5min') * 100:.1f}% (기준 {BROKEN['roic5min'] * 100:.0f}%)")
            if g("de") is not None and BROKEN["de"] - m["de"] < g("de") <= BROKEN["de"]: near.append(f"부채비율 {g('de'):.1f}배 (기준 {BROKEN['de']:.1f}배)")
            if g("revcagr3") is not None and BROKEN["revcagr3"] <= g("revcagr3") < BROKEN["revcagr3"] + m["revcagr3"]: near.append(f"3년 매출 {g('revcagr3') * 100:+.1f}% (기준 {BROKEN['revcagr3'] * 100:+.0f}%)")
            if g("opm_chg3") is not None and BROKEN["opm_chg3"] <= g("opm_chg3") < BROKEN["opm_chg3"] + m["opm_chg3"]: near.append(f"이익률 {g('opm_chg3') * 100:+.1f}%p (기준 {BROKEN['opm_chg3'] * 100:+.0f}%p)")
            if near:
                state, reasons = "D", near
    else:
        if dropped >= DROP_SELL:
            state, reasons = "F", [f"선정 제외 {dropped}/{DROP_SELL}거래일"]
        elif dropped >= SELL_WATCH_FROM:
            state, reasons = "D", [f"선정 제외 {dropped}/{DROP_SELL}거래일"]
    return {"state": state, "label": {"D": "D 관찰", "F": "F 매도 대기"}.get(state), "reasons": reasons,
            "dropped": dropped if mode != "buffett" else None, "drop_limit": DROP_SELL if mode != "buffett" else None, "watch_from": SELL_WATCH_FROM if mode != "buffett" else None}


CONV_CRITERIA = ("5% 이상", "1배 이하", "연 +5% 이상", "줄지 않음", "10% 이상")   # CONV_CHECKS 순서와 같다


def conv_items(d):
    """확신 점수 항목별 (이름, 실제 값 글자, 통과 여부). 값이 없으면 값 없음으로 적고 못 채운 것으로 센다."""
    d = d or {}
    def pct(k, plus=False):
        v = d.get(k)
        return "값 없음" if v is None else f"{v * 100:{'+' if plus else ''}.1f}%"
    vals = (pct("fcfy"), "값 없음" if d.get("de") is None else f"{d['de']:.2f}배", pct("revcagr3", True),
            "값 없음" if d.get("opm_chg3") is None else f"{d['opm_chg3'] * 100:+.1f}%p", pct("roic5min"))
    fin = d.get("fin")
    names = ("FCF 수익률" if not fin else "순이익 수익률", "부채비율", "3년 플로트 성장" if fin == "float" else "3년 매출 성장", "영업이익률 변화" if not fin else "순이익률 변화",
             "5년 최저 ROIC" if not fin else "5년 최저 ROE")
    return [(nm, v, bool(f(d))) for nm, v, (_, f) in zip(names, vals, CONV_CHECKS)]


def conv_text(d):
    n, tot = conviction(d)
    return f"근거 충족 {n}/{tot}"


def numbers_note(d):
    """선정 근거를 숫자로만 적는다. 값이 없는 항목은 적지 않는다(추정 안 함). 형용사나 전망 같은 말은 쓰지 않는다."""
    parts = []
    if d.get("roic") is not None:
        parts.append(f"{'ROE' if d.get('fin') else 'ROIC'} {d['roic'] * 100:.1f}%")
    if d.get("fcfy") is not None:
        parts.append(f"{'순이익 수익률' if d.get('fin') else 'FCF 수익률'} {d['fcfy'] * 100:.1f}%")
    if d.get("de") is not None:
        parts.append(f"부채비율 {d['de']:.2f}배")
    if d.get("revcagr3") is not None:
        parts.append(f"3년 {'플로트' if d.get('fin') == 'float' else '매출'} 연평균 {d['revcagr3'] * 100:+.1f}%")
    return ", ".join(parts)


def timing_notes(notes, timing=None):
    """타이밍 계좌는 종목별 이유가 기본 문구를 덮어쓰므로 오늘 산 근거(타이밍 통과와 실제 수치)를 붙여준다."""
    t0 = timing or {}
    return {t: f"{n} + {t0[t][1] if t in t0 and t0[t][0] else '타이밍 통과(200일선 위, 과열 아님, 5일 급락 아님)'}" for t, n in (notes or {}).items()}


def buffett_notes(notes, timing=None):
    """버핏 계좌 사유의 '타이밍 통과'에 실제 수치를 붙인다."""
    t0 = timing or {}
    return {t: (n.replace("타이밍 통과", t0[t][1], 1) if t in t0 and t0[t][0] and "타이밍 통과" in n else n) for t, n in (notes or {}).items()}


def base_notes(notes, timing=None):
    """기본 계좌는 가격 시점을 안 보는 비교 기준이라, 왜 오늘 샀는지(첫 거래일에 선정 종목을 바로 담음)와 참고용 타이밍 수치를 같이 적는다."""
    t0 = timing or {}
    return {t: f"{n} / 기본 계좌는 가격 시점은 안 보고 완화한 필터(확신 점수 2/5 이상, FCF 수익률은 -100% 미만만 제외하고 값이 없으면 대기)만 통과하면 담는다" + (f", {t0[t][1]}" if t in t0 and t0[t][1] else "") for t, n in (notes or {}).items()}


def broken_reason(d, strict=False):
    """버핏은 사업이 나빠졌을 때만 판다. 값이 없는 항목은 나빠졌다고 보지 않는다(판 근거가 없다). strict면 살 때 쓴 점수표 기준 그대로."""
    d = d or {}
    g = lambda k: d.get(k)
    if strict:
        lim = {"roic": 0.12, "roic5min": 0.10, "de": 1.0, "revcagr3": 0.0, "opm_chg3": -0.03}
    else:
        lim = BROKEN
    bad = []
    if g("roic") is not None and g("roic") < lim["roic"]: bad.append(f"ROIC {g('roic') * 100:.0f}%")
    if g("roic5min") is not None and g("roic5min") < lim["roic5min"]: bad.append(f"5년 최저 ROIC {g('roic5min') * 100:.0f}%")
    if d.get("fcf5pos") is False: bad.append("5년 안에 FCF 적자 해가 있음")
    if g("de") is not None and g("de") > lim["de"]: bad.append(f"부채비율 {g('de'):.1f}배")
    if g("revcagr3") is not None and g("revcagr3") < lim["revcagr3"]: bad.append(f"3년 매출 {g('revcagr3') * 100:+.0f}%")
    if g("opm_chg3") is not None and g("opm_chg3") < lim["opm_chg3"]: bad.append(f"영업이익률 {g('opm_chg3') * 100:+.1f}%p")
    return ("사업 악화: " + ", ".join(bad)) if bad else None


def swap_pair(ledger, picks, allow, dets, today):
    """(팔 종목, 사유) 또는 None. 보유 종목이 BUFFETT_N칸을 다 채웠고, 오래 들고 있던 종목의 FCF 수익률이 6% 미만으로 비싸졌고,
    살 수 있는 만점(5/5) 후보의 FCF 수익률이 그 두 배 이상이면서 10% 이상일 때만."""
    held = {t: q for t, q in ledger["positions"].items() if q.get("kind") != "etf" and t not in (BENCH, PARK_CASH)}
    if len(held) < BUFFETT_N:
        return None
    best = None
    for c in picks:
        d = (dets or {}).get(SAME_CO.get(c, c)) or (dets or {}).get(c)
        if c in held or not d or d.get("fcfy") is None or conviction(d)[0] != conviction(d)[1] or not (allow or {}).get(c, (False,))[0]:
            continue
        if best is None or d["fcfy"] > best[1]:
            best = (c, d["fcfy"])
    if not best or best[1] < 0.10:
        return None
    worst = None
    for t, q in held.items():
        h = (dets or {}).get(SAME_CO.get(t, t)) or (dets or {}).get(t)
        if not h or h.get("fcfy") is None or h["fcfy"] >= screen_min_fcfy() or _days(q["opened"], today) < SWAP_MIN_HOLD:
            continue
        if best[1] >= 2 * max(h["fcfy"], 0.0) and (worst is None or h["fcfy"] < worst[1]):
            worst = (t, h["fcfy"])
    if not worst:
        return None
    return worst[0], f"{worst[0]} FCF 수익률 {worst[1] * 100:.1f}%로 비싸졌고 {best[0]}는 {best[1] * 100:.1f}%(만점 후보)"


def screen_min_fcfy():
    from . import screen
    return screen.MIN_FCFY


def roic_trusted(d):
    """ROIC를 믿을 수 있는지. 수치가 없거나, 부채비율을 못 구하는 종목(자본이 0 이하일 수 있음)이거나, ROIC가 ROIC_CAP을 넘으면 믿지 않는다."""
    if not d or d.get("roic") is None or d.get("de") is None:
        return False
    return d["roic"] <= ROIC_CAP


def s2_notes(last, name):
    """기본/타이밍 계좌의 매수 이유. detail이 있으면 선정 규칙 이름에 실제 수치를 붙인다. 없으면 빈 dict(예전 파일과 호환)."""
    det = last["rules"][name].get("detail", {})
    label = name.split(" ")[0]
    return {t: f"엔진 {label} 선정: {n}, {conv_text(d)}" for t, d in det.items() if (n := numbers_note(d))}


def buffett_picks(last):
    """버핏 계좌 후보. S5(점수표 통과 + 버크셔 보유)를 먼저, 그다음 S6(집중 8종목). 같은 회사 주식 클래스는 하나로 센다.
    매수 이유는 규칙 이름과 실제 수치만 쓴다(수치가 없으면 규칙 이름만)."""
    r5 = next(n for n in last["rules"] if n.startswith("S5"))
    r6 = next(n for n in last["rules"] if n.startswith("S6"))
    held = [SAME_CO.get(t, t) for t in last["rules"][r5]["picks"]]
    out, seen = [], set()
    det6o = {SAME_CO.get(t, t): d for t, d in last["rules"][r6].get("detail", {}).items()}
    s6 = sorted((SAME_CO.get(t, t) for t in last["rules"][r6]["picks"]), key=lambda t: -conviction(det6o.get(t))[0])   # 근거 충족이 많은 종목부터(같으면 원래 순서)
    for t in held + s6:
        if t not in seen:
            seen.add(t)
            out.append(t)
    notes = {t: "버크셔 보유 종목 + " + BUFFETT_NOTE for t in dict.fromkeys(held)}
    det5 = {SAME_CO.get(t, t): d for t, d in last["rules"][r5].get("detail", {}).items()}
    det6 = {SAME_CO.get(t, t): d for t, d in last["rules"][r6].get("detail", {}).items()}
    for t in out:
        n = numbers_note(det5.get(t) or det6.get(t) or {})
        if not n:
            continue
        cv = conv_text(det5.get(t) or det6.get(t) or {})
        if t in notes:
            notes[t] += f", {n}, {cv}"
        else:
            notes[t] = f"S6 선정(점수표 통과 + FCF 수익률 6% 이상): {n}, {cv} + 타이밍 통과"
    return out, notes


def apply_a_grade(timing, tickers, dets, min_fcfy=None, top_floor=None):
    """버핏 계좌 신규 매수는 A급만: 후보 규칙 이름대로 FCF 수익률이 MIN_FCFY 이상이어야 한다(점수표 통과로 보유만 유지되는 종목은 새로 사지 않는다).
    값이 없으면 안 산다(추정 안 함). 이미 가진 종목은 영향 없다."""
    from .screen import MIN_FCFY
    base_floor = MIN_FCFY if min_fcfy is None else min_fcfy
    for t in tickers:
        floor = base_floor
        if top_floor is not None:   # 근거 5개를 다 채운 최상급은 하한을 낮춘다(훌륭한 회사는 적정 가격이면 된다는 멍거의 교훈)
            n, tot = conviction(dets.get(t))
            if tot and n >= tot:
                floor = min(base_floor, top_floor)
        fy = (dets.get(t) or {}).get("fcfy")
        if fy is None:
            timing[t] = (False, f"대기: FCF 수익률 값 없음 (등급 {grade(dets.get(t)) or '판정 불가'})")
        elif fy < floor:
            lbl = "순이익" if (dets.get(t) or {}).get("fin") else "FCF"
            timing[t] = (False, f"대기: {lbl} 수익률 {fy * 100:.1f}%가 {floor * 100:.0f}% 미만 (등급 {grade(dets.get(t))})")
    return timing


DIP_GATE = None   # 시험용(None이면 꺼짐). 값이 있으면 새 매수는 52주 고점보다 이만큼 이상 빠진 종목만. 백테스트 변형에서만 켠다.


def apply_dip_gate(timing, tickers, closes, dip=None):
    """새 매수 문: 종가가 52주 고점 대비 dip 이상 빠졌을 때만 통과. dip이 None이면 아무것도 안 한다(라이브 기본)."""
    if dip is None:
        return timing
    for t in tickers:
        c = closes.get(t)
        if not c or len(c) < 200:
            continue
        dd = c[-1] / max(c[-252:]) - 1
        if dd > -dip:
            timing[t] = (False, f"대기: 52주 고점 대비 {dd * 100:+.1f}% (-{dip * 100:.0f}% 이상 빠져야 함)")
    return timing


def apply_conv_floor(timing, tickers, dets, cmin=None):
    """근거 충족이 CONV_MIN 미만인 종목은 타이밍 판정을 대기로 덮는다(타이밍, 버핏 계좌가 이 판정을 쓴다)."""
    for t in tickers:
        n, tot = conviction(dets.get(t))
        need = CONV_MIN if cmin is None else cmin
        if n < need:
            timing[t] = (False, f"대기: 근거 충족 {n}/{tot} (최소 {need} 필요)")
    return timing


def _watch_apply(w, snap_date, picks, prices, today):
    if snap_date and not any(x["date"] == snap_date for x in w["snapshots"]) and BENCH in prices:
        p0 = {t: prices[t] for t in picks if t in prices}
        if p0:
            w["snapshots"].append({"date": snap_date, "taken": today, "picks": p0, "bench_start": prices[BENCH]})
    for x in w["snapshots"]:
        r = [prices[t] / p - 1 for t, p in x["picks"].items() if t in prices and p > 0]
        if r and BENCH in prices:
            x["ret"] = sum(r) / len(r)
            x["bench_ret"] = prices[BENCH] / x["bench_start"] - 1
            x["excess"] = x["ret"] - x["bench_ret"]
            x["n"] = len(r)
            x["asof"] = today
    return w


def watch_update(path, snap_date, picks, prices, today):
    """모멘텀 후보(M3)를 계좌에 안 넣고 지켜보기만 한다. 후보가 바뀐 분기마다 그 시점 가격을 기록하고, 이후 같은 비중 평균 수익률을 VOO와 비교한다.
    가격 기준(배당 제외, 양쪽 같음). 가격을 못 받은 종목은 빼고 센다."""
    w = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"snapshots": []}
    _watch_apply(w, snap_date, picks, prices, today)
    path.write_text(json.dumps(w, ensure_ascii=False, indent=1), encoding="utf-8")
    return w


def shadow_tickers(last):
    """그림자 추적에 필요한 모든 규칙의 후보 티커. 문자열 티커만."""
    return {t for n, rr in last.get("rules", {}).items() if not n.startswith("X") for t in rr.get("picks", []) if isinstance(t, str)}   # X는 시총 가중 규칙이라 동일 비중 추적에서 뺀다


def shadow_update(path, last, prices, today, trials=None):
    """모든 규칙의 분기 명단을 계좌 없이 지켜본다(그림자 포트폴리오). 분기마다 그 시점 가격을 저장하고 같은 비중 평균 수익률을 VOO와 비교한다.
    규칙마다 추적 시작일(first_seen)을 적는다. 같은 시장과 같은 기간을 보므로 규칙 수만큼 증거가 늘지 않는다(독립 시험은 기간 수)."""
    w = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"rules": {}}
    for name, rr in last.get("rules", {}).items():
        picks = [t for t in rr.get("picks", []) if isinstance(t, str)]
        if not picks or name.startswith("X"):
            continue
        e = w["rules"].setdefault(name, {"first_seen": today, "snapshots": []})
        _watch_apply(e, last.get("date"), picks, prices, today)
    w["trials"], w["updated"] = trials, today
    path.write_text(json.dumps(w, ensure_ascii=False, indent=1), encoding="utf-8")
    return w


def candidate_accounts(last):
    """Shared selection of live candidates from an already available screen snapshot."""
    name = next(n for n in last["rules"] if n.startswith("S2"))
    picks = last["rules"][name]["picks"]
    bpicks, bnotes = buffett_picks(last)
    sdet = last["rules"][name].get("detail", {})
    ok_picks = [t for t in picks if roic_trusted(sdet.get(t))]
    if len(ok_picks) < len(picks):
        print(f"[paper] S2 후보 중 ROIC 신뢰 불가로 제외: {[t for t in picks if t not in ok_picks]}")
    picks = sorted(ok_picks, key=lambda t: -conviction(sdet.get(t))[0])   # 근거 충족이 많은 종목부터 산다(같으면 원래 순서)
    snotes = s2_notes(last, name)
    r5n = next(n for n in last["rules"] if n.startswith("S5"))
    r6n = next(n for n in last["rules"] if n.startswith("S6"))
    bdet = {SAME_CO.get(t, t): h for t, h in (last.get("health") or {}).items()}   # 전 종목 상태(보유 종목이 후보에서 빠져도 사업 악화를 보려고)
    bdet.update({SAME_CO.get(t, t): d for n in (r5n, r6n) for t, d in last["rules"][n].get("detail", {}).items()})
    bad_b = [t for t in bpicks if not roic_trusted(bdet.get(SAME_CO.get(t, t)))]
    if bad_b:   # 버핏 후보에도 같은 문을 건다. 안 걸면 사자마자 다음 날 강제 매도되는 왕복이 매일 반복된다(백테스트에서 BBY가 245번)
        print(f"[paper] 버핏 후보 중 ROIC 신뢰 불가로 제외: {bad_b}")
        bpicks = [t for t in bpicks if t not in bad_b]
    allg, allh = {}, {}
    for src in ((last.get("health") or {}), sdet, bdet):   # 전 종목 상태 + 규칙 상세. 보유/대기 종목이 후보에서 빠져도 등급을 매기려고
        for t, d in src.items():
            g = grade_detail(d)
            if g:
                allg[SAME_CO.get(t, t)] = g
            h = hold_grade_detail(d, last.get("date"))
            if h:
                allh[SAME_CO.get(t, t)] = h
    return {"base": {"picks": picks, "notes": snotes, "dets": sdet, "grades": allg, "holds": allh},
            "timing": {"picks": picks, "notes": snotes, "dets": sdet, "grades": allg, "holds": allh},
            "buffett": {"picks": bpicks, "notes": bnotes, "dets": bdet, "grades": allg, "holds": allh}}


def account_inputs(last, closes, allowed=()):
    """Shared live/replay gates, ETF eligibility and account-specific selection."""
    candidates = candidate_accounts(last)
    picks, bpicks = candidates["base"]["picks"], candidates["buffett"]["picks"]
    sdet, bdet = candidates["base"]["dets"], candidates["buffett"]["dets"]
    raw = {t: timing_ok(closes[t]) for t in closes if t != BENCH}
    ab = [t for t in picks if t in raw]
    # 사용자 결정(2026-11-24): 세 계좌 모두 버핏 필터(확신 점수 3/5 이상 + A급 FCF 수익률 6% 이상)를 새 매수 문으로 쓴다
    timing = apply_a_grade(apply_conv_floor(dict(raw), ab, sdet, LOOSE_CONV_MIN), ab, sdet, LOOSE_FCFY)   # 타이밍 계좌: 가격 추세 + 완화한 필터(점수 2/5)
    timing_base = apply_a_grade(apply_conv_floor({t: (True, "") for t in raw}, ab, sdet, LOOSE_CONV_MIN), ab, sdet, LOOSE_FCFY)   # 기본 계좌: 가격 추세는 안 보고 완화한 필터만
    nt = {t: (True, "") for t in raw}   # 버핏 계좌는 가격 추세를 안 본다(이동평균과 급락 필터 없음). 확신 점수 하한과 A급 FCF 조건은 그대로
    timing_b = apply_a_grade(apply_conv_floor(nt, [t for t in bpicks if t in raw], bdet), [t for t in bpicks if t in raw], bdet, top_floor=BUFFETT_TOP_FCFY)   # 버핏 계좌용: A급만
    timing = apply_dip_gate(timing, ab, closes, DIP_GATE)
    timing_base = apply_dip_gate(timing_base, ab, closes, DIP_GATE)
    timing_b = apply_dip_gate(timing_b, [t for t in bpicks if t in raw], closes, DIP_GATE)
    etf = {t: etf_ok(closes[t]) for t in ETFS if t in closes}
    for t in HEDGES:   # 방어자산은 추세 규칙, 매매 방식은 ETF와 같다
        e = hedge_entry(t, closes[t], allowed, closes.get(t + "@KRW")) if t in closes else None
        if e is not None:
            etf[t] = e
    etf_b = {t: etf_ok(closes[t], BUFFETT_ETF_DIP) for t in BUFFETT_ETFS if t in closes}
    # 버핏 계좌에는 금을 안 둔다: 버핏은 2011년 주주 서한에서 금을 "아무것도 만들어내지 못하는 자산"이라고 했다
    return {mode: {**values, "timing": timing_b if mode == "buffett" else timing_base if mode == "base" else timing, "etf": etf_b if mode == "buffett" else etf}
            for mode, values in candidates.items()}


def main(data_dir, today=None):
    """엔진 선정 종목으로 모의투자 세 계좌를 돌린다. 기본/타이밍은 S2, 버핏은 S5+S6 + VOO(고점 대비 -20% 공포 때만)."""
    from . import screen
    base = Path(data_dir)
    now = datetime.now(timezone.utc)
    today = today or now.date().isoformat()
    scr = json.loads((base / "out" / "screen_sp500.json").read_text(encoding="utf-8"))
    last = scr["periods"][-1]
    cur = scr.get("current")
    if cur and cur.get("date", "") > last.get("date", ""):
        last = cur   # 가장 최근 분기 첫날 기준 후보(아직 안 끝난 구간). 없으면 직전 완료 분기
    candidates = candidate_accounts(last)
    picks, bpicks = candidates["base"]["picks"], candidates["buffett"]["picks"]
    held = set()
    for _, lname, _, _ in ACCOUNTS:
        lp = base / "paper" / lname
        if lp.exists():
            held |= set(json.loads(lp.read_text(encoding="utf-8")).get("positions", {}).keys())
    m3n = next((n for n in last["rules"] if n.startswith("M3")), None)
    m3 = last["rules"][m3n]["picks"] if m3n else []
    prices, closes, bench_date, divs = {}, {}, None, {}
    gold_rows = {}
    for t in set(picks) | set(bpicks) | set(m3) | set(ETFS) | set(HEDGES) | held | {BENCH, PARK_CASH} | (shadow_tickers(last) if now.hour >= TRADE_TO_UTC else set()):
        try:
            rows, _, dv = screen.fetch_full(t)
            if t in HEDGES:
                gold_rows[t] = rows
            divs[t] = dv
            prices[t] = rows[-1][2]
            closes[t] = [r[2] for r in rows]
            if t == BENCH:
                bench_date = rows[-1][0]
        except Exception as ex:
            print(f"[paper] {t} 가격 실패 {type(ex).__name__} (건드리지 않음)")
    if BENCH not in prices:
        raise RuntimeError("VOO 가격을 못 받음")
    if gold_rows:   # 금 신호는 원화 가격(금 시세 x 원달러)으로 본다. 환율을 못 받으면 달러 기준 예전 규칙으로 돌아간다
        try:
            fxd = {r[0]: r[2] for r in screen.fetch_full("KRW=X")[0]}
            for t, rows in gold_rows.items():
                last_fx, ser = None, []
                for d, _a, c in rows:
                    last_fx = fxd.get(d, last_fx)
                    if last_fx is not None:
                        ser.append(c * last_fx)
                closes[t + "@KRW"] = ser
        except Exception as ex:
            print(f"[paper] 환율 시세 실패 {type(ex).__name__}: 금은 달러 기준 규칙으로 판단")
    if m3:
        watch_update(base / "paper" / "watch_momentum.json", last.get("date"), m3, prices, today)
    if now.hour >= TRADE_TO_UTC:   # 하루 한 번(아침 실행). 그림자 포트폴리오는 가격 수집이 많아서 장중 반복 실행에서는 안 한다
        try:
            shadow_update(base / "paper" / "shadow_rules.json", last, prices, today, trials=len(last.get("rules", {})))
        except Exception as ex:
            print(f"[paper] 그림자 추적 실패 {type(ex).__name__}: {ex}")
    from . import hedgetest
    allowed = hedgetest.passed_set(base)
    inputs = account_inputs(last, closes, allowed)
    fx, fx_ref = fx_krw()
    site = os.environ.get("MOATRADAR_SITE_URL", "").strip() or None
    open_today = bench_date == today
    if os.environ.get("MOATRADAR_CAPTURE_REPLAY", "1") == "1":
        try:
            from .replay import capture_session
            capture_session(base, last, prices, closes, divs, allowed, now, today, fx, fx_ref, open_today)
        except Exception as ex:
            print(f"[paper] replay input capture failed {type(ex).__name__}: {ex}")
    out = []
    for label, lname, sname, mode in ACCOUNTS:
        b = mode == "buffett"
        inp = inputs[mode]
        try:   # 한 계좌가 터져도 나머지 계좌와 보고는 계속 간다(장부는 저장 전이면 그대로라 안전)
            out.append(_run_account(base, label, lname, sname, mode, inp["picks"], prices, inp["timing"], today, now, fx, fx_ref,
                                    site, b, open_today, inp["etf"], inp["notes"], divs, inp["dets"], inp.get("grades"), inp.get("holds")))
        except Exception as ex:
            print(f"[paper] {label} 계좌 실패 {type(ex).__name__}: {ex}")
            out.append(f"모의투자 {label}: 이번 실행에서 실패({type(ex).__name__}), 장부는 건드리지 않음")
    return out

