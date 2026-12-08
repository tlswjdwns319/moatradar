"""공동투자 정량 심사 shadow. 증거 팩 숫자만으로 결정적으로 계산하고 주문 권한은 없다(authorizes_order 항상 False).
결측은 보간하지 않고 unknown으로 남긴다(0점 처리와 재정규화 모두 금지). 항목이 하나라도 unknown이면 score는 None이고 verified_points와 possible_range만 낸다.
bool, nan, inf, 0 이하 분모 등 비정상 입력은 해당 항목을 unknown으로 두고 errors에 남긴다.
가중치와 구간은 실증 전 임시값이다(VERSION으로 고정)."""
VERSION = "screen-shadow-v1.1"
VALUE_WEIGHTS = {"op_margin": 15, "fcf_conversion": 15, "leverage": 20,
                 "fcf_consistency": 15, "price_position": 5, "fcf_valuation": 30}
VALUE_YIELD_BAND = (2, 12)
JOINT_COMPONENT_MIN = 68
JOINT_COMBINED_MIN = 73
DAILY_BUY_CAP = 0.03      # 결정 단계 분할 매수 일일 상한(시드의 3퍼센트). 비중 추천의 가용 한도로만 쓴다
WEIGHTS = {"op_margin": 25, "fcf_conversion": 25, "leverage": 20, "fcf_consistency": 15, "price_position": 15}


import math
from datetime import date
from urllib.parse import parse_qs, urlsplit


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


def _us_fcf_years(pack, latest, cutoff=None):
    """Three consecutive completed SEC fiscal years, matched cash-flow durations.
    Missing/ambiguous periods are not assumed positive. The separate historical
    financial items retain the original SEC filing provenance."""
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
                if not end <= filed <= min(fetched, cutoff or fetched):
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
    return [periods[e][1] - periods[e][2] for e in ends]


def _kr_annual(pack):
    return next((i for i in _items(pack, "financial") if (i.get("data") or {}).get("years")), None)


def _day(x):
    try:
        return date.fromisoformat(x)
    except (TypeError, ValueError):
        return None


def _dart_receipt(item):
    url = urlsplit(item.get("url") or "")
    ids = (item.get("data") or {}).get("rcept_nos")
    if url.hostname == "dart.fss.or.kr" and isinstance(ids, list) and len(ids) == 1:
        if parse_qs(url.query).get("rcpNo") == ids and isinstance(ids[0], str) and ids[0].isdigit():
            return ids[0]
    return None


def _industry_model(pack, ticker, korean):
    codes = set()
    for item in _items(pack, "financial"):
        if item.get("ticker") != ticker:
            continue
        url, data = item.get("url") or "", item.get("data") or {}
        if korean and url == "https://opendart.fss.or.kr/guide/main.do":
            codes.add(str(data.get("induty_code")))
        elif not korean and url.startswith("https://data.sec.gov/submissions/"):
            codes.add(str(data.get("sec_sic")))
    if len(codes) != 1 or not (code := next(iter(codes))).isdigit():
        return None
    if korean:
        return "financial_or_real_estate" if code.startswith(("64", "65", "66", "68")) else "operating"
    return "financial_or_real_estate" if 6000 <= int(code) < 6800 else "operating"


def _price_fcf_yield(pack, quote, us, kr):
    """Annual report cash flow and reported shares, aligned to the quote date."""
    d = quote.get("data") or {}
    market_day, price = _day(d.get("last_date")), d.get("last_close")
    built = _day(str(pack.get("built_at", ""))[:10])
    fetched = _day(str(quote.get("fetched_at", ""))[:10])
    if (d.get("type") != "EQUITY" or not _ok(price) or price <= 0
            or not (market_day and built and fetched and market_day <= fetched <= built)
            or (built - market_day).days > 7):
        return None
    ticker = pack.get("ticker") or ""
    korean = ticker.endswith((".KS", ".KQ"))
    if quote.get("ticker") != ticker or d.get("currency") != ("KRW" if korean else "USD"):
        return None
    if korean:
        if not kr or not (receipt := _dart_receipt(kr)):
            return None
        annual = kr["data"]
        filed = _day(kr.get("published_at"))
        report_end = _day(annual.get("period_end"))
        observed = _day(str(kr.get("fetched_at", ""))[:10])
        if (not (filed and report_end and observed and report_end < filed <= min(market_day, observed) and observed <= built)
                or not (annual.get("fs_div") == "CFS"
                        # 별도재무는 연결재무가 없다고 DART가 답한 경우(013)에만 쓴다. 조회 실패로 내려온 별도는 쓰지 않는다.
                        or annual.get("fs_div") == "OFS" and annual.get("cfs_status") == "013")
                or annual.get("reprt_code") != "11011"):
            return None
        rows = [annual["years"].get(str(report_end.year - n), {}) for n in range(3)]
        if any(not _all_ok(x.get("cfo"), x.get("capex")) or x["capex"] < 0 for x in rows):
            return None
        fcf = [x["cfo"] - x["capex"] for x in rows]
    else:
        if not us or not (fcf := _us_fcf_years(pack, us, cutoff=market_day)):
            return None
    values = []
    for i in _items(pack, "financial"):
        info = i.get("data") or {}
        as_of = _day(info.get("shares_as_of"))
        observed = _day(str(i.get("fetched_at", ""))[:10])
        if i.get("ticker") != ticker or not (as_of and observed and observed <= built):
            continue
        shares, basis = info.get("shares_outstanding"), "shares_outstanding"
        if korean:
            if _dart_receipt(i) != receipt or info.get("reprt_code") != "11011" or as_of != report_end:
                continue
            if shares is None:
                shares, basis = info.get("shares_issued"), "shares_issued"
            published = filed
        else:
            prov = info.get("shares_provenance") or {}
            if (not (i.get("url") or "").startswith("https://www.sec.gov/Archives/edgar/data/")
                    or prov.get("form") not in ("10-K", "10-Q") or not prov.get("accn") or prov.get("end") != str(as_of)):
                continue
            published = _day(prov.get("filed"))
        if (published and as_of <= published <= min(market_day, observed)
                and (market_day - as_of).days <= (370 if korean else 150) and _ok(shares) and shares > 0):
            values.append((as_of, shares, basis))
    if not values:
        return None
    recent = max(x[0] for x in values)
    unique = {(shares, basis) for dt, shares, basis in values if dt == recent}
    if len(unique) != 1:
        return None
    shares, basis = unique.pop()
    market_cap = price * shares
    if not _ok(market_cap) or market_cap <= 0:
        return None
    y = 100 * (sum(fcf) / len(fcf)) / market_cap
    return (y, basis) if _ok(y) else None


