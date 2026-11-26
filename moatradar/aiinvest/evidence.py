"""증거 팩: 시장, 재무, 공시, 뉴스를 같은 모양의 증거 항목으로 만든다.
분석과 결정의 source_ids는 여기서 만든 source_id만 가리킬 수 있다. 증거가 없는 근거는 검증기에서 걸린다.
네트워크 호출은 주입식이라 파서는 오프라인으로 시험하고, 실제 수집은 Actions에서만 돈다.
뉴스는 제목과 링크만 저장한다(본문 복제 금지). 요약이 아니라 출처를 남기는 용도다."""
import hashlib
import json
import os
import re
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import parsedate_to_datetime

KINDS = ("market", "financial", "filing", "news")


def source_id(kind, ticker, key):
    return "src-" + hashlib.sha256(f"{kind}|{ticker}|{key}".encode("utf-8")).hexdigest()[:16]


def make_item(kind, ticker, key, title, url, published_at, fetched_at, data=None):
    """verified는 항상 false로 시작한다. 사람이 아니라 교차검증(다른 AI의 재확인)이 true로 올린다."""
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
    if years:
        last = max(years)
        out.append(make_item("financial", ticker, f"dart-facts-{last}", f"연간 재무 {last} (DART 사업보고서, 원화)", None, f"{last}-12-31", fetched_at,
                             {"currency": "KRW", "fs_div": j.get("fs_div"), "last_year": last, "years": {str(y): v for y, v in sorted(years.items())}, "period_end": f"{last}-12-31"}))
    for r in j.get("shares_rows") or []:
        if str(r.get("se", "")).replace(" ", "") in ("보통주", "보통주식"):
            issued, treas = _dnum(r.get("istc_totqy")), _dnum(r.get("tesstk_co")) or 0.0
            if issued and issued > 0:
                asof = str(r.get("stlm_dt") or "")[:10] or None
                out.append(make_item("financial", ticker, f"dart-shares-{asof or year}", f"보통주 주식수 {asof or year} (DART)", None, asof, fetched_at,
                                     {"currency": "KRW", "shares_issued": issued, "treasury_shares": treas, "shares_outstanding": issued - treas, "shares_as_of": asof}))
            break
    return out


FACT_TAGS = {"revenue": ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"),
             "operating_income": ("OperatingIncomeLoss",), "net_income": ("NetIncomeLoss",),
             "cfo": ("NetCashProvidedByUsedInOperatingActivities",), "capex": ("PaymentsToAcquirePropertyPlantAndEquipment",),
             "equity": ("StockholdersEquity",), "assets": ("Assets",), "liabilities": ("Liabilities",)}


def parse_sec_facts(j, ticker, fetched_at):
    """SEC companyfacts에서 최신 연간(10-K) 핵심 수치를 하나의 재무 항목으로. 없는 값은 None으로 두고 추정하지 않는다."""
    gaap = ((j.get("facts") or {}).get("us-gaap")) or {}
    vals, fy_used = {}, set()
    for name, tags in FACT_TAGS.items():
        best = None
        for t in tags:
            for u in ((gaap.get(t) or {}).get("units") or {}).get("USD", []):
                if u.get("form") == "10-K" and u.get("fp") == "FY" and u.get("end"):
                    if best is None or u["end"] > best["end"] or (u["end"] == best["end"] and u.get("filed", "") > best.get("filed", "")):
                        best = u
            if best:
                break
        vals[name] = best["val"] if best else None
        if best:
            fy_used.add(best["end"])
    if not fy_used:
        return []
    end = max(fy_used)
    mixed = len(fy_used) > 1                       # 항목마다 기준일이 다르면 표시한다(서로 다른 해를 섞어 비율을 내지 않기 위해)
    return [make_item("financial", ticker, f"sec-facts-{end}", f"연간 재무 {end} (SEC 10-K)", None, end, fetched_at,
                      dict(vals, period_end=end, mixed_periods=mixed))]


def parse_sec_extra(j, ticker, fetched_at):
    """SEC companyfacts에서 (1) 최신 발행주식수(dei)와 (2) 가장 최근 10-Q의 누계 수치를 항목 하나로. 시총 대비 현금흐름(주식수 x 종가)과 최근 사업 추세를 검증하려는 용도다.
    누계(YTD)는 start와 end를 같이 적어 연간 수치와 섞어 쓰지 못하게 한다. 없는 값은 None으로 두고 추정하지 않는다."""
    facts = j.get("facts") or {}
    sh = None
    for u in ((((facts.get("dei") or {}).get("EntityCommonStockSharesOutstanding")) or {}).get("units") or {}).get("shares", []):
        if u.get("end") and (sh is None or (u["end"], u.get("filed", "")) > (sh["end"], sh.get("filed", ""))):
            sh = u
    gaap = facts.get("us-gaap") or {}
    q_end = None
    for tags in FACT_TAGS.values():
        for t in tags:
            for u in ((gaap.get(t) or {}).get("units") or {}).get("USD", []):
                if u.get("form") == "10-Q" and u.get("end") and u.get("start") and (q_end is None or u["end"] > q_end):
                    q_end = u["end"]
    ytd = {}
    if q_end:
        for name, tags in FACT_TAGS.items():
            best = None
            for t in tags:
                for u in ((gaap.get(t) or {}).get("units") or {}).get("USD", []):
                    if u.get("form") == "10-Q" and u.get("end") == q_end and u.get("start") and (best is None or (u["end"], u["start"], u.get("filed", "")) > (best["end"], best["start"], best.get("filed", ""))):
                        best = u
                if best:
                    break
            if best and name in ("revenue", "operating_income", "net_income", "cfo", "capex"):    # 기간 흐름 항목만(잔액 항목은 제외)
                ytd[name] = {"val": best["val"], "start": best["start"], "end": best["end"]}
    if not sh and not ytd:
        return []
    end = q_end or sh["end"]
    return [make_item("financial", ticker, f"sec-extra-{end}", f"주식수와 최근 10-Q 누계 {end} (SEC)", None, end, fetched_at,
                      {"shares_outstanding": sh["val"] if sh else None, "shares_as_of": sh["end"] if sh else None, "ytd_quarter_end": q_end, "ytd": ytd})]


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
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(pack, f, ensure_ascii=False, indent=1, sort_keys=True)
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
                for i in json.load(open(os.path.join(base, day, fn), encoding="utf-8")).get("items", []):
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
    at = now.isoformat()
    items, errors = [], []
    plan = [("summary", lambda r: [market_item(ticker, r, at)]), ("news", lambda r: parse_news_rss(r, ticker, at)),
            ("facts", lambda r: (parse_sec_facts(r, ticker, at) + parse_sec_extra(r, ticker, at)) if market != "KR" else parse_dart_facts(r, ticker, at)),
            ("filings", lambda r: parse_sec_filings(r, ticker, at) if market == "US" else parse_dart_filings(r, ticker, at))]
    for name, parse in plan:
        f = fetchers.get(name)
        if not f:
            continue
        try:
            items += parse(f(ticker))
        except Exception as e:
            errors.append(f"{ticker} {name} {type(e).__name__}")
    return build_pack(ticker, items, now), errors
