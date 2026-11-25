"""SEC XBRL 연간 재무(10-K)로 품질 지표를 만든다. 공시일(filed) 이후 값은 절대 안 쓴다(룩어헤드 차단).
못 구하는 값은 비워 두고(추정 안 함) 규칙에서 제외 건수로 센다.

지표(전부 가격이 필요 없는 것)
- roic: 영업이익 x (1 - 21%) / (자본 + 부채 - 현금)
- fcf: 영업현금흐름 - 설비투자
- de: 부채 / 자본
"""
import csv
import json
from pathlib import Path

from . import edgar

TAX = 0.21
TAGS = {
    "op": ["OperatingIncomeLoss"],
    "equity": ["StockholdersEquity"],
    "debt": ["LongTermDebt", "LongTermDebtNoncurrent"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue"],
    "cfo": ["NetCashProvidedByUsedInOperatingActivities"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment"],
    "shares": ["WeightedAverageNumberOfDilutedSharesOutstanding"],
    "ni": ["NetIncomeLoss"],
    "claimsliab": ["LiabilityForClaimsAndClaimsAdjustmentExpense"],   # 보험금 준비금(플로트 근사 1)
    "unearned": ["UnearnedPremiums"],                                 # 미경과 보험료(플로트 근사 2)
    "fdebt": ["LongTermDebt", "LongTermDebtNoncurrent", "DebtInstrumentCarryingAmount", "SeniorLongTermNotes", "NotesPayable"],   # 금융주 전용 부채 태그(일반 기업 판정에는 안 쓴다)
    "rev": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"],
}
MERGE = {"rev"}  # 회계기준 변경으로 연도마다 태그가 바뀌는 항목은 태그를 합친다
UNIT = {"shares": "shares"}


def load_cik_map():
    data = json.loads(edgar.http_get("https://www.sec.gov/files/company_tickers.json").decode("utf-8"))
    return {v["ticker"].upper(): int(v["cik_str"]) for v in data.values()}


def extract_annual(facts_json):
    """companyfacts JSON에서 연간 10-K 값만 뽑아 {키: [{end, filed, val}]}로. 용량을 줄여 캐시한다."""
    usg = facts_json.get("facts", {}).get("us-gaap", {})
    out = {}
    for key, tags in TAGS.items():
        merged = []
        for tag in tags:
            items = usg.get(tag, {}).get("units", {}).get(UNIT.get(key, "USD"), [])
            rows = [{"end": i["end"], "filed": i["filed"], "val": i["val"]}
                    for i in items if i.get("form") == "10-K" and i.get("fp") == "FY"]
            if rows and key not in MERGE:
                out[key] = sorted(rows, key=lambda r: (r["end"], r["filed"]))
                break
            merged += rows
        if key in MERGE and merged:
            out[key] = sorted(merged, key=lambda r: (r["end"], r["filed"]))
    return out


def pick(rows, event_date):
    """공시일(filed)이 event_date보다 엄격히 앞선 것 중 가장 최근 기간 말 값. 정정이 있으면 그 시점에 이미 나온 마지막 값."""
    ok = [r for r in (rows or []) if r["filed"] < event_date]
    if not ok:
        return None
    best_end = max(r["end"] for r in ok)
    return [r for r in ok if r["end"] == best_end][-1]["val"]


def features(annual, observable_at):
    d = observable_at[:10]
    v = {k: pick(annual.get(k), d) for k in TAGS}
    out = {"roic": None, "fcf": None, "de": None}
    if v["op"] is not None and v["equity"] is not None and v["debt"] is not None and v["cash"] is not None:
        inv = v["equity"] + v["debt"] - v["cash"]
        if inv > 0:
            out["roic"] = v["op"] * (1 - TAX) / inv
    if v["cfo"] is not None and v["capex"] is not None:
        out["fcf"] = v["cfo"] - v["capex"]
    if v["debt"] is not None and v["equity"] is not None and v["equity"] > 0:
        out["de"] = v["debt"] / v["equity"]
    return out


def float_of(annual, observable_at):
    """보험 플로트 근사 = 보험금 준비금 + 미경과 보험료(버핏이 말한 '잠깐 쥐고 있는 남의 돈'). 하나라도 없으면 None."""
    d = observable_at[:10]
    a, b = pick(annual.get("claimsliab"), d), pick(annual.get("unearned"), d)
    if a is None or b is None or a + b <= 0:
        return None
    return a + b


def roe_of(annual, observable_at):
    """금융주(보험, 은행)용 자기자본이익률 = 순이익 / 자기자본. ROIC가 안 나오는 종목의 대체 지표(문턱 값은 그대로 쓴다). 못 구하면 None."""
    d = observable_at[:10]
    ni, eq = pick(annual.get("ni"), d), pick(annual.get("equity"), d)
    if ni is None or eq is None or eq <= 0:
        return None
    return ni / eq


def main(data_dir):
    data = Path(data_dir)
    with open(data / "out" / "backtest.csv", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    tickers = sorted({r["ticker"] for r in rows})
    ciks = load_cik_map()
    cache = data / "cache" / "facts"
    cache.mkdir(parents=True, exist_ok=True)
    annual, miss = {}, []
    for tk in tickers:
        p = cache / f"{tk.replace('/', '_')}.json"
        if p.exists():
            annual[tk] = json.loads(p.read_text())
            continue
        cik = ciks.get(tk.replace("/", "-").upper())
        if cik is None:
            miss.append(tk)
            continue
        try:
            raw = edgar.http_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json")
            annual[tk] = extract_annual(json.loads(raw.decode("utf-8")))
            p.write_text(json.dumps(annual[tk]))
        except Exception as ex:
            miss.append(tk)
            print(f"[fundamentals] {tk} 실패 {type(ex).__name__}")
    out_rows, seen = [], set()
    for r in rows:
        key = (r["ticker"], r["observable_at"])
        if key in seen or r["ticker"] not in annual:
            continue
        seen.add(key)
        out_rows.append({"ticker": r["ticker"], "observable_at": r["observable_at"], **features(annual[r["ticker"]], r["observable_at"])})
    with open(data / "out" / "fundamentals.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["ticker", "observable_at", "roic", "fcf", "de"])
        w.writeheader()
        w.writerows(out_rows)
    print(f"재무 확보 {len(annual)}개, 못 구한 티커 {len(miss)}개")
    return out_rows
