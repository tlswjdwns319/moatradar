"""Read-only v2 derivation from point-in-time evidence. No synthetic values."""
from datetime import date
from . import screen_v2 as v2

# SEC SIC is coarse; only unambiguous categories are mapped. No ticker guesses.
SIC = {7372:"software",3674:"semiconductor",2834:"pharma",2836:"pharma",
       5411:"retail",5311:"retail",5331:"retail",4813:"telecom",
       3711:"auto",4911:"utility",4923:"utility",4931:"utility",
       6311:"life_insurance",6331:"property_casualty",6321:"health_insurance",
       6021:"bank",6022:"bank",6035:"bank",6211:"broker",6798:"reit",
       1311:"energy",2911:"energy",4512:"transport",4011:"transport"}

def derive(pack):
    if not isinstance(pack,dict) or pack.get("quant_v2"):
        return pack
    built = v2.stamp(pack.get("built_at"))
    if not built:
        return pack
    items = [i for i in pack.get("items",[]) if isinstance(i,dict) and
             i.get("ticker")==pack.get("ticker") and v2.stamp(i.get("fetched_at")) and
             v2.stamp(i["fetched_at"])<=built]
    classes = [(i,SIC.get(i.get("data",{}).get("sec_sic"))) for i in items
               if i.get("kind")=="financial" and str(i.get("url","")).startswith("https://data.sec.gov/submissions/")]
    classes = [(i,p) for i,p in classes if p]
    if not classes or len({p for _,p in classes})!=1:
        return pack
    source, profile = max(classes,key=lambda x:x[0]["fetched_at"])
    metrics = {}
    def put(key,val,rows,method):
        if key in v2.PROFILES[profile] and v2.number(val):
            metrics[key]={"value":val,"source_ids":[r["source_id"] for r in rows],
                          "observed_at":pack["built_at"],"method":method}
    def annual(fields):
        years={}
        for i in items:
            d=i.get("data") or {}
            if i.get("kind")!="financial" or d.get("mixed_periods"):
                continue
            try:
                start,end=date.fromisoformat(d["period_start"]),date.fromisoformat(d["period_end"])
                fetched=v2.stamp(i["fetched_at"]).date()
                if not 330<=(end-start).days<=380 or end>built.date():
                    continue
                for k in fields:
                    p=d["provenance"][k]
                    if not v2.number(d[k]) or p["form"]!="10-K" or p["start"]!=str(start) or p["end"]!=str(end) or not p["accn"] or not end<=date.fromisoformat(p["filed"])<=fetched:
                        raise ValueError("unaligned")
                if end in years and any(years[end]["data"][k]!=d[k] for k in fields):
                    return []
                years[end]=i
            except (KeyError,TypeError,ValueError):
                continue
        ends=sorted(years)
        if any(not 350<=(b-a).days<=380 for a,b in zip(ends,ends[1:])):
            return []
        return [years[e] for e in ends]
    rows=annual(("cfo","capex"))[-5:]
    if len(rows)==5 and all(r["data"]["capex"]>=0 for r in rows):
        put("fcf_positive_fraction",sum(r["data"]["cfo"]>r["data"]["capex"] for r in rows)/5,rows,"Five consecutive SEC annual CFO less capex")
    rows=annual(("net_income",))[-5:]
    if len(rows)==5:
        put("earnings_positive_fraction",sum(r["data"]["net_income"]>0 for r in rows)/5,rows,"Five consecutive SEC annual net income values")
    rows=annual(("revenue",))[-4:]
    if len(rows)==4 and all(r["data"]["revenue"]>0 for r in rows):
        put("revenue_cagr_pct",100*((rows[-1]["data"]["revenue"]/rows[0]["data"]["revenue"])**(1/3)-1),rows,"Three-year CAGR from four consecutive SEC annual revenues")
    # Only compute from aligned published fiscal periods; never fill absent debt or issuance with zero.
    def supplemental(row, keys):
        end=row["data"]["period_end"]
        start=row["data"]["period_start"]
        matches=[]
        for i in items:
            d=i.get("data") or {}
            if d.get("v2_period_end")!=end or not str(i.get("url","")).startswith("https://data.sec.gov/api/xbrl/companyfacts/"):
                continue
            facts=d.get("v2_facts") or {}
            try:
                for k in keys:
                    p=facts[k]
                    if not v2.number(p["val"]) or p["form"]!="10-K" or p["end"]!=end or not p["accn"] or not date.fromisoformat(end)<=date.fromisoformat(p["filed"])<=v2.stamp(i["fetched_at"]).date():
                        raise ValueError("invalid fact")
                    if k not in {"cash","current_debt","noncurrent_debt","short_borrowings","equity"} and p.get("start")!=start:
                        raise ValueError("different duration")
                matches.append((i,{k:facts[k]["val"] for k in keys}))
            except (KeyError,TypeError,ValueError):
                continue
        if not matches or any(v!=matches[0][1] for _,v in matches):
            return None
        return matches[0]
    rows=annual(("operating_income",))[-1:]
    if rows:
        r=rows[0]; d=r["data"]
        x=supplemental(r,("interest",))
        if x and x[1]["interest"]>0:
            put("interest_cover",d["operating_income"]/x[1]["interest"],[r,x[0]],"SEC annual EBIT divided by reported interest expense")
        x=supplemental(r,("da","cash","current_debt","noncurrent_debt","short_borrowings"))
        if x:
            v=x[1]; ebitda=d["operating_income"]+v["da"]
            if ebitda>0 and all(n>=0 for n in v.values()):
                put("net_debt_ebitda",(v["current_debt"]+v["noncurrent_debt"]+v["short_borrowings"]-v["cash"])/ebitda,[r,x[0]],"SEC reported interest-bearing debt less cash divided by annual EBITDA")
    rows=annual(("net_income",))[-2:]
    if len(rows)==2:
        x,y=[supplemental(r,("equity",)) for r in rows]
        if x and y and min(x[1]["equity"],y[1]["equity"])>0:
            put("roe_pct",100*rows[-1]["data"]["net_income"]/((x[1]["equity"]+y[1]["equity"])/2),rows+[x[0],y[0]],"SEC annual net income divided by average beginning and ending equity")
    rows=annual(("cfo","capex"))[-4:]
    if len(rows)==4:
        x,y=[supplemental(r,("diluted_shares",)) for r in (rows[0],rows[-1])]
        if x and y and min(x[1]["diluted_shares"],y[1]["diluted_shares"])>0:
            first,last=[(r["data"]["cfo"]-r["data"]["capex"])/s[1]["diluted_shares"] for r,s in ((rows[0],x),(rows[-1],y))]
            if first>0 and last>0 and all(r["data"]["capex"]>=0 for r in rows):
                put("per_share_fcf_cagr_pct",100*((last/first)**(1/3)-1),rows+[x[0],y[0]],"Three-year CAGR of annual CFO less capex per diluted weighted-average share")
    rows=annual(("net_income",))[-4:]
    if len(rows)==4:
        x,y=[supplemental(r,("diluted_eps",)) for r in (rows[0],rows[-1])]
        if x and y and min(x[1]["diluted_eps"],y[1]["diluted_eps"])>0:
            put("eps_cagr_pct",100*((y[1]["diluted_eps"]/x[1]["diluted_eps"])**(1/3)-1),rows+[x[0],y[0]],"Three-year CAGR of SEC annual diluted EPS")
    return dict(pack,quant_v2={"profile":profile,"classification_source_ids":[source["source_id"]],"metrics":metrics})
