"""한국 종목 5개 체크 계산기(단계 1 초안). 기존 엔진 정의를 그대로 따른다.
ROIC = 영업이익 x (1 - 21%) / (자본 + 부채 - 현금), 부채비율 = 부채총계 / 자본총계, FCF = 영업활동현금흐름 - 유형자산 취득.
DART 연간 보고서 한 번 호출에 당기, 전기, 전전기 3개 연도가 들어 있다. 2번 호출(최근, 3년 전)로 6개 연도를 얻는다."""
TAX = 0.21
KEYS = {
    "rev": ("매출액", "수익(매출액)", "영업수익", "매출"),
    "op": ("영업이익", "영업이익(손실)"),
    "equity": ("자본총계",),
    "debt": ("부채총계",),
    "cash": ("현금및현금성자산",),
    "cfo": ("영업활동현금흐름", "영업활동 현금흐름", "영업활동으로 인한 현금흐름"),
    "capex": ("유형자산의 취득", "유형자산의취득", "유형자산 취득"),
}
SJ = {"rev": ("IS", "CIS"), "op": ("IS", "CIS"), "equity": ("BS",), "debt": ("BS",), "cash": ("BS",), "cfo": ("CF",), "capex": ("CF",)}
COLS = (("thstrm_amount", 0), ("frmtrm_amount", 1), ("bfefrmtrm_amount", 2))


def _num(s):
    try:
        return float(str(s).replace(",", ""))
    except (ValueError, TypeError):
        return None


def extract(rows, base_year):
    """DART 계정 목록 -> {연도: {rev, op, equity, debt, cash, cfo, capex}}. 못 찾은 항목은 빠진다."""
    out = {}
    for key, names in KEYS.items():
        for r in rows:
            if r.get("sj_div") in SJ[key] and (r.get("account_nm") or "").replace(" ", "") in [n.replace(" ", "") for n in names]:
                for col, back in COLS:
                    v = _num(r.get(col))
                    if v is not None:
                        out.setdefault(base_year - back, {}).setdefault(key, v)
                break
    return out


def merge(*parts):
    out = {}
    for p in parts:
        for y, d in p.items():
            out.setdefault(y, {}).update({k: v for k, v in d.items() if k not in out.get(y, {})})
    return out


def checks(years, price_cap=None):
    """years: extract/merge 결과. price_cap: 시가총액(원). 없으면 FCF 수익률은 계산하지 않는다.
    반환: {fcfy, de, revcagr3, opm_chg3, roic5min} 계산 못 한 것은 None, 이유는 missing에."""
    ys = sorted(years)
    miss = []
    if not ys:
        return {"fcfy": None, "de": None, "revcagr3": None, "opm_chg3": None, "roic5min": None, "missing": ["no_data"]}
    last = ys[-1]
    L = years[last]
    res = {}
    cfo, capex = L.get("cfo"), L.get("capex")
    if cfo is not None and capex is not None and price_cap:
        res["fcfy"] = (cfo - abs(capex)) / price_cap
    else:
        res["fcfy"] = None
        miss.append("fcfy")
    if L.get("debt") is not None and L.get("equity") and L["equity"] > 0:
        res["de"] = L["debt"] / L["equity"]
    else:
        res["de"] = None
        miss.append("de")
    a, b = years.get(last - 3, {}), L
    if a.get("rev") and b.get("rev") and a["rev"] > 0 and b["rev"] > 0:
        res["revcagr3"] = (b["rev"] / a["rev"]) ** (1 / 3) - 1
    else:
        res["revcagr3"] = None
        miss.append("revcagr3")
    if a.get("rev") and b.get("rev") and a.get("op") is not None and b.get("op") is not None:
        res["opm_chg3"] = b["op"] / b["rev"] - a["op"] / a["rev"]
    else:
        res["opm_chg3"] = None
        miss.append("opm_chg3")
    roics = []
    for y in ys[-5:]:
        d = years[y]
        if all(d.get(k) is not None for k in ("op", "equity", "debt", "cash")):
            inv = d["equity"] + d["debt"] - d["cash"]
            if inv > 0:
                roics.append(d["op"] * (1 - TAX) / inv)
    if len(roics) >= 3:
        res["roic5min"] = min(roics)
    else:
        res["roic5min"] = None
        miss.append("roic5min")
    res["missing"] = miss
    res["last_year"] = last
    res["n_years"] = len(ys)
    return res
