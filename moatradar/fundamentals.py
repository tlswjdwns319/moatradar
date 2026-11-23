"""SEC XBRL ���� �繫(10-K)�� ǰ�� ��ǥ�� �����. ������(filed) ���� ���� ���� �� ����(������ ����).
�� ���ϴ� ���� ��� �ΰ�(���� �� ��) ��Ģ���� ���� �Ǽ��� ����.

��ǥ(���� ������ �ʿ� ���� ��)
- roic: �������� x (1 - 21%) / (�ں� + ��ä - ����)
- fcf: ���������帧 - ��������
- de: ��ä / �ں�
"""
import csv
import json
from datetime import date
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
    "rev": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"],
}
MERGE = {"rev"}  # ȸ����� �������� �������� �±װ� �ٲ�� �׸��� �±׸� ��ģ��
UNIT = {"shares": "shares"}
FLOW_KEYS = {"op", "cfo", "capex", "shares", "rev"}
CACHE_SCHEMA = 2


def _annual_duration(item):
    """A 10-K also contains quarterly facts; require a full fiscal year."""
    try:
        days = (date.fromisoformat(item["end"]) - date.fromisoformat(item["start"])).days
    except (KeyError, TypeError, ValueError):
        return False
    return 300 <= days <= 380


def load_cik_map():
    data = json.loads(edgar.http_get("https://www.sec.gov/files/company_tickers.json").decode("utf-8"))
    return {v["ticker"].upper(): int(v["cik_str"]) for v in data.values()}


def extract_annual(facts_json):
    """companyfacts JSON���� ���� 10-K ���� �̾� {Ű: [{end, filed, val}]}��. �뷮�� �ٿ� ĳ���Ѵ�."""
    usg = facts_json.get("facts", {}).get("us-gaap", {})
    out = {}
    for key, tags in TAGS.items():
        merged = []
        for tag in tags:
            items = usg.get(tag, {}).get("units", {}).get(UNIT.get(key, "USD"), [])
            rows = [{"end": i["end"], "filed": i["filed"], "val": i["val"]}
                    for i in items if i.get("form") == "10-K" and i.get("fp") == "FY"
                    and (key not in FLOW_KEYS or _annual_duration(i))]
            if rows and key not in MERGE:
                out[key] = sorted(rows, key=lambda r: (r["end"], r["filed"]))
                break
            merged += rows
        if key in MERGE and merged:
            out[key] = sorted(merged, key=lambda r: (r["end"], r["filed"]))
    return out


def pick(rows, event_date):
    """������(filed)�� event_date���� ������ �ռ� �� �� ���� �ֱ� �Ⱓ �� ��. ������ ������ �� ������ �̹� ���� ������ ��."""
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
            cached = json.loads(p.read_text())
            if cached.get("schema_version") == CACHE_SCHEMA and "annual" in cached:
                annual[tk] = cached["annual"]
                continue
        cik = ciks.get(tk.replace("/", "-").upper())
        if cik is None:
            miss.append(tk)
            continue
        try:
            raw = edgar.http_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json")
            annual[tk] = extract_annual(json.loads(raw.decode("utf-8")))
            p.write_text(json.dumps({"schema_version": CACHE_SCHEMA, "annual": annual[tk]}))
        except Exception as ex:
            miss.append(tk)
            print(f"[fundamentals] {tk} ���� {type(ex).__name__}")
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
    print(f"�繫 Ȯ�� {len(annual)}��, �� ���� ƼĿ {len(miss)}��")
    return out_rows

