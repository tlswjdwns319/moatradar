"""증거 팩: 시장, 재무, 공시, 뉴스를 같은 모양의 증거 항목으로 만든다.
분석과 결정의 source_ids는 여기서 만든 source_id만 가리킬 수 있다. 증거가 없는 근거는 검증기에서 걸린다.
네트워크 호출은 주입식이라 파서는 오프라인으로 시험하고, 실제 수집은 Actions에서만 돈다.
뉴스는 제목과 링크만 저장한다(본문 복제 금지). 요약이 아니라 출처를 남기는 용도다."""
import hashlib
import json
import os
import re
import xml.etree.ElementTree as ET
from datetime import date, timezone
from email.utils import parsedate_to_datetime

KINDS = ("market", "financial", "filing", "news")


def source_id(kind, ticker, key):
    return "src-" + hashlib.sha256(f"{kind}|{ticker}|{key}".encode("utf-8")).hexdigest()[:16]


def make_item(kind, ticker, key, title, url, published_at, fetched_at, data=None):
    """verified는 항상 false로 시작한다. 사람이 아니라 교차검증(다른 AI의 재확인)이 true로 올린다."""
    if kind in ("financial", "market"):
        revision = json.dumps({"data": data or {}, "published_at": published_at, "url": url},
                              sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        key = key + "-" + hashlib.sha256(revision.encode("utf-8")).hexdigest()[:16]
    return {"source_id": source_id(kind, ticker, key), "kind": kind, "ticker": ticker, "title": title, "url": url,
            "published_at": published_at, "fetched_at": fetched_at, "data": data or {}, "verified": False}


def validate_item(i):
    err = []
    if not isinstance(i, dict):
        return ["객체가 아님"]
    for k in ("source_id", "kind", "ticker", "title", "fetched_at"):
        if not i.get(k):
            err.append(f"필수 필드 없음: {k}")
    if i.get("kind") not in KINDS:
        err.append("kind 오류")
    if i.get("kind") in ("filing", "news") and not str(i.get("url", "")).startswith("https://"):
        err.append("공시와 뉴스는 https 출처 링크가 필요")
    if i.get("kind") == "news" and len(str(i.get("title", ""))) > 300:
        err.append("뉴스 제목이 비정상적으로 김(본문 복제 의심)")
    if i.get("kind") == "news" and i.get("data"):
        err.append("뉴스에는 본문 데이터를 저장하지 않는다")
    if not isinstance(i.get("verified"), bool):
        err.append("verified는 bool")
    return err


def _iso(s):
    try:
        return parsedate_to_datetime(s).astimezone(timezone.utc).isoformat() if s else None
    except (TypeError, ValueError):
        return None


def parse_news_rss(xml_text, ticker, fetched_at, limit=15):
    """야후 파이낸스 RSS. 제목과 링크, 시각만 남긴다."""
    out = []
    root = ET.fromstring(xml_text)
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        if not title or not link.startswith("https://"):
            continue
        out.append(make_item("news", ticker, link, title[:300], link, _iso(it.findtext("pubDate")), fetched_at))
        if len(out) >= limit:
            break
    return out


def parse_sec_filings(j, ticker, fetched_at, forms=("10-K", "10-Q", "8-K", "20-F", "6-K"), limit=10):
    """SEC submissions JSON(최근 공시)에서 주요 양식만."""
    cik = str(int(j["cik"])) if j.get("cik") else None
    rec = ((j.get("filings") or {}).get("recent")) or {}
    out = []
    for form, date, acc, doc in zip(rec.get("form", []), rec.get("filingDate", []), rec.get("accessionNumber", []), rec.get("primaryDocument", [])):
        if form not in forms or not cik:
            continue
        url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{doc}"
        out.append(make_item("filing", ticker, acc, f"{form} {date}", url, date, fetched_at, {"form": form}))
        if len(out) >= limit:
            break
    if str(j.get("sic","")).isdigit() and cik:
        out.append(make_item("financial", ticker, "sec-sic", "SEC industry classification", f"https://data.sec.gov/submissions/CIK{cik.zfill(10)}.json", None, fetched_at, {"sec_sic": int(j["sic"])}))
    return out


def parse_dart_filings(j, ticker, fetched_at, limit=15):
    """DART 공시 목록 JSON(list)."""
    if j.get("status") not in ("000", None):
        return []
    out = []
    for r in (j.get("list") or [])[:limit]:
        no, nm, dt = r.get("rcept_no"), r.get("report_nm"), r.get("rcept_dt")
        if not no or not nm:
            continue
        d = f"{dt[:4]}-{dt[4:6]}-{dt[6:8]}" if dt and len(dt) == 8 else None
        out.append(make_item("filing", ticker, no, f"{nm.strip()} {d or ''}".strip(), f"https://dart.fss.or.kr/dsp/viewer.do?rcpNo={no}", d, fetched_at,
                             {"form": nm.strip()}))
    return out


def _dnum(x):
    try:
        return float(str(x).replace(",", ""))
    except (ValueError, TypeError):
        return None


def parse_dart_facts(j, ticker, fetched_at):
    """DART 연간 재무(fnlttSinglAcntAll)와 주식 총수(stockTotqySttus)를 재무 항목으로. 입력: {"year", "fin_rows", "shares_rows", "fs_div"}.
    연간 보고서 한 번에 당기, 전기, 전전기 3개 연도가 들어 있어 추세(마진, 성장)를 볼 수 있다. 못 찾은 값은 비워 두고 추정하지 않는다.
    주식수는 보통주 발행총수에서 자기주식을 뺀 값(유통 기준)과 발행총수를 둘 다 적는다."""
    from . import krfin
    year = j.get("year")
    out = []
    years = krfin.extract(j.get("fin_rows") or [], year) if year else {}
    def filing_meta(rows):
        receipts = sorted({str(r["rcept_no"]) for r in rows if r.get("rcept_no")})
        dates = [str(r["rcept_dt"]) for r in rows if r.get("rcept_dt")]
        published = max(dates, default=None)
        if published and re.fullmatch(r"\d{8}", published):
            published = f"{published[:4]}-{published[4:6]}-{published[6:8]}"
        url = f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={receipts[0]}" if len(receipts) == 1 else None
        return published, url, {"rcept_nos": receipts, "corp_code": j.get("corp_code"), "reprt_code": j.get("reprt_code", "11011")}
    if years:
        last = max(years)
        published, url, meta = filing_meta(j.get("fin_rows") or [])
        out.append(make_item("financial", ticker, f"dart-facts-{last}", f"연간 재무 {last} (DART 사업보고서, 원화)", url, published, fetched_at,
                             {"currency": "KRW", "fs_div": j.get("fs_div"), "last_year": last, "years": {str(y): v for y, v in sorted(years.items())}, "period_end": f"{last}-12-31", **meta,
                              **({"cfs_status": j["cfs_status"]} if j.get("cfs_status") else {})}))
    for r in j.get("shares_rows") or []:
        if str(r.get("se", "")).replace(" ", "") in ("보통주", "보통주식"):
            issued, treas = _dnum(r.get("istc_totqy")), _dnum(r.get("tesstk_co"))
            if issued and issued > 0:
                asof = str(r.get("stlm_dt") or "")[:10] or None
                published, url, meta = filing_meta([r])
                out.append(make_item("financial", ticker, f"dart-shares-{asof or year}", f"보통주 주식수 {asof or year} (DART)", url, published, fetched_at,
                                     {"currency": "KRW", "shares_issued": issued, "treasury_shares": treas, "shares_outstanding": issued - treas if treas is not None and 0 <= treas <= issued else None, "shares_as_of": asof, **meta}))
            break
    return out


FACT_TAGS = {"revenue": ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet"),
             "operating_income": ("OperatingIncomeLoss",), "net_income": ("NetIncomeLoss", "ProfitLoss"),
             "cfo": ("NetCashProvidedByUsedInOperatingActivities",), "capex": ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"),
             "equity": ("StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"), "assets": ("Assets",), "liabilities": ("Liabilities",)}


DURATION_FIELDS = ("revenue", "operating_income", "net_income", "cfo", "capex")


def _duration(u):
    try:
        return (date.fromisoformat(u["end"]) - date.fromisoformat(u["start"])).days
    except (KeyError, TypeError, ValueError):
        return None


def _sec_rows(gaap, name, form):
    rows = []
    for tag in FACT_TAGS[name]:
        for u in ((gaap.get(tag) or {}).get("units") or {}).get("USD", []):
            if u.get("form") == form and u.get("end") and u.get("val") is not None:
                rows.append(dict(u, tag=tag))
    return rows


def _provenance(u):
    return {k: u.get(k) for k in ("tag", "start", "end", "filed", "accn", "form")}


def _sec_url(j, rows):
    cik = str(j.get("cik") or "").lstrip("0")
    accns = {r.get("accn") for r in rows if r.get("accn")}
    if not cik or len(accns) != 1:
        return None
    accn = next(iter(accns))
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn.replace('-', '')}/"


