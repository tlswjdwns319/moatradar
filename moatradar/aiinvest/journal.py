"""학습 일지: 청산된 거래뿐 아니라 (1) 판정 가능한 가설과 (2) 사지 않기로 한 종목도 사후에 채점한다.
- 항목은 ai/journal/<account>/<id>.json 에 AI가 쓴다. 기준 가격(baseline)은 증거 팩의 시세에서 와야 하고, 채점은 코드가 증거 팩의 이후 종가로 계산한다(결과 변조 불가).
- hypothesis: "horizon_days 안에 benchmark를 이긴다(outperform) 또는 진다(underperform)"처럼 맞았는지 판정되는 문장. 시간이 지나면 맞음 또는 틀림이 된다.
- passed: 제외한 종목. 이후 benchmark 대비 흐름으로 놓친 기회(missed)와 피한 손실(avoided)을 구분한다. 산 것만 복기하면 이쪽은 영영 못 배운다.
- 요약(calibration)은 계정별 적중률이다. 판단이 언제 믿을 만한지 쌓는 용도이고, 매매를 직접 지시하지 않는다.
LLM을 부르지 않는다. 증거 팩 시세와 날짜 계산만 쓴다."""
import json
import os
from datetime import date, timedelta

KINDS = ("hypothesis", "passed")
EXPECTS = ("outperform", "underperform")
NEUTRAL_PP = 5.0                # passed 판정에서 벤치마크 대비 이 포인트 안이면 neutral
MIN_SCORE_DAYS = 5              # 기준일에서 최소 이만큼 지나야 채점(소음 방지)


def _d(s):
    return date.fromisoformat(str(s)[:10])


def validate_entry(e, known=None):
    err = []
    if not isinstance(e, dict):
        return ["객체가 아님"]
    for k in ("entry_id", "account_id", "author", "kind", "ticker", "made_at", "baseline", "benchmark", "statement"):
        if e.get(k) in (None, ""):
            err.append(f"필수 필드 없음: {k}")
    if err:
        return err
    if e["kind"] not in KINDS:
        err.append(f"kind는 {KINDS}")
    if e["author"] not in ("gpt", "claude"):
        err.append("author 오류")
    if len(str(e["statement"]).strip()) < 15:
        err.append("statement는 판정 가능한 문장으로 15자 이상")
    for name in ("baseline", "benchmark"):
        b = e[name]
        if not (isinstance(b, dict) and b.get("ticker") and b.get("date") and isinstance(b.get("close"), (int, float)) and not isinstance(b["close"], bool) and b["close"] > 0 and b.get("source_id")):
            err.append(f"{name}는 ticker, date, close(양수), source_id 필요")
    if e["kind"] == "hypothesis":
        if e.get("expects") not in EXPECTS:
            err.append(f"hypothesis는 expects가 {EXPECTS}")
        h = e.get("horizon_days")
        if not (isinstance(h, int) and not isinstance(h, bool) and MIN_SCORE_DAYS <= h <= 730):
            err.append(f"hypothesis는 horizon_days {MIN_SCORE_DAYS}~730")
    else:
        if len(str(e.get("reason", "")).strip()) < 15:
            err.append("passed는 reason(제외 이유) 15자 이상")
    if known is not None and not err:
        for name in ("baseline", "benchmark"):
            if e[name]["source_id"] not in known:
                err.append(f"{name}.source_id가 증거 팩에 없음")
    return err


def closes_from_evidence(root, ticker):
    """증거 팩들에서 확정 일봉 종가를 모은다: {날짜: 종가}. 장 마감 전 중간 봉(partial_bar_dropped가 없는 항목)은 쓰지 않는다."""
    out = {}
    base = os.path.join(root, "evidence")
    if not os.path.isdir(base):
        return out
    for day in sorted(os.listdir(base)):
        p = os.path.join(base, day, f"{ticker}.json")
        if not os.path.exists(p):
            continue
        for i in json.load(open(p, encoding="utf-8")).get("items", []):
            d = i.get("data") or {}
            if i.get("kind") == "market" and d.get("partial_bar_dropped") is not None and d.get("last_date") and isinstance(d.get("last_close"), (int, float)):
                out[d["last_date"]] = d["last_close"]
    return out


def _first_on_or_after(closes, start, limit):
    ds = [k for k in closes if start <= _d(k) <= limit]
    return (min(ds), closes[min(ds)]) if ds else None


def _latest_on_or_before(closes, limit):
    ds = [k for k in closes if _d(k) <= limit]
    return (max(ds), closes[max(ds)]) if ds else None


