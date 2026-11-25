"""DART 호출 시험(읽기만). 키는 환경변수 DART_API_KEY에서만 읽고 출력하지 않는다."""
import io
import json
import os
import re
import urllib.parse
import urllib.request
import zipfile

BASE = "https://opendart.fss.or.kr/api/"


def _get(path, params, timeout=40):
    key = os.environ.get("DART_API_KEY", "")
    q = urllib.parse.urlencode(dict(params, crtfc_key=key))
    with urllib.request.urlopen(urllib.request.Request(BASE + path + "?" + q, headers={"User-Agent": "moatradar"}), timeout=timeout) as r:
        return r.read()


def corp_codes():
    """corpCode.xml(zip) -> {종목코드: corp_code} 상장사만."""
    raw = _get("corpCode.xml", {})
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


def financials(corp_code, year, fs_div="CFS"):
    j = json.loads(_get("fnlttSinglAcntAll.json", {"corp_code": corp_code, "bsns_year": str(year), "reprt_code": "11011", "fs_div": fs_div}).decode("utf-8"))
    return j.get("status"), j.get("message"), j.get("list") or []
