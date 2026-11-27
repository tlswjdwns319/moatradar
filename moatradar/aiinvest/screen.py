"""공동투자 정량 심사 shadow. 증거 팩 숫자만으로 결정적으로 계산하고 주문 권한은 없다(authorizes_order 항상 False).
결측은 보간하지 않고 unknown으로 남긴다(0점 처리와 재정규화 모두 금지). 항목이 하나라도 unknown이면 score는 None이고 verified_points와 possible_range만 낸다.
bool, nan, inf, 0 이하 분모 등 비정상 입력은 해당 항목을 unknown으로 두고 errors에 남긴다.
가중치와 구간은 실증 전 임시값이다(VERSION으로 고정)."""
VERSION = "screen-shadow-v1"
DAILY_BUY_CAP = 0.03      # 결정 단계 분할 매수 일일 상한(시드의 3퍼센트). 비중 추천의 가용 한도로만 쓴다
WEIGHTS = {"op_margin": 25, "fcf_conversion": 25, "leverage": 20, "fcf_consistency": 15, "price_position": 15}


import math


def _ok(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _clip(x):
    return max(0.0, min(100.0, x))


def _items(pack, kind):
    return [i for i in (pack or {}).get("items", []) if i.get("kind") == kind]


def _us_fin(pack):
    best = None
    for i in _items(pack, "financial"):
        d = i.get("data") or {}
        if d.get("capex") is not None and d.get("cfo") is not None and d.get("revenue") is not None and not d.get("mixed_periods"):
            if best is None or d.get("period_end", "") > best.get("period_end", ""):
                best = d
    return best


def _us_fcf_consistency(pack, latest):
    """Three consecutive completed SEC fiscal years, matched cash-flow durations.
    Missing/ambiguous periods are not assumed positive. The separate historical
    financial items retain the original SEC filing provenance."""
    from datetime import date
    try:
        observed = date.fromisoformat(str(pack.get("built_at", ""))[:10])
        anchor = date.fromisoformat(latest["period_end"])
    except (TypeError, ValueError, KeyError):
        return None
    periods = {}
    for item in _items(pack, "financial"):
        d = item.get("data") or {}
        if d.get("mixed_periods") or not _all_ok(d.get("cfo"), d.get("capex")) or d["capex"] < 0:
            continue
        try:
            start, end = date.fromisoformat(d["period_start"]), date.fromisoformat(d["period_end"])
            fetched = date.fromisoformat(item["fetched_at"][:10])
            if not (330 <= (end-start).days <= 380 and end <= anchor and fetched <= observed):
                continue
            prov = d["provenance"]
            for name in ("cfo", "capex"):
                p = prov[name]
                if p.get("form") != "10-K" or p.get("start") != d["period_start"] or p.get("end") != d["period_end"] or not p.get("accn"):
                    raise ValueError("unaligned SEC fact")
                filed = date.fromisoformat(p["filed"])
                if not end <= filed <= fetched:
                    raise ValueError("invalid filing date")
        except (TypeError, ValueError, KeyError, AttributeError):
            continue
        val = (start, d["cfo"], d["capex"])
        if end in periods and periods[end] != val:
            return None
        periods[end] = val
    ends = sorted(periods, reverse=True)
    if len(ends) < 3 or ends[0] != anchor:
        return None
    ends = ends[:3]
    if any(not 350 <= (a-b).days <= 380 for a,b in zip(ends,ends[1:])):
        return None
    if any(abs((periods[a][0]-b).days-1)>7 for a,b in zip(ends,ends[1:])):
        return None
    return 100 * sum(periods[e][1] > periods[e][2] for e in ends) / 3


def _kr_years(pack):
    for i in _items(pack, "financial"):
        y = (i.get("data") or {}).get("years")
        if y:
            return y
    return None


def _scale(x, lo, hi):
    return _clip((x - lo) / (hi - lo) * 100)


def _all_ok(*xs):
    return all(_ok(x) for x in xs)


def evaluate(pack):
    """pack: data/ai/evidence/<date>/<TICKER>.json 내용. 반환: 항목별 0에서 100 또는 None, 가중 점수와 coverage."""
    comp = {k: None for k in WEIGHTS}
    us, kr = _us_fin(pack), _kr_years(pack)
    if us:
        rev, op, cfo, cap, ni = us.get("revenue"), us.get("operating_income"), us.get("cfo"), us.get("capex"), us.get("net_income")
        if _all_ok(rev, op) and rev > 0:
            comp["op_margin"] = _scale(op / rev, 0.0, 0.25)
        if _all_ok(ni, cfo, cap) and ni > 0:
            comp["fcf_conversion"] = _scale((cfo - cap) / ni, 0.0, 1.2)
        if _all_ok(us.get("equity"), us.get("liabilities")) and us["equity"] > 0:
            comp["leverage"] = _scale(3.0 - us["liabilities"] / us["equity"], 0.0, 3.0)
        comp["fcf_consistency"] = _us_fcf_consistency(pack, us)
    elif kr:
        ys = sorted(kr)
        last = kr[ys[-1]]
        if _all_ok(last.get("rev"), last.get("op")) and last["rev"] > 0:
            comp["op_margin"] = _scale(last["op"] / last["rev"], 0.0, 0.25)
        if _all_ok(last.get("cfo"), last.get("capex"), last.get("op")) and last["op"] > 0:
            comp["fcf_conversion"] = _scale((last["cfo"] - last["capex"]) / last["op"], 0.0, 1.2)
        if _all_ok(last.get("equity"), last.get("debt"), last.get("cash")) and last["equity"] > 0:
            comp["leverage"] = _scale(2.0 - (last["debt"] - last["cash"]) / last["equity"], 0.0, 2.0)
        fcfs = [kr[y]["cfo"] - kr[y]["capex"] for y in ys if _all_ok(kr[y].get("cfo"), kr[y].get("capex"))]
        if len(fcfs) >= 3:
            comp["fcf_consistency"] = _scale(sum(1 for f in fcfs if f > 0) / len(fcfs), 0.0, 1.0)
    for i in _items(pack, "market"):
        d = i.get("data") or {}
        if _all_ok(d.get("last_close"), d.get("high52"), d.get("low52")) and d["high52"] > d["low52"]:
            pos = (d["last_close"] - d["low52"]) / (d["high52"] - d["low52"])
            comp["price_position"] = _clip(100 - abs(pos - 0.3) / 0.7 * 100)      # 저점 근처는 좋지만 바닥 확인 전 칼날은 아니도록 하단 30퍼센트 부근이 최고점
            break
    known = {k: v for k, v in comp.items() if v is not None}
    verified = sum(WEIGHTS[k] for k in known)
    cov = verified / sum(WEIGHTS.values())
    earned = sum(WEIGHTS[k] * v for k, v in known.items()) / 100
    score = round(sum(WEIGHTS[k] * v for k, v in known.items()) / sum(WEIGHTS.values()), 1) if len(known) == len(WEIGHTS) else None
    # 가격 위치는 바닥 확인 근거가 아니라 검증 전 단순 가정(하단 30퍼센트 부근을 선호)이다.
    return {"version": VERSION, "mode": "shadow", "ticker": (pack or {}).get("ticker"), "components": {k: (round(v, 1) if v is not None else "unknown") for k, v in comp.items()},
            "coverage": round(cov, 3), "score": score, "verified_points": round(earned, 1), "possible_range": [round(earned, 1), round(earned + 100 - verified, 1)],
            "authorizes_order": False, "note": "US leverage는 총부채/자본, KR은 순금융부채/자본이라 직접 비교 불가. 한 팩 안에서만 해석"}


def combined(quant, gpt_grade, claude_grade):
    """40/30/30 임시 배점. 등급 환산은 표시용 참고이고 기계 승인에 쓰지 않는다. 하나라도 없으면 None."""
    G = {"A+": 95, "A0": 90, "B+": 85, "B0": 78, "C+": 70, "C0": 60, "D": 40, "F": 0}
    if quant is None or gpt_grade not in G or claude_grade not in G:
        return {"score": None, "authorizes_order": False}
    s = 0.4 * quant + 0.3 * G[gpt_grade] + 0.3 * G[claude_grade]
    return {"score": round(s, 1), "reference_only": True, "authorizes_order": False}


def recommend_size(quant, gpt_score, claude_score, *, hard_risk=None, available_weight=None):
    """Experimental sizing recommendation, not an order or authorization.

    Scores must be independent numeric judgments, never letter-grade conversions.
    hard_risk must explicitly be False; unknown is not clearance.
    available_weight is the remaining permitted allocation supplied by the
    existing risk checks, not inferred here. Output uses portfolio fractions.
    The conservative end of each band is the initial allocation; divergence
    of >=15 points caps initial allocation at 1%. No rounded threshold tests.
    """
    result = {"version": "sizing-shadow-v1", "mode": "shadow",
              "score": None, "target_weight": 0.0, "band": None,
              "authorizes_order": False}
    scores = (quant, gpt_score, claude_score)
    if not all(_ok(x) and 0 <= x <= 100 for x in scores):
        return dict(result, status="pending", reason="missing_or_invalid_numeric_score")
    from decimal import Decimal
    q, g, c = (Decimal(str(x)) for x in scores)
    total = (4*q + 3*g + 3*c) / 10
    result["score"] = float(total)
    if hard_risk is not False:
        return dict(result, status="blocked", reason="material_risk_or_not_cleared")
    if min(q, g, c) < 70:
        return dict(result, status="rejected", reason="component_below_70")
    if total < 75:
        return dict(result, status="watch", reason="combined_below_75")
    if not (_ok(available_weight) and 0 <= available_weight <= 1):
        return dict(result, status="pending", reason="risk_capacity_unknown")
    lo, hi = (0.05, 0.10) if total >= 90 else (0.03, 0.05) if total >= 85 else (0.01, 0.03)
    result["band"] = [lo, hi]
    divergent = abs(g - c) >= 15
    size = min(lo, 0.01 if divergent else lo, available_weight)
    if size <= 0:
        return dict(result, status="blocked", reason="no_risk_capacity")
    return dict(result, status="proposal_ready", target_weight=size,
                reason="divergence_small_entry" if divergent else "tiered_initial_entry")
