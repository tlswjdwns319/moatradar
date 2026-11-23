"""모의투자가 쌓이면서 엔진이 진짜 VOO를 이기는지 증거로 평가한다. 읽기만 하고 규칙은 절대 안 바꾼다.

- 입력: data/paper 장부의 history(하루 마지막 기록)와 거래 기록. 새 숫자를 짓지 않고 기록된 값만 쓴다.
- 지표: 총수익, VOO 수익, 초과수익, 하루 초과수익의 평균과 표준편차, 이긴 날 비율, 최대낙폭(엔진과 VOO), 거래 횟수, 회전율(거래금액 합 / 평균 총자산).
- 판정은 기간이 충분할 때만 한다. 기준 기간 MIN_DAYS 거래일 미만이면 판정 보류(우연과 실력을 못 가른다).
  충분하면 하루 초과수익 평균의 t값이 2를 넘고 초과수익 총합이 0보다 클 때만 "VOO 초과 증거 있음". 아니면 "증거 없음".
- 한계: 모의 기록은 한 시장 구간뿐이고 하루 수익률은 서로 독립이 아니다. 증거 있음이라도 보장은 아니다.
"""
import json
from datetime import datetime, timezone
from math import sqrt
from pathlib import Path

MIN_DAYS = 126
T_MIN = 2.0
ACCOUNTS = (("기본", "ledger.json"), ("타이밍", "ledger_timing.json"), ("버핏", "ledger_buffett.json"))


def daily(history):
    """같은 날짜 기록이 여러 번이면 그날의 마지막 값만 쓴다. 반환 [(date, equity, bench)] (총자산이 원화 기록이 있으면 원화 기준)."""
    last = {}
    for h in history:
        e = h.get("equity_krw", h.get("equity"))
        b = h.get("bench_equity_krw", h.get("bench_equity"))
        if e is not None and b is not None and e > 0 and b > 0:
            last[h["date"]] = (e, b)
    return [(d, *last[d]) for d in sorted(last)]


def _mdd(vals):
    peak, worst = vals[0], 0.0
    for v in vals:
        peak = max(peak, v)
        worst = min(worst, v / peak - 1)
    return worst


def evaluate(history, trades=(), min_days=MIN_DAYS):
    rows = daily(history)
    if len(rows) < 2:
        return {"verdict": "판정 보류", "reason": "기록이 2일 미만", "days": max(0, len(rows) - 1)}
    eq = [r[1] for r in rows]
    bn = [r[2] for r in rows]
    ex = [(eq[i] / eq[i - 1] - 1) - (bn[i] / bn[i - 1] - 1) for i in range(1, len(rows))]
    n = len(ex)
    mean = sum(ex) / n
    var = sum((x - mean) ** 2 for x in ex) / (n - 1) if n > 1 else 0.0
    sd = sqrt(var)
    t = mean / (sd / sqrt(n)) if sd > 0 else None
    avg_eq = sum(eq) / len(eq)
    traded = sum(abs(x.get("qty", 0) * x.get("price", 0)) for x in trades)
    res = {"start": rows[0][0], "end": rows[-1][0], "days": n, "return": eq[-1] / eq[0] - 1, "bench_return": bn[-1] / bn[0] - 1,
           "excess": eq[-1] / eq[0] - bn[-1] / bn[0], "daily_excess_mean": mean, "daily_excess_sd": sd, "t": t,
           "win_day_rate": sum(1 for x in ex if x > 0) / n, "mdd": _mdd(eq), "bench_mdd": _mdd(bn),
           "trades": len(trades), "turnover": (traded / avg_eq) if avg_eq else None}
    if n < min_days:
        res["verdict"] = "판정 보류"
        res["reason"] = f"기간 부족({n}거래일 < {min_days}). 지금 격차는 우연과 구분이 안 된다"
    elif t is not None and t > T_MIN and res["excess"] > 0:
        res["verdict"] = "VOO 초과 증거 있음(보장 아님)"
    else:
        res["verdict"] = "증거 없음"
    return res


def main(base):
    out = {"generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "min_days": MIN_DAYS, "t_min": T_MIN, "accounts": {}}
    lines = []
    for label, fname in ACCOUNTS:
        p = Path(base) / "paper" / fname
        if not p.exists():
            continue
        led = json.loads(p.read_text(encoding="utf-8"))
        r = evaluate(led.get("history", []), led.get("trades", []))
        out["accounts"][label] = r
        lines.append(f"{label}: {r['verdict']} (기간 {r['days']}거래일)")
    p = Path(base) / "paper" / "evaluation.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return lines
