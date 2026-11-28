"""Fixed, experimental screen for operating equities with public cash flows."""
from datetime import date
from math import isfinite
from urllib.parse import parse_qs, urlsplit

from .quant_v2_collect import SIC
from .screen_v2 import stamp

VERSION = "screen-shadow-v2-core1"
# Weights and interpolation bands are explicit research hypotheses.
SCALES = {
    "fcf_yield_pct": (35, 0, 10),
    "revenue_cagr_pct": (20, -5, 20),
    "operating_margin_pct": (20, 0, 25),
    "fcf_margin_pct": (15, 0, 15),
    "fcf_positive_fraction": (10, 0, 1),
}
FIELDS = {"rev": "revenue", "op": "operating_income", "cfo": "cfo", "capex": "capex"}


# Each tuple holds the full-credit threshold for sales growth, operating
# margin and owner-agnostic cash margin. Common FCF yield bands retain the
# same absolute price hurdle across operating companies.
SECTOR_BANDS = {
    "software": (18, 25, 18),
    "pharma": (20, 22, 16),
    "industrial": (12, 15, 10),
    "it_services": (12, 18, 12),
    "telecom": (8, 20, 12),
    "utility": (8, 20, 8),
}
KR_SECTORS = {"21": "pharma", "281": "industrial", "3111": "industrial",
              "351": "utility", "612": "telecom", "582": "software"}


def profile_for(industry, korean):
    if korean:
        prefix = max((p for p in KR_SECTORS if industry.startswith(p)), key=len, default="")
        return KR_SECTORS.get(prefix, "operating_equity_core")
    sic = int(industry)
    return "it_services" if sic in (7371, 7373) else SIC.get(sic, "operating_equity_core")


def score_scales(profile):
    growth, profit, cash = SECTOR_BANDS.get(profile, (20, 25, 15))
    return {**SCALES, "revenue_cagr_pct": (20, -5, growth),
            "operating_margin_pct": (20, 0, profit), "fcf_margin_pct": (15, 0, cash)}


def day(value):
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        return None


def number(value):
    return type(value) in (int, float) and isfinite(value)


def dart_receipt(item):
    url = urlsplit(item.get("url") or "")
    numbers = item["data"].get("rcept_nos")
    if url.hostname == "dart.fss.or.kr" and isinstance(numbers, list) and len(numbers) == 1:
        if parse_qs(url.query).get("rcpNo") == numbers and numbers[0].isdigit():
            return numbers[0]
    return None


def annual_rows(items, market_day, korean):
    rows = {}
    sec_accessions = {part for item in items
                      if (url := item.get("url") or "").startswith("https://www.sec.gov/Archives/edgar/data/")
                      for part in url.split("/") if part.isdigit() and len(part) == 18}
    for item in items:
        d = item["data"]
        if item.get("kind") != "financial":
            continue
        filed = day(item.get("published_at"))
        if not filed or filed > min(market_day, stamp(item["fetched_at"]).date()):
            continue
        end = day(d.get("period_end"))
        if not end or end >= filed:
            continue
        if korean:
            if d.get("fs_div") != "CFS" or d.get("reprt_code") != "11011" or not dart_receipt(item):
                continue
            candidates = [(end.replace(year=y), v) for y in range(end.year - 2, end.year + 1)
                          if end.month == 12 and end.day == 31
                          and (v := (d.get("years") or {}).get(str(y))) is not None]
        else:
            if d.get("mixed_periods"):
                continue
            start = day(d.get("period_start"))
            if not start or not 330 <= (end - start).days <= 380:
                continue
            p = d.get("provenance") or {}
            if any(
                (fact := p.get(name, {})).get("form") != "10-K" or str(fact.get("accn") or "").replace("-", "") not in sec_accessions
                or fact.get("start") != str(start) or fact.get("end") != str(end)
                or not (fact_day := day(fact.get("filed")))
                or not end < fact_day <= min(filed, market_day)
                for name in FIELDS.values()
            ):
                continue
            candidates = [(end, {key: d.get(name) for key, name in FIELDS.items()})]
        for period, row in candidates:
            if not isinstance(row, dict) or not all(number(row.get(key)) for key in FIELDS) or row["rev"] <= 0 or row["capex"] < 0:
                continue
            previous = rows.get(period)
            values = tuple(row[key] for key in FIELDS)
            if previous and previous[0] != values:
                return []
            rows[period] = values, item
    dates = sorted(rows)[-3:]
    if len(dates) != 3 or (market_day - dates[-1]).days > 550:
        return []
    if any(not 350 <= (b - a).days <= 380 for a, b in zip(dates, dates[1:])):
        return []
    return [rows[d] for d in dates]