def _scale(x, lo, hi):
    return _clip((x - lo) / (hi - lo) * 100)


def _all_ok(*xs):
    return all(_ok(x) for x in xs)


def evaluate(pack):
    """pack: data/ai/evidence/<date>/<TICKER>.json 내용. 반환: 항목별 0에서 100 또는 None, 가중 점수와 coverage."""
    weights = WEIGHTS
    comp = {k: None for k in weights}
    ticker = (pack or {}).get("ticker") or ""
    industry = _industry_model(pack, ticker, ticker.endswith((".KS", ".KQ")))
    us, kr_report = _us_fin(pack), _kr_annual(pack)
    kr = kr_report["data"]["years"] if kr_report else None
    if us:
        rev, op, cfo, cap, ni = us.get("revenue"), us.get("operating_income"), us.get("cfo"), us.get("capex"), us.get("net_income")
        if _all_ok(rev, op) and rev > 0:
            comp["op_margin"] = _scale(op / rev, 0.0, 0.25)
        if _all_ok(ni, cfo, cap) and ni > 0:
            comp["fcf_conversion"] = _scale((cfo - cap) / ni, 0.0, 1.2)
        if _all_ok(us.get("equity"), us.get("liabilities")) and us["equity"] > 0:
            comp["leverage"] = _scale(3.0 - us["liabilities"] / us["equity"], 0.0, 3.0)
        if history := _us_fcf_years(pack, us):
            comp["fcf_consistency"] = 100 * sum(x > 0 for x in history) / len(history)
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
    valuation = None
    model = "v1_legacy"
    if industry == "financial_or_real_estate":
        comp.update(fcf_conversion=None, leverage=None)
        model = "industry_model_required"
    # 같은 팩에 시세가 여러 개면 joint_queue.observed_prices와 같은 최신 수집분 하나만 본다(옛 종가로 대신하지 않는다).
    quotes = _items(pack, "market")
    for i in ([max(quotes, key=lambda x: x.get("fetched_at") or "")] if quotes else []):
        d = i.get("data") or {}
        if _all_ok(d.get("last_close"), d.get("high52"), d.get("low52")) and d["high52"] > d["low52"]:
            pos = (d["last_close"] - d["low52"]) / (d["high52"] - d["low52"])
            comp["price_position"] = _clip(100 - abs(pos - 0.3) / 0.7 * 100)      # 저점 근처는 좋지만 바닥 확인 전 칼날은 아니도록 하단 30퍼센트 부근이 최고점
            if industry == "operating" and (value := _price_fcf_yield(pack, i, us, kr_report)):
                yield_pct, basis = value
                weights = VALUE_WEIGHTS
                model = "v1_fcf_valuation"
                comp["fcf_valuation"] = _scale(yield_pct, *VALUE_YIELD_BAND)
                valuation = {"fcf_yield_pct": round(yield_pct, 2), "share_basis": basis,
                             "valuation_score": round(comp["fcf_valuation"], 1)}
    known = {k: v for k, v in comp.items() if v is not None}
    verified = sum(weights[k] for k in known)
    cov = verified / sum(weights.values())
    earned = sum(weights[k] * v for k, v in known.items()) / 100
    score = round(sum(weights[k] * v for k, v in known.items()) / sum(weights.values()), 1) if len(known) == len(weights) else None
    # 가격 위치는 바닥 확인 근거가 아니라 검증 전 단순 가정(하단 30퍼센트 부근을 선호)이다.
    return {"version": VERSION, "mode": "shadow", "ticker": (pack or {}).get("ticker"), "components": {k: (round(v, 1) if v is not None else "unknown") for k, v in comp.items()},
            "coverage": round(cov, 3), "score": score, "verified_points": round(earned, 1), "possible_range": [round(earned, 1), round(earned + 100 - verified, 1)],
            "authorizes_order": False, "valuation": valuation, "model": model, "weights": weights, "note": "US leverage는 총부채/자본, KR은 순금융부채/자본이라 직접 비교 불가. 한 팩 안에서만 해석"}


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
    if min(q, g, c) < JOINT_COMPONENT_MIN:
        return dict(result, status="rejected", reason=f"component_below_{JOINT_COMPONENT_MIN}")
    if total < JOINT_COMBINED_MIN:
        return dict(result, status="watch", reason=f"combined_below_{JOINT_COMBINED_MIN}")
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