def _published(rows):
    return max((u["filed"] for u in rows if u.get("filed")), default=None)


def _sec_annual_item(j, ticker, fetched_at, candidates, start, end):
    vals, selected = {}, {}
    for name, rows in candidates.items():
        aligned = [u for u in rows if u["end"] == end
                   and (name not in DURATION_FIELDS or u.get("start") == start)]
        best = max(aligned, key=lambda u: (u.get("filed", ""), -FACT_TAGS[name].index(u["tag"])), default=None)
        vals[name] = best["val"] if best else None
        if best:
            selected[name] = best
    data = dict(vals, period_start=start, period_end=end, mixed_periods=False,
                missing_fields=[name for name in FACT_TAGS if name not in selected],
                provenance={name: _provenance(u) for name, u in selected.items()})
    rows = list(selected.values())
    return make_item("financial", ticker, f"sec-facts-{end}", f"연간 재무 {end} (SEC 10-K)",
                     _sec_url(j, rows), _published(rows), fetched_at, data)


def _sec_annual_candidates(j):
    gaap = ((j.get("facts") or {}).get("us-gaap")) or {}
    return {name: [u for u in _sec_rows(gaap, name, "10-K")
                   if u.get("fp") == "FY" and (name not in DURATION_FIELDS
                       or (_duration(u) is not None and 300 <= _duration(u) <= 380))]
            for name in FACT_TAGS}