def capitalization(items, price, market_day, korean):
    candidates = []
    for item in items:
        d = item["data"]
        as_of = day(d.get("shares_as_of"))
        if item.get("kind") != "financial" or not as_of or not 0 <= (market_day - as_of).days <= (370 if korean else 150):
            continue
        if korean:
            receipt = dart_receipt(item)
            filings = [day(i.get("published_at")) for i in items if dart_receipt(i) == receipt and receipt]
            dates = {dt for dt in filings if dt}
            if len(dates) != 1 or d.get("reprt_code") != "11011":
                continue
            filed = dates.pop()
            shares = d.get("shares_outstanding")
            method = "shares outstanding"
            if shares is None:
                shares = d.get("shares_issued")
                method = "issued shares, including any treasury shares"
        else:
            p = d.get("shares_provenance") or {}
            if not (item.get("url") or "").startswith("https://www.sec.gov/Archives/edgar/data/"):
                continue
            if p.get("end") != str(as_of) or p.get("form") not in ("10-K", "10-Q") or not p.get("accn"):
                continue
            filed = day(p.get("filed"))
            shares = d.get("shares_outstanding")
            method = "shares outstanding"
        if filed and as_of <= filed <= min(market_day, stamp(item["fetched_at"]).date()) and number(shares) and shares > 0:
            candidates.append((as_of, shares, item["source_id"], method))
    if not candidates:
        return None
    recent = max(x[0] for x in candidates)
    hits = [x for x in candidates if x[0] == recent]
    if len({(x[1], x[3]) for x in hits}) != 1:
        return None
    _, shares, source, method = hits[0]
    return price * shares, source, method


def evaluate(pack):
    result = dict(version=VERSION, mode="shadow", authorizes_order=False, profile=None,
                  score=None, coverage=0, verified_points=0, possible_range=[0, 100],
                  components={}, reason="classification_missing_or_unverified")
    if not pack or not (built := stamp(pack.get("built_at"))):
        return result
    ticker = pack.get("ticker") or ""
    items = [i for i in pack.get("items", []) if isinstance(i, dict) and i.get("ticker") == ticker and i.get("source_id")
             and isinstance(i.get("data"), dict) and (at := stamp(i.get("fetched_at"))) and at <= built]
    korean = ticker.endswith((".KS", ".KQ"))
    classes = {str(i["data"].get("induty_code") if korean else i["data"].get("sec_sic"))
               for i in items if i.get("kind") == "financial"
               and ((i.get("url") == "https://opendart.fss.or.kr/guide/main.do") if korean
                    else (i.get("url") or "").startswith("https://data.sec.gov/submissions/"))}
    if len(classes) != 1 or not (industry := next(iter(classes))).isdigit():
        return result
    if (korean and industry.startswith(("64", "65", "66", "68"))) or (not korean and 6000 <= int(industry) < 6800):
        return result

    currency = "KRW" if korean else "USD"
    prices = []
    for i in items:
        d = i["data"]
        dt, price = day(d.get("last_date")), d.get("last_close")
        if (i.get("kind") == "market" and d.get("type") == "EQUITY" and d.get("currency") == currency
                and d.get("partial_bar_dropped") is not None
                and dt and 0 <= (built.date() - dt).days <= 7 and number(price) and price > 0):
            prices.append((dt, price, i["source_id"]))
    if not prices:
        return result
    market_day = max(x[0] for x in prices)
    latest = [x for x in prices if x[0] == market_day]
    if len({x[1] for x in latest}) != 1:
        return result
    _, price, price_id = latest[0]
    profile = profile_for(industry, korean)
    result.update(profile=profile, reason="metrics_missing_or_unverified")
    rows = annual_rows(items, market_day, korean)
    cap = capitalization(items, price, market_day, korean)
    if not rows:
        return result

    revenue, op, cfo, capex = zip(*(v for v, _ in rows))
    fcf = [c - x for c, x in zip(cfo, capex)]
    values = {
        "revenue_cagr_pct": 100 * ((revenue[-1] / revenue[0]) ** 0.5 - 1),
        "operating_margin_pct": 100 * sum(op) / sum(revenue),
        "fcf_margin_pct": 100 * sum(fcf) / sum(revenue),
        "fcf_positive_fraction": sum(x > 0 for x in fcf) / len(fcf),
    }
    linked = list(dict.fromkeys(item["source_id"] for _, item in rows))
    if cap:
        amount, share_id, method = cap
        values["fcf_yield_pct"] = 100 * (sum(fcf) / len(fcf)) / amount
    points = coverage = 0
    for name, (weight, low, high) in score_scales(profile).items():
        value = values.get(name)
        sources = linked
        if name == "fcf_yield_pct" and value is not None:
            sources = list(dict.fromkeys([*linked, price_id, share_id]))
        earned = weight * min(1, max(0, (value - low) / (high - low))) if value is not None else None
        result["components"][name] = dict(weight=weight, value=value, points=None if earned is None else round(earned, 3),
                                          zero_at=low, full_at=high, source_ids=sources if earned is not None else [])
        if earned is not None:
            coverage += weight
            points += earned
    if cap:
        result["valuation_share_basis"] = method
    result.update(coverage=coverage / 100, verified_points=round(points, 3),
                  possible_range=[round(points, 3), round(points + 100 - coverage, 3)])
    if coverage == 100:
        result.update(score=round(points, 1), reason=None)
    return result
