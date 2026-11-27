"""공동과 독립 계좌의 매수 가용 비중. 고정 상수가 아니라 현금, 오늘 체결, 접수됐지만 미체결인 매수, 보유 비중, 하루 한도에서 계산한다.
시드 대비 비중(0에서 1). 계산에 필요한 값이 없으면 None(가용 불명은 통과가 아니다)."""
from . import decision as D

DAILY_STAGED_CAP = 0.03            # 결정 단계 분할 매수 일일 상한(시드의 3퍼센트)
MAX_POSITION = 0.15                # 위성 한 종목 상한(분석 검증 규칙과 같은 값)


def available_weight(ledger, ticker, today, pending=(), max_order_weight=0.1, price_krw=None):
    """ledger: 계좌 장부, today: YYYY-MM-DD, pending: 접수됐지만 체결 안 된 매수 결정들(target_weight 또는 target_amount)."""
    try:
        seed, cash = float(ledger["seed_krw"]), float(ledger["cash_krw"])
    except (KeyError, TypeError, ValueError):
        return None
    if seed <= 0 or cash < 0:
        return None
    filled_today = sum(f["amount_krw"] for f in ledger.get("fills", []) if f.get("side") == "buy" and str(f.get("recorded_at", ""))[:10] == today) / seed
    pend = 0.0
    for d in pending:
        if d.get("action") != "buy":
            continue
        pend += d["target_weight"] if D.num(d.get("target_weight")) else (d["target_amount"] / seed if D.num(d.get("target_amount")) else 0.0)
    held = 0.0
    p = (ledger.get("positions") or {}).get(ticker)
    if p and D.num(p.get("shares")) and D.num(p.get("avg_cost_krw")):
        held = p["shares"] * p["avg_cost_krw"] / seed                      # 원가 기준 보유 비중(평가는 시세가 필요해서 보수적으로 원가)
    room_day = DAILY_STAGED_CAP - filled_today - pend
    room_pos = MAX_POSITION - held - pend
    room_cash = cash / seed - pend
    return max(0.0, round(min(max_order_weight, room_day, room_pos, room_cash), 6))
