"""현금성 자산(SGOV, 단기 국채 ETF)을 '위험 회피 구간의 주차장'으로 써도 되는지 과거 시세로 먼저 시험한다.
시험 결과를 보기 전에 규칙과 판정 기준을 여기에 고정한다. 결과가 나쁘다고 조건이나 기간을 바꾸지 않는다.

- 규칙(하나): VOO 종가가 VOO 200일 평균선 아래로 내려가면 다음 날부터 SGOV 100%, 평균선 위면 VOO 100%.
- 신호는 i일 종가로 계산하고 i+1일 수익에 적용한다(미래를 안 본다). 갈아탈 때마다 양쪽 거래 비용 2 x COST를 뺀다.
- 비교 대상: VOO 단독 보유(배당 포함 수정종가). 같은 기간, 같은 비용 가정.
- 통과 조건: 비용을 낸 뒤 연환산 수익률이 VOO 단독보다 높다(같으면 탈락). 시험 기간 3년 미만이면 탈락.
- 최대낙폭, 갈아탄 횟수는 참고로 기록하고 판정에는 쓰지 않는다.
한계: SGOV 상장(2020년 5월) 이후라 약 6년이고 하락장이 한 번(2022년)뿐이다. 통과해도 우연일 수 있고 미래를 보장하지 않는다.
상태: EXPERIMENTAL. 이 시험은 결과 파일만 만들고 계좌 매매에는 아직 연결하지 않는다.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

from . import paper, screen

WINDOW = 200
MIN_DAYS = 756
CRITERIA = "VOO가 200일선 아래면 SGOV, 위면 VOO로 갈아탄 포트폴리오의 비용을 낸 연환산 수익률이 VOO 단독보다 높을 때만 통과(같으면 탈락)"


def _mdd(curve):
    peak, worst = curve[0], 0.0
    for v in curve:
        peak = max(peak, v)
        worst = min(worst, v / peak - 1)
    return worst


def _cagr(curve, days):
    return (curve[-1] / curve[0]) ** (252.0 / days) - 1 if days > 0 and curve[0] > 0 else None


def simulate(voo, cash, window=WINDOW, cost=paper.COST):
    """voo, cash: [(date, adj, close_splitadj)]. 신호는 VOO 전체 이력으로, 수익은 두 자산의 공통 날짜만 쓴다. 반환: dict 또는 None."""
    vclose = [r[2] for r in voo]
    vidx = {r[0]: i for i, r in enumerate(voo)}
    c = {r[0]: r for r in cash}
    common = [(voo[vidx[d]], c[d], vidx[d]) for d in sorted(c) if d in vidx and vidx[d] >= window]
    if len(common) < 2:
        return None
    port, bench, w, switches = [1.0], [1.0], 0, 0   # w: 0이면 VOO, 1이면 SGOV
    for k in range(len(common) - 1):
        v0, c0, i0 = common[k]
        v1, c1, _ = common[k + 1]
        mean = sum(vclose[i0 - window + 1: i0 + 1]) / window
        w_new = 1 if vclose[i0] < mean else 0
        rv = v1[1] / v0[1] - 1
        rc = c1[1] / c0[1] - 1
        r = (rc if w_new else rv) - (2 * cost if w_new != w else 0.0)
        switches += int(w_new != w)
        port.append(port[-1] * (1 + r))
        bench.append(bench[-1] * (1 + rv))
        w = w_new
    days = len(port) - 1
    if days < MIN_DAYS:
        return {"passed": False, "reason": f"시험 기간 부족({days}거래일 < {MIN_DAYS})", "days": days}
    cg, bg = _cagr(port, days), _cagr(bench, days)
    return {"passed": bool(cg > bg), "days": days, "start": common[0][0][0], "end": common[-1][0][0], "switches": switches,
            "cagr": cg, "bench_cagr": bg, "mdd": _mdd(port), "bench_mdd": _mdd(bench)}


def main(data_dir):
    out = {"generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "criteria": CRITERIA, "status": "EXPERIMENTAL", "results": {}}
    voo = screen.fetch(paper.BENCH)[0]
    try:
        res = simulate(voo, screen.fetch("SGOV")[0])
    except Exception as ex:
        res = {"passed": False, "reason": f"시세를 못 받음 {type(ex).__name__}"}
    out["results"]["SGOV"] = res or {"passed": False, "reason": "공통 시세 구간 부족"}
    p = Path(data_dir) / "out" / "cash_test.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return [f"SGOV: {'통과' if out['results']['SGOV']['passed'] else '탈락'} {json.dumps(out['results']['SGOV'], ensure_ascii=False)}"]
