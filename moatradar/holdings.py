"""보유 집계, 공시 시점 기준 스냅샷, 분기 변화 계산.

핵심 규칙: 어떤 시각 t에 시장이 알 수 있었던 정보만 쓴다(acceptance <= t).
비밀 처리로 빠졌다가 나중에 수정공시(13F-HR/A)로 공개된 종목은
수정공시가 접수된 시각에 비로소 보이는 것으로 취급한다.
"""
import re

THOUSANDS_CUTOFF = "2023-01-03"  # 이 날짜 이후 공시는 value가 달러 단위(SEC 개정, 확인됨)
MAX_TIME = "9999-12-31T23:59:59Z"


class HoldingsError(RuntimeError):
    pass


def unit_for_filing_date(filing_date):
    return "usd" if filing_date >= THOUSANDS_CUTOFF else "thousands"


def pos_key(p):
    return f"{p['cusip']}|{p['put_call'] or ''}|{p['share_type']}"


def aggregate(rows, filing_date):
    """같은 종목이 other manager별로 여러 줄이면 합산. value는 달러로 통일."""
    mult = 1 if unit_for_filing_date(filing_date) == "usd" else 1000
    agg = {}
    for r in rows:
        k = (r["cusip"], r["put_call"] or "", r["share_type"])
        a = agg.get(k)
        if a is None:
            agg[k] = {
                "cusip": r["cusip"],
                "put_call": r["put_call"],
                "share_type": r["share_type"],
                "name": r["name"],
                "title": r["title"],
                "shares": r["shares"],
                "value_usd": r["value"] * mult,
            }
        else:
            a["shares"] += r["shares"]
            a["value_usd"] += r["value"] * mult
    return sorted(agg.values(), key=pos_key)


def visible_holdings(filings, as_of):
    """같은 기준분기의 공시들 중 as_of까지 접수된 것만 적용한 보유 상태.

    13F-HR            : 기본 상태
    13F-HR/A 전면수정  : 전체 교체
    13F-HR/A 신규추가  : 비밀 처리 해제분 등을 추가(겹치면 합산, 완전히 같은 줄이면 중단)
    """
    state = {}
    for f in sorted((f for f in filings if f["acceptance"] <= as_of), key=lambda f: f["acceptance"]):
        new_state = {}
        if f["form"] == "13F-HR" or f["amendment_type"] == "RESTATEMENT":
            for p in f["positions"]:
                k = pos_key(p)
                first = state[k]["first_public_at"] if k in state else f["acceptance"]
                new_state[k] = {**p, "first_public_at": first}
        elif f["amendment_type"] == "NEW_HOLDINGS":
            new_state = dict(state)
            for p in f["positions"]:
                k = pos_key(p)
                if k in new_state:
                    cur = new_state[k]
                    # 신규추가 공시는 "이전에 안 낸 보유분"이다. 같은 종목이 겹치면 비밀 처리됐던 부분이
                    # 기존 줄에 더해지는 것이므로 합산한다(실제 확인: 2025-03-31 분기 롯 LEN B, 주당 가격 동일).
                    # 주식수와 평가액이 기존과 완전히 같으면 같은 줄의 중복 제출일 수 있어 판단을 보류하고 중단한다.
                    if p["shares"] == cur["shares"] and p["value_usd"] == cur["value_usd"]:
                        raise HoldingsError(f"{f['accession']}: 신규추가 공시가 기존 줄과 완전히 같음(중복 의심) {k}")
                    new_state[k] = {**cur, "shares": cur["shares"] + p["shares"],
                                    "value_usd": cur["value_usd"] + p["value_usd"],
                                    "merged_from_amendment": True}
                else:
                    new_state[k] = {**p, "first_public_at": f["acceptance"]}
        else:
            raise HoldingsError(f"{f['accession']}: 수정공시 유형을 알 수 없음")
        state = new_state
    return state


