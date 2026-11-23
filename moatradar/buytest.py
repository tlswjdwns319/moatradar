"""ETF를 언제 사야 하나: 지금 엔진의 '1년 고점 대비 -10% 눌림 때만 첫 매수' 규칙이 바로 사는 것보다 나은지 과거 시세로 시험한다.
시험 결과를 보기 전에 규칙과 판정 기준을 여기에 고정한다. 결과가 나쁘다고 조건이나 기간을 바꾸지 않는다.

- 방식: 같은 날 현금 1을 들고 시작한다. A는 첫날 전부 산다(바로 매수). B는 현재 엔진 규칙(paper.etf_ok 와 같은 조건)이 처음 통과하는 날 전부 산다.
  시작일은 21거래일마다, 각각 252거래일(약 1년) 뒤 평가액을 비교한다. 못 산 현금의 이자는 0으로 둔다(이자를 지어내지 않는다, 한계로 기록).
- 통과 조건(B가 규칙으로 남으려면): 시작일 표본이 100개 이상이고, B의 평가액 중앙값이 A보다 높고, B가 A를 이긴 비율이 50퍼센트를 넘을 것. 하나라도 못 채우면 탈락.
- 비용: 한 번 사는 데 COST 한 번(A, B 같음). 참고로 B가 1년 안에 한 번도 못 산 비율도 기록한다.
한계: 한 종목 한 시세의 겹치는 구간이라 표본이 서로 독립이 아니다. 통과해도 우연일 수 있다. 상태: EXPERIMENTAL, 계좌 미연결.
"""
import json
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

from . import paper, screen

HORIZON = 252
STEP = 21
MIN_SAMPLES = 100
CRITERIA = "눌림 때만 사는 규칙의 1년 뒤 평가액 중앙값이 바로 사는 것보다 높고, 이긴 비율이 50퍼센트 초과이고, 시작일 표본이 100개 이상일 때만 통과"


def _first_dip_buy(closes, start, limit):
    """start 이후 limit 안에서 현재 엔진 규칙이 처음 통과하는 인덱스. 없으면 None. 규칙은 paper.etf_ok 를 그대로 쓴다."""
    for i in range(start, limit):
        if i < paper.ETF_BARS + 1:
            continue
        if paper.etf_ok(closes[: i + 1])[0]:
            return i
    return None


def simulate(rows, horizon=HORIZON, step=STEP, cost=paper.COST):
    """rows: [(date, adj, close)]. 반환: dict. 가격은 배당 포함 수정종가(adj), 규칙 신호는 분할 보정 종가(close)."""
    adj = [r[1] for r in rows]
    close = [r[2] for r in rows]
    n = len(rows)
    a_vals, b_vals, never = [], [], 0
    for s in range(paper.ETF_BARS + 1, n - horizon, step):
        end = s + horizon
        a = adj[end] / adj[s] * (1 - cost) / (1 + cost)   # 바로 산다: 산 뒤 horizon 지난 시점 평가
        j = _first_dip_buy(close, s, end)
        if j is None:
            b = 1.0   # 한 번도 못 샀으면 현금 그대로(이자 0)
            never += 1
        else:
            b = adj[end] / adj[j] * (1 - cost) / (1 + cost)
        a_vals.append(a)
        b_vals.append(b)
    m = len(a_vals)
    if m < MIN_SAMPLES:
        return {"passed": False, "reason": f"표본 부족({m} < {MIN_SAMPLES})", "samples": m}
    wins = sum(1 for a, b in zip(a_vals, b_vals) if b > a)
    ma, mb = median(a_vals), median(b_vals)
    return {"passed": bool(mb > ma and wins / m > 0.5), "samples": m, "median_buy_now": ma, "median_dip_rule": mb,
            "dip_win_rate": wins / m, "never_bought_rate": never / m, "start": rows[paper.ETF_BARS + 1][0], "end": rows[-1][0]}


def main(data_dir, tickers=("VOO", "QQQ")):
    out = {"generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "criteria": CRITERIA, "status": "EXPERIMENTAL", "results": {}}
    lines = []
    for t in tickers:
        try:
            res = simulate(screen.fetch(t)[0])
        except Exception as ex:
            res = {"passed": False, "reason": f"시세를 못 받음 {type(ex).__name__}"}
        out["results"][t] = res
        lines.append(f"{t}: {'통과' if res['passed'] else '탈락'} {json.dumps(res, ensure_ascii=False)}")
    p = Path(data_dir) / "out" / "buy_test.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return lines
