"""미리 정해둔 규칙 몇 개만 검증한다. 결과 보고 규칙을 바꾸지 않는다(과최적화 방지).

- 규칙은 아래 RULES에 고정. 새 규칙을 추가하면 시도 횟수(TRIALS)도 같이 늘려서 보고한다.
- 과거(SPLIT 이전 접수)와 최근(이후 접수)을 따로 보고, 겹치는 이벤트는 접수일별로 먼저 평균 낸 뒤 센다.
- 최근 구간에서 초과수익이 양수이고 분기 묶음 t값이 2 이상이어야 통과(PASS). 아니면 FAIL로 그대로 적는다.
"""
import csv
import json
import math
from pathlib import Path

SPLIT = "2023-01-01"  # 이전 접수는 탐색용, 이후는 검증용
MIN_CLUSTERS = 6      # 접수일 묶음이 이보다 적으면 판정 불가
RULES = {
    "R1 큰비중 신규 또는 증가(비중 1% 이상)": lambda r: r["action"] in ("NEW", "INCREASED") and r["weight"] >= 0.01,
    "R2 급증(50% 이상)이면서 비중 1% 이상": lambda r: r["action"] == "INCREASED" and r["pct_change"] is not None and r["pct_change"] >= 0.5 and r["weight"] >= 0.01,
    "R3 신규 편입(비중 0.5% 이상)": lambda r: r["action"] == "NEW" and r["weight"] >= 0.005,
    "R4 큰비중 신규 또는 증가 + 52주 고점 대비 20% 이상 하락": lambda r: r["action"] in ("NEW", "INCREASED") and r["weight"] >= 0.01 and r["dd252"] is not None and r["dd252"] <= -0.20,
    "Q1 신규 또는 증가 + ROIC 12% 이상 + 잉여현금흐름 흑자": lambda r: r["action"] in ("NEW", "INCREASED") and r.get("roic") is not None and r.get("fcf") is not None and r["roic"] >= 0.12 and r["fcf"] > 0,
    "Q2 Q1 + 부채비율 1배 이하": lambda r: r["action"] in ("NEW", "INCREASED") and r.get("roic") is not None and r.get("fcf") is not None and r.get("de") is not None and r["roic"] >= 0.12 and r["fcf"] > 0 and r["de"] <= 1.0,
    "Q3 신규 또는 증가 + 잉여현금흐름 흑자 + 부채비율 0.5배 이하": lambda r: r["action"] in ("NEW", "INCREASED") and r.get("fcf") is not None and r.get("de") is not None and r["fcf"] > 0 and r["de"] <= 0.5,
    "R5 비교용 전체 신규 또는 증가": lambda r: r["action"] in ("NEW", "INCREASED"),
}
TRIALS = len(RULES)


def _f(x):
    return None if x in ("", None) else float(x)


def _fund(data_dir):
    path = Path(data_dir) / "out" / "fundamentals.csv"
    out = {}
    if path.exists():
        with open(path, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                out[(r["ticker"], r["observable_at"])] = {k: _f(r[k]) for k in ("roic", "fcf", "de")}
    return out


def load(data_dir):
    d = Path(data_dir) / "out"
    tot = {}
    with open(d / "positions.csv", encoding="utf-8") as f:
        for p in csv.DictReader(f):
            if p["put_call"]:
                continue
            tot[p["period"]] = tot.get(p["period"], 0.0) + float(p["value_usd"] or 0)
    fund = _fund(data_dir)
    rows = []
    with open(d / "backtest.csv", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            v, t = _f(r["value_usd_after"]), tot.get(r["period"])
            rows.append({"observable_at": r["observable_at"], "action": r["action"], "horizon": int(r["horizon"]),
                         "excess": float(r["excess"]), "pct_change": _f(r["pct_change"]), "dd252": _f(r["dd252"]),
                         "weight": (v / t) if (v is not None and t) else 0.0,
                         **fund.get((r["ticker"], r["observable_at"]), {"roic": None, "fcf": None, "de": None})})
    return rows


def cluster_stats(rows):
    """접수일별 평균을 한 표본으로 보고 평균, t값, 승률을 낸다."""
    g = {}
    for r in rows:
        g.setdefault(r["observable_at"][:10], []).append(r["excess"])
    xs = [sum(v) / len(v) for v in g.values()]
    n = len(xs)
    if n < MIN_CLUSTERS:
        return {"clusters": n, "events": len(rows), "mean": None, "t": None, "hit": None}
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return {"clusters": n, "events": len(rows), "mean": m, "t": (m / (sd / math.sqrt(n))) if sd > 0 else None,
            "hit": sum(1 for x in xs if x > 0) / n}


def evaluate(rows):
    out = []
    for name, rule in RULES.items():
        for h in sorted({r["horizon"] for r in rows}):
            sel = [r for r in rows if r["horizon"] == h and rule(r)]
            a = cluster_stats([r for r in sel if r["observable_at"][:10] < SPLIT])
            b = cluster_stats([r for r in sel if r["observable_at"][:10] >= SPLIT])
            ok = b["mean"] is not None and b["t"] is not None and b["mean"] > 0 and b["t"] >= 2
            verdict = "PASS" if ok else ("판정불가" if b["mean"] is None else "FAIL")
            out.append({"rule": name, "horizon": h, "train": a, "test": b, "verdict": verdict})
    return out


def fmt(x, pct=True):
    return "-" if x is None else (f"{x * 100:+.1f}%" if pct else f"{x:.2f}")


def main(data_dir):
    res = evaluate(load(data_dir))
    lines = [f"시도한 규칙 {TRIALS}개, 접수일 {SPLIT} 이전은 탐색, 이후는 검증. 여러 개를 시도했으니 PASS여도 우연일 수 있다."]
    for r in res:
        a, b = r["train"], r["test"]
        lines.append(f"{r['verdict']:6} {r['rule']} | {r['horizon']}일 | 탐색 {fmt(a['mean'])}(묶음 {a['clusters']}) | 검증 {fmt(b['mean'])} t={fmt(b['t'], False)}(묶음 {b['clusters']}, 이벤트 {b['events']})")
    Path(data_dir, "out", "strategies.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return lines
