"""Additional SEC facts for experimental v2; separate from legacy financial schema."""
from datetime import date
from math import isfinite

TAGS = {
 "sbc":("ShareBasedCompensation",),
 "da":("DepreciationDepletionAndAmortization","DepreciationDepletionAndAmortizationPropertyPlantAndEquipment"),
 "interest":("InterestExpense","InterestAndDebtExpense"),
 "repurchase":("PaymentsForRepurchaseOfCommonStock",),
 "issuance":("ProceedsFromIssuanceOfCommonStock",),
 "diluted_eps":("EarningsPerShareDiluted",),
 "diluted_shares":("WeightedAverageNumberOfDilutedSharesOutstanding",),
 "cash":("CashAndCashEquivalentsAtCarryingValue",),
 "current_debt":("LongTermDebtCurrent",),
 "noncurrent_debt":("LongTermDebtNoncurrent",),
 "short_borrowings":("ShortTermBorrowings",),
 "equity":("StockholdersEquity",),
}
INSTANT={"cash","current_debt","noncurrent_debt","short_borrowings","equity"}

def parse(j,ticker,fetched_at):
    from .evidence import make_item
    gaap=(j.get("facts") or {}).get("us-gaap") or {}
    at=date.fromisoformat(fetched_at[:10])
    out={}
    for name,tags in TAGS.items():
        unit="USD/shares" if name=="diluted_eps" else "shares" if name=="diluted_shares" else "USD"
        for tag in tags:
            for row in (gaap.get(tag,{}).get("units",{}).get(unit,[])):
                try:
                    end=date.fromisoformat(row["end"]); filed=date.fromisoformat(row["filed"])
                    if not end<=filed<=at or row.get("form")!="10-K" or not row.get("accn") or type(row["val"]) not in (float,int) or not isfinite(row["val"]):
                        continue
                    if name not in INSTANT and not 330<=(end-date.fromisoformat(row["start"])).days<=380:
                        continue
                    k=(str(end),name)
                    old=out.get(k)
                    if old is None or row["filed"]>old["filed"]:
                        out[k]=dict(row,tag=tag)
                except (KeyError,TypeError,ValueError):
                    continue
    periods=sorted({k[0] for k in out},reverse=True)[:5]
    result=[]
    cik=str(j.get("cik","")).lstrip("0")
    if not cik.isdigit(): return result
    for end in periods:
        facts={k[1]:v for k,v in out.items() if k[0]==end}
        result.append(make_item("financial",ticker,"sec-v2-"+end,"SEC supplemental annual facts "+end,
            "https://data.sec.gov/api/xbrl/companyfacts/CIK"+cik.zfill(10)+".json",
            max(v["filed"] for v in facts.values()),fetched_at,{"v2_period_end":end,"v2_facts":facts}))
    return result
