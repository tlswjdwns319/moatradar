"""방어자산(금 GLD, 은 SLV)을 사도 되는지 과거 시세로 먼저 시험한다. 통과 못 하면 엔진은 그 자산을 사지 않는다.

기준은 결과를 보기 전에 여기에 고정한다(결과 보고 바꾸지 않는다).
- 시험 포트폴리오: 매일 종가에서 방어자산 추세 규칙(paper.hedge_ok)을 보고 통과하면 다음 날부터 방어자산 HEDGE_CAP, 나머지는 VOO. 못 통과하면 VOO 100%.
- 비교: VOO 단독 보유(배당 포함 수정종가).
- 통과 조건: 비용을 낸 뒤 연환산 수익률이 VOO 단독보다 높다(같으면 탈락). 최대낙폭은 참고로만 기록하고 판정에 쓰지 않는다.
- 뉴스나 전망은 안 쓰고 가격 계산(추세 규칙)만 쓴다.
- 비중이 바뀔 때마다 바뀐 비중 x COST를 뺀다.
한계: 시험 구간은 VOO 상장(2010년 9월) 이후라 짧고, 금과 은이 오른 시기가 겹쳐 있다. 통과해도 미래를 보장하지 않는다.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

from . import paper, screen

CRITERIA = "비용을 낸 연환산 수익률이 VOO 단독보다 높을 때만 통과(같으면 탈락). 최대낙폭은 참고 기록"
MIN_DAYS = 756   # 신호가 나온 뒤 최소 3년치가 있어야 판정한다. 모자라면 통과 못 한 것으로 본다.


def _mdd(curve):
    peak, worst = curve[0], 0.0
    for v in curve:
        peak = max(peak, v)
        worst = min(worst, v / peak - 1)
    return worst


def _cagr(curve, days):
    return (curve[-1] / curve[0]) ** (252.0 / days) - 1 if days > 0 and curve[0] > 0 else None


def simulate(voo, hedge, cap=paper.HEDGE_CAP, cost=paper.COST):
    """voo, hedge: [(date, adj, close_splitadj)]. 공통 날짜만 쓴다. 반환: dict 또는 None(자료 부족)."""
    h = {r[0]: r for r in hedge}
    common = [(r, h[r[0]]) for r in voo if r[0] in h]
    if len(common) < 202:
        return None
    closes_h = [c[1][2] for c in common]
    port, bench, w = [1.0], [1.0], 0.0
    start = None
    for i in range(200, len(common) - 1):   # i일 종가로 신호를 보고 i+1일 수익에 적용(미래 안 봄)
        ok = paper.hedge_ok(closes_h[: i + 1])[0]
        w_new = cap if ok else 0.0
        rv = common[i + 1][0][1] / common[i][0][1] - 1
        rh = common[i + 1][1][1] / common[i][1][1] - 1
        r = (1 - w_new) * rv + w_new * rh - abs(w_new - w) * cost
        port.append(port[-1] * (1 + r))
        bench.append(bench[-1] * (1 + rv))
        w = w_new
        start = start or common[i][0][0]
    days = len(port) - 1
    if days < MIN_DAYS:
        return {"passed": False, "reason": f"시험 기간 부족({days}거래일 < {MIN_DAYS})", "days": days}
    c, b = _cagr(port, days), _cagr(bench, days)
    m, bm = _mdd(port), _mdd(bench)
    return {"passed": bool(c > b), "days": days, "start": start, "end": common[-1][0][0],
            "cagr": c, "bench_cagr": b, "mdd": m, "bench_mdd": bm}


def main(data_dir):
    out = {"generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "criteria": CRITERIA,
           "cap": paper.HEDGE_CAP, "results": {}}
    lines = []
    try:
        voo = screen.fetch(paper.BENCH)[0]
    except Exception as ex:
        raise RuntimeError(f"VOO 시세를 못 받음 {type(ex).__name__}")
    for t in paper.HEDGES:
        try:
            res = simulate(voo, screen.fetch(t)[0])
        except Exception as ex:
            res = {"passed": False, "reason": f"시세를 못 받음 {type(ex).__name__}"}
        out["results"][t] = res or {"passed": False, "reason": "공통 시세 구간 부족"}
        lines.append(f"{t}: {'통과' if out['results'][t]['passed'] else '탈락'} {json.dumps(out['results'][t], ensure_ascii=False)}")
    p = Path(data_dir) / "out" / "hedge_test.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return lines


def passed_set(data_dir):
    """엔진이 살 수 있는 방어자산. 시험 파일이 없거나 못 읽으면 빈 집합(사지 않는다)."""
    p = Path(data_dir) / "out" / "hedge_test.json"
    try:
        res = json.loads(p.read_text(encoding="utf-8"))["results"]
    except Exception:
        return set()
    return {t for t, r in res.items() if r.get("passed") is True and t in paper.HEDGES}
