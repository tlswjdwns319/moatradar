"""DART 호출 시험(읽기만). 키는 환경변수 DART_API_KEY에서만 읽고 출력하지 않는다."""
import io
import json
import os
import re
import time
import urllib.parse
import urllib.request
import zipfile

BASE = "https://opendart.fss.or.kr/api/"


def _get(path, params, timeout=40):
    key = os.environ.get("DART_API_KEY", "")
    q = urllib.parse.urlencode(dict(params, crtfc_key=key))
    with urllib.request.urlopen(urllib.request.Request(BASE + path + "?" + q, headers={"User-Agent": "moatradar"}), timeout=timeout) as r:
        return r.read()


def corp_codes(sleep=time.sleep):
    """corpCode.xml(zip) -> {종목코드: corp_code} 상장사만.
    이 호출 하나가 실패하면 증거 수집 전체가 중단되므로 접속 오류는 3번까지 다시 시도한다. 그래도 안 되면 그대로 실패한다."""
    for attempt in range(3):
        try:
            raw = _get("corpCode.xml", {})
            break
        except OSError:                                    # URLError와 TimeoutError 포함
            if attempt == 2:
                raise
            sleep(20 * (attempt + 1))
    if raw[:2] != b"PK":
        raise RuntimeError("corpCode 응답이 zip이 아님: " + raw[:120].decode("utf-8", "replace"))
    xml = zipfile.ZipFile(io.BytesIO(raw)).read("CORPCODE.xml").decode("utf-8")
    out = {}
    for m in re.finditer(r"<list>(.*?)</list>", xml, re.S):
        b = m.group(1)
        sc = re.search(r"<stock_code>\s*(\d{6})\s*</stock_code>", b)
        cc = re.search(r"<corp_code>(\d+)</corp_code>", b)
        if sc and cc:
            out[sc.group(1)] = cc.group(1)
    return out


def financials(corp_code, year, fs_div="CFS", reprt_code="11011"):
    """reprt_code: 11011 사업보고서, 11014 3분기, 11012 반기, 11013 1분기."""
    j = json.loads(_get("fnlttSinglAcntAll.json", {"corp_code": corp_code, "bsns_year": str(year), "reprt_code": reprt_code, "fs_div": fs_div}).decode("utf-8"))
    return j.get("status"), j.get("message"), j.get("list") or []


def shares(corp_code, year):
    """주식 총수 현황(보통주 발행총수, 자기주식). 시총 = 주식수 x 종가 검증용."""
    j = json.loads(_get("stockTotqySttus.json", {"corp_code": corp_code, "bsns_year": str(year), "reprt_code": "11011"}).decode("utf-8"))
    return j.get("status"), j.get("list") or []


def annual_facts(corp_code, now_year):
    """가장 최근 사업보고서 재무(연결 우선, 없으면 별도)와 주식수. 최근 연도부터 2개 연도까지 내려가며 처음 데이터가 있는 해를 쓴다.
    반환: evidence.parse_dart_facts 입력 형식. 실패는 예외로 올려 증거 수집 오류에 남긴다."""
    for yr in (now_year - 1, now_year - 2):
        for div in ("CFS", "OFS"):
            status, _msg, rows = financials(corp_code, yr, div)
            if div == "CFS":
                cfs_status = status
            if rows:
                st, srows = shares(corp_code, yr)
                out = {"year": yr, "fs_div": div, "fin_rows": rows, "shares_rows": srows if st == "000" else []}
                if div == "OFS":
                    out["cfs_status"] = cfs_status
                return out
    raise RuntimeError("DART 재무 없음")


def corp_names():
    """corpCode.xml -> {종목코드: 회사명} 상장사만."""
    raw = _get("corpCode.xml", {})
    if raw[:2] != b"PK":
        raise RuntimeError("corpCode 응답이 zip이 아님")
    xml = zipfile.ZipFile(io.BytesIO(raw)).read("CORPCODE.xml").decode("utf-8")
    out = {}
    for m in re.finditer(r"<list>(.*?)</list>", xml, re.S):
        b = m.group(1)
        sc = re.search(r"<stock_code>\s*(\d{6})\s*</stock_code>", b)
        nm = re.search(r"<corp_name>(.*?)</corp_name>", b)
        if sc and nm:
            out[sc.group(1)] = nm.group(1).strip()
    return out


def filings(corp_code, bgn, end, page_count=100):
    j = json.loads(_get("list.json", {"corp_code": corp_code, "bgn_de": bgn, "end_de": end, "page_count": page_count}).decode("utf-8"))
    return j.get("status"), j.get("list") or []


def _with_annual_filing_dates(corp_code, record):
    """Join actual disclosure dates by receipt number; preserve rows on lookup failure."""
    fields = ("fin_rows", "shares_rows")
    receipts = {str(row["rcept_no"]) for key in fields for row in record.get(key, [])
                if row.get("rcept_no") and not row.get("rcept_dt")}
    if not receipts:
        return record
    year = record["year"] + 1
    try:
        response = json.loads(_get("list.json", {
            "corp_code": corp_code, "bgn_de": f"{year}0101", "end_de": f"{year}1231",
            "pblntf_detail_ty": "A001", "page_count": 100,
        }).decode("utf-8"))
    except (OSError, ValueError):
        return record
    if response.get("status") != "000":
        return record
    matches = {}
    for entry in response.get("list") or []:
        receipt, day = str(entry.get("rcept_no", "")), str(entry.get("rcept_dt", ""))
        if receipt not in receipts or not re.fullmatch(r"[0-9]{8}", day):
            continue
        matches.setdefault(receipt, set()).add(day)

    def dated(row):
        dates = matches.get(str(row.get("rcept_no")), set())
        if row.get("rcept_dt") or len(dates) != 1:
            return row
        return {**row, "rcept_dt": next(iter(dates))}

    return {**record, **{key: [dated(row) for row in record.get(key, [])] for key in fields}}


def v2_history(corp_code, now_year):
    """Separate historical observations; retain actual filing receipts and accounting scope."""
    latest=annual_facts(corp_code,now_year)
    yr,div=latest["year"],latest["fs_div"]
    out=[latest]
    try:
        status, _, rows = financials(corp_code, yr - 3, div)
    except (OSError, ValueError):
        status, rows = None, []
    if status == "000" and rows:
        out.append({"year":yr-3,"fs_div":div,"fin_rows":rows,"shares_rows":[]})
    return [_with_annual_filing_dates(corp_code, record) for record in out]

def industry(corp_code):
    j=json.loads(_get("company.json",{"corp_code":corp_code}).decode("utf-8"))
    if j.get("status")!="000" or not j.get("induty_code"):
        raise ValueError("DART industry unavailable")
    return {"induty_code":str(j["induty_code"]),"corp_code":corp_code}