def _norm_name(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _price_flags(a, b):
    flags = []
    if a["value_usd"] <= 0 or b["value_usd"] <= 0:
        return ["VALUE_MISSING"]
    r = b["shares"] / a["shares"]
    vr = b["value_usd"] / a["value_usd"]
    q = vr / r  # 암시 주가 변화 배수
    if (r >= 1.8 or r <= 0.55) and 0.65 <= vr <= 1.35:
        flags.append("SPLIT_SUSPECT")  # 주식수는 크게 변했는데 평가액은 거의 그대로
    elif q > 20 or q < 0.05:
        flags.append("PRICE_DISCONTINUITY")
    return flags


def diff_holdings(prev, cur):
    rows = []
    for k in sorted(set(prev) | set(cur)):
        a, b = prev.get(k), cur.get(k)
        sa = a["shares"] if a else 0
        sb = b["shares"] if b else 0
        if sa == 0 and sb == 0:
            continue
        if sa == 0:
            action = "NEW"
        elif sb == 0:
            action = "EXITED"
        elif sb > sa:
            action = "INCREASED"
        elif sb < sa:
            action = "DECREASED"
        else:
            action = "UNCHANGED"
        src = b or a
        flags = _price_flags(a, b) if action in ("INCREASED", "DECREASED") else []
        rows.append(
            {
                "key": k,
                "cusip": src["cusip"],
                "put_call": src["put_call"],
                "share_type": src["share_type"],
                "name": src["name"],
                "action": action,
                "shares_before": sa,
                "shares_after": sb,
                "pct_change": None if sa == 0 else (sb - sa) / sa,
                "value_usd_before": a["value_usd"] if a else None,
                "value_usd_after": b["value_usd"] if b else None,
                "first_public_at": b["first_public_at"] if b else None,
                "flags": flags,
            }
        )
    exited = {_norm_name(r["name"]) for r in rows if r["action"] == "EXITED"}
    new = {_norm_name(r["name"]) for r in rows if r["action"] == "NEW"}
    both = exited & new
    for r in rows:
        if r["action"] in ("NEW", "EXITED") and _norm_name(r["name"]) in both:
            r["flags"] = r["flags"] + ["CUSIP_CHANGE_SUSPECT"]  # 같은 이름이 청산+신규로 동시에 뜸
    return rows


def group_by_period(filings):
    g = {}
    for f in filings:
        g.setdefault(f["period"], []).append(f)
    return g


def _months(period):
    y, m, _ = period.split("-")
    return int(y) * 12 + int(m)


def build_events(filings):
    """모든 기준분기에 대해 '시장이 그 변화를 안 시각(observable_at)'이 붙은 이벤트 목록.

    반환: (events, warnings)
    """
    warnings = []
    groups = group_by_period(filings)
    periods = sorted(groups)
    events = []
    for i, period in enumerate(periods):
        if not any(f["form"] == "13F-HR" for f in groups[period]):
            warnings.append(f"{period}: 원공시(13F-HR) 없음, 이 분기는 건너뜀")
            continue
        if i == 0:
            continue
        prev = periods[i - 1]
        if _months(period) - _months(prev) != 3:
            warnings.append(f"{period}: 직전 분기({prev})와 간격이 3개월이 아님, 변화 계산 건너뜀")
            continue
        if not any(f["form"] == "13F-HR" for f in groups[prev]):
            warnings.append(f"{period}: 직전 분기({prev}) 원공시 없음, 변화 계산 건너뜀")
            continue
        cur_f, prev_f = groups[period], groups[prev]
        first_cur = min(f["acceptance"] for f in cur_f)
        times = sorted({f["acceptance"] for f in cur_f + prev_f if f["acceptance"] >= first_cur})
        final = {r["key"]: r for r in diff_holdings(visible_holdings(prev_f, MAX_TIME), visible_holdings(cur_f, MAX_TIME))}
        seen = set()
        for t in times:
            prev_state = visible_holdings(prev_f, t)
            if not prev_state:
                raise HoldingsError(f"{period}: {t} 시점에 직전 분기 보유가 비어 있음")
            for r in diff_holdings(prev_state, visible_holdings(cur_f, t)):
                if r["action"] == "UNCHANGED":
                    continue
                sig = (r["key"], r["action"], r["shares_before"], r["shares_after"])
                if sig in seen:
                    continue
                seen.add(sig)
                fin = final.get(r["key"])
                same = (
                    fin is not None
                    and fin["action"] == r["action"]
                    and fin["shares_before"] == r["shares_before"]
                    and fin["shares_after"] == r["shares_after"]
                )
                events.append(
                    {
                        **r,
                        "period": period,
                        "prev_period": prev,
                        "observable_at": t,
                        "revised_later": not same,
                        "clean": not r["flags"],
                    }
                )
    return events, warnings