def score_entry(e, closes, bench_closes, today):
    """채점. 반환 {status: open|scored|no_data, excess_pp, ticker_pct, bench_pct, as_of, verdict}. 기준일 이후 데이터가 없으면 no_data."""
    start = _d(e["made_at"])
    h = e.get("horizon_days") if e["kind"] == "hypothesis" else None
    end = start + timedelta(days=h) if h else today
    due = bool(h) and today >= end
    if due:        # 만기: 만기일 이후 처음 나온 종가(증거 수집이 드문드문해도 만기 이후 값만 쓴다)
        a, b = _first_on_or_after(closes, end, today), _first_on_or_after(bench_closes, end, today)
    else:
        a, b = _latest_on_or_before(closes, today), _latest_on_or_before(bench_closes, today)
    if not a or not b or _d(a[0]) <= _d(e["baseline"]["date"]) or (_d(a[0]) - start).days < MIN_SCORE_DAYS:
        return {"status": "no_data", "as_of": None}
    tp = (a[1] / e["baseline"]["close"] - 1) * 100
    bp = (b[1] / e["benchmark"]["close"] - 1) * 100
    ex = tp - bp
    r = {"status": "scored" if (due if h else False) else "open", "as_of": a[0], "ticker_pct": round(tp, 2), "bench_pct": round(bp, 2), "excess_pp": round(ex, 2)}
    if e["kind"] == "hypothesis":
        r["verdict"] = ("right" if (ex > 0) == (e["expects"] == "outperform") else "wrong") if r["status"] == "scored" else "pending"
    else:
        r["verdict"] = "missed" if ex > NEUTRAL_PP else ("avoided" if ex < -NEUTRAL_PP else "neutral")
    return r


def load_entries(root):
    base = os.path.join(root, "journal")
    out = []
    if not os.path.isdir(base):
        return out
    for acc in sorted(os.listdir(base)):
        d = os.path.join(base, acc)
        if os.path.isdir(d):
            for fn in sorted(os.listdir(d)):
                if fn.endswith(".json"):
                    out.append((os.path.join(d, fn), json.load(open(os.path.join(d, fn), encoding="utf-8"))))
    return out


def calibration(scored):
    """계정별 적중률. 표본이 작을 때는 숫자만 있고 해석은 없다."""
    by = {}
    for acc, kind, verdict in scored:
        c = by.setdefault(acc, {"hypotheses": {"right": 0, "wrong": 0}, "passed": {"missed": 0, "avoided": 0, "neutral": 0}})
        if kind == "hypothesis" and verdict in ("right", "wrong"):
            c["hypotheses"][verdict] += 1
        elif kind == "passed" and verdict in c["passed"]:
            c["passed"][verdict] += 1
    for c in by.values():
        n = c["hypotheses"]["right"] + c["hypotheses"]["wrong"]
        c["hypotheses"]["n"] = n
        c["hypotheses"]["hit_rate"] = round(c["hypotheses"]["right"] / n, 3) if n else None
    return by


CAP_MIN_SAMPLE = 10             # 채점된 가설이 이 개수 미만이면 표본이 작아 보수적 천장
CAP_NEW = 0.05                  # 검증 전(표본 부족) 전술 칸 비중 천장. 아직 이 AI의 판단이 맞는지 모른다.


def tactical_cap(cal_account):
    """전술 칸 비중 천장. 판돈은 맞힌 만큼만 커진다(코드가 계산, AI가 못 바꿈). cal_account는 calibration()[account] 또는 None.
    표본 부족: 5퍼센트, 적중률 60퍼센트 이상: 25퍼센트, 50퍼센트 이상: 15퍼센트, 40퍼센트 이상: 8퍼센트, 미만: 3퍼센트."""
    h = (cal_account or {}).get("hypotheses") or {}
    if h.get("n", 0) < CAP_MIN_SAMPLE or h.get("hit_rate") is None:
        return CAP_NEW
    r = h["hit_rate"]
    return 0.25 if r >= 0.6 else 0.15 if r >= 0.5 else 0.08 if r >= 0.4 else 0.03


def build_report(ai_root, data_root, today, known=None):
    """ai_root(ai/)의 일지 항목을 data_root(data/ai/)의 증거 팩 시세로 채점한다."""
    items, rows, bad = load_entries(ai_root), [], []
    cache = {}
    cl = lambda t: cache.setdefault(t, closes_from_evidence(data_root, t))
    for path, e in items:
        err = validate_entry(e, known)
        if err:
            bad.append({"file": os.path.relpath(path, ai_root), "errors": err})
            continue
        s = score_entry(e, cl(e["ticker"]), cl(e["benchmark"]["ticker"]), today)
        rows.append({"entry_id": e["entry_id"], "account_id": e["account_id"], "kind": e["kind"], "ticker": e["ticker"], "statement": e["statement"], "made_at": e["made_at"],
                     "benchmark": e["benchmark"], "baseline": e["baseline"], "rationale": e.get("rationale"), "reason": e.get("reason"),
                     "due_date": (_d(e["made_at"]) + timedelta(days=e["horizon_days"])).isoformat() if e["kind"] == "hypothesis" else None, **s})
    scored = [(r["account_id"], r["kind"], r.get("verdict")) for r in rows if r["status"] in ("scored", "open")]
    return {"as_of": today.isoformat(), "entries": rows, "calibration": calibration([x for x in scored if x[2] not in ("pending", None)]), "rejected_files": bad}


if __name__ == "__main__":
    import sys
    from . import evidence as E
    ai_root = sys.argv[1] if len(sys.argv) > 1 else "ai"
    data_root = sys.argv[2] if len(sys.argv) > 2 else "data/ai"
    rep = build_report(ai_root, data_root, date.today(), E.known_ids(data_root))
    print(json.dumps(rep, ensure_ascii=False, indent=2))