def parse_sec_facts(j, ticker, fetched_at):
    """Choose one annual period across all aliases; never substitute an older metric."""
    candidates = _sec_annual_candidates(j)
    flows = [u for name in DURATION_FIELDS for u in candidates[name]]
    if not flows:
        return []
    anchor = max(flows, key=lambda u: (u["end"], -date.fromisoformat(u["start"]).toordinal()))
    return [_sec_annual_item(j, ticker, fetched_at, candidates, anchor["start"], anchor["end"])]


def parse_sec_history(j, ticker, fetched_at, years=3):
    """최근 완결 회계연도 최대 years개를 연도마다 별도 재무 항목으로(최신 먼저). 각 항목은 한 기간(start, end)에 정렬된 값과 출처만 담고,
    첫 항목은 parse_sec_facts와 같다. 연도 사이를 메우거나 다른 기간 값으로 대체하지 않는다(누락은 missing_fields)."""
    candidates = _sec_annual_candidates(j)
    periods = {}
    for name in DURATION_FIELDS:
        for u in candidates[name]:
            cur = periods.get(u["end"])
            if cur is None or u["start"] < cur:
                periods[u["end"]] = u["start"]
    out = []
    for end in sorted(periods, reverse=True)[:years]:
        out.append(_sec_annual_item(j, ticker, fetched_at, candidates, periods[end], end))
    return out


def parse_sec_extra(j, ticker, fetched_at):
    """Keep all YTD flow metrics on the same start/end, with filing provenance."""
    facts = j.get("facts") or {}
    shares = (((facts.get("dei") or {}).get("EntityCommonStockSharesOutstanding") or {}).get("units") or {}).get("shares", [])
    sh = max((u for u in shares if u.get("end") and u.get("val") is not None),
             key=lambda u: (u["end"], u.get("filed", "")), default=None)
    # 주식 종류가 여럿인 회사는 dei 합계가 옛날에서 멈춘다. 연간 보고 주기를 넘긴 값은 싣지 않는다.
    if sh and (date.fromisoformat(fetched_at[:10]) - date.fromisoformat(sh["end"])).days > 400:
        sh = None
    gaap = facts.get("us-gaap") or {}
    candidates = {name: [u for u in _sec_rows(gaap, name, "10-Q")
                          if _duration(u) is not None and 0 < _duration(u) <= 380]
                  for name in DURATION_FIELDS}
    flows = [u for rows in candidates.values() for u in rows]
    anchor = max(flows, key=lambda u: (u["end"], -date.fromisoformat(u["start"]).toordinal()), default=None)
    ytd, selected = {}, {}
    if anchor:
        for name, rows in candidates.items():
            aligned = [u for u in rows if (u.get("start"), u["end"]) == (anchor["start"], anchor["end"])]
            best = max(aligned, key=lambda u: (u.get("filed", ""), -FACT_TAGS[name].index(u["tag"])), default=None)
            if best:
                ytd[name] = {k: best[k] for k in ("val", "start", "end")}
                selected[name] = best
    if not sh and not ytd:
        return []
    end = anchor["end"] if anchor else sh["end"]
    rows = list(selected.values()) + ([sh] if sh else [])
    return [make_item("financial", ticker, f"sec-extra-{end}", f"주식수와 최근 10-Q 누계 {end} (SEC)",
                      _sec_url(j, rows) or (_sec_url(j, [sh]) if sh else None), _published(rows), fetched_at,
                      {"shares_outstanding": sh["val"] if sh else None,
                       "shares_as_of": sh["end"] if sh else None,
                       "shares_provenance": _provenance(sh) if sh else None,
                       "ytd_quarter_end": anchor["end"] if anchor else None, "ytd": ytd,
                       "provenance": {name: _provenance(u) for name, u in selected.items()}})]


def market_item(ticker, summary, fetched_at):
    """market.parse_summary 결과를 증거 항목으로."""
    return make_item("market", ticker, summary.get("last_date", ""), f"시세 요약 {summary.get('last_date')}", None, summary.get("last_date"), fetched_at, summary)


def build_pack(ticker, items, now):
    seen, out = set(), []
    for i in sorted(items, key=lambda x: x.get("published_at") or "", reverse=True):
        if i["source_id"] in seen:
            continue
        seen.add(i["source_id"])
        out.append(i)
    return {"ticker": ticker, "built_at": now.isoformat(), "items": out}


def validate_pack(p):
    err = []
    if not isinstance(p, dict) or not p.get("ticker") or not isinstance(p.get("items"), list):
        return ["팩 구조 오류"]
    ids = set()
    for n, i in enumerate(p["items"]):
        err += [f"항목 {n}: {e}" for e in validate_item(i)]
        if i.get("ticker") != p["ticker"]:
            err.append(f"항목 {n}: 다른 종목 증거")
        if i.get("source_id") in ids:
            err.append(f"항목 {n}: source_id 중복")
        ids.add(i.get("source_id"))
    return err


def save_pack(root, date, pack):
    d = os.path.join(root, "evidence", date)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, re.sub(r"[^A-Za-z0-9._-]", "_", pack["ticker"]) + ".json")
    # Preserve every referenced observation, including same-day retries/partial failures.
    old = {"items": []}
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            old = json.load(f)
    merged = {i["source_id"]: i for i in old["items"]}
    for item in pack["items"]:
        prior = merged.get(item["source_id"])
        if prior is not None:
            stable = lambda i: {k: v for k, v in i.items() if k != "fetched_at"}
            if stable(prior) != stable(item):
                if item.get("kind") == "news":                       # 뉴스 제목은 사후에 고쳐질 수 있고 분석 근거가 아니다. 처음 본 내용을 유지하고 수집은 계속한다
                    continue
                raise ValueError(f"동일 source_id 내용 변경 거부: {item.get('kind')} {item.get('ticker')} {item.get('source_id')}")
        else:
            merged[item["source_id"]] = item
    saved = dict(pack, items=list(merged.values()))
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(saved, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, p)
    return p


def known_ids(root):
    """저장된 모든 증거의 source_id 집합과 항목."""
    out = {}
    base = os.path.join(root, "evidence")
    if not os.path.isdir(base):
        return out
    for day in sorted(os.listdir(base)):
        for fn in sorted(os.listdir(os.path.join(base, day))):
            if fn.endswith(".json"):
                with open(os.path.join(base, day, fn), encoding="utf-8") as f:
                    items = json.load(f).get("items", [])
                for i in items:
                    out[i["source_id"]] = i
    return out


def missing_sources(source_ids, known):
    return sorted(s for s in set(source_ids) if s not in known)


def has_primary_evidence(source_ids, known):
    """뉴스 제목은 분석 근거가 아니라 링크 확인 대상이다. 근거에는 시세, 재무, 공시 중 하나 이상이 있어야 한다(뉴스만으로는 불가)."""
    return any((known.get(s) or {}).get("kind") in ("market", "financial", "filing") for s in source_ids)


def collect(ticker, market, fetchers, now):
    """fetchers: {"news": f(ticker)->xml, "filings": f(ticker)->json, "facts": f(ticker)->json, "summary": f(ticker)->dict}. 하나 실패해도 나머지는 계속.
    반환: (pack, errors). 실패는 숨기지 않고 errors에 남긴다."""
    from . import quant_v2_facts
    at = now.isoformat()
    items, errors = [], []
    plan = [("summary", lambda r: [market_item(ticker, r, at)]), ("news", lambda r: parse_news_rss(r, ticker, at)),
            ("facts", lambda r: (parse_sec_history(r, ticker, at, years=5) + parse_sec_extra(r, ticker, at) + quant_v2_facts.parse(r, ticker, at)) if market != "KR" else parse_dart_facts(r, ticker, at)),
            ("filings", lambda r: parse_sec_filings(r, ticker, at) if market == "US" else parse_dart_filings(r, ticker, at)),
            ("kr_history", lambda r: [i for p in r for i in parse_dart_facts(p,ticker,at)]),
            ("kr_industry", lambda r: [make_item("financial",ticker,"dart-industry","DART industry classification","https://opendart.fss.or.kr/guide/main.do",None,at,r)])]
    for name, parse in plan:
        f = fetchers.get(name)
        if not f:
            continue
        try:
            items += parse(f(ticker))
        except Exception as e:
            errors.append(f"{ticker} {name} {type(e).__name__}")
    return build_pack(ticker, items, now), errors
