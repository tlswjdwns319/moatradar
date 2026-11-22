"""SEC EDGAR 접근. 실패하면 예외를 던진다. 기본값이나 추정치로 때우지 않는다."""
import json
import os
import re
import time
import urllib.error
import urllib.request

BERKSHIRE_CIK = 1067983

# 13F 정보표가 XML로 바뀐 건 2013-05-20 이후 공시부터다(SEC 13F FAQ로 확인).
# 따라서 기준분기 2013-06-30 이상만 수집한다. 그 이전은 텍스트라 파싱 대상이 아님.
MIN_REPORT_DATE = "2013-06-30"

_MIN_INTERVAL = 0.2  # SEC 한도는 초당 10회. 여유 있게 5회.
_last_request = 0.0


class FetchError(RuntimeError):
    pass


def _user_agent():
    ua = os.environ.get("SEC_USER_AGENT", "").strip()
    if "@" not in ua:
        raise FetchError("SEC_USER_AGENT 환경변수에 이름과 이메일이 필요함. 예: 'MoatRadar you@example.com'")
    return ua


def http_get(url, retries=3):
    global _last_request
    last_err = None
    for i in range(retries):
        wait = _MIN_INTERVAL - (time.monotonic() - _last_request)
        if wait > 0:
            time.sleep(wait)
        _last_request = time.monotonic()
        req = urllib.request.Request(
            url, headers={"User-Agent": _user_agent(), "Accept-Encoding": "identity"}
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (429, 500, 502, 503, 504):
                time.sleep(2 ** (i + 1))
                continue
            raise FetchError(f"HTTP {e.code}: {url}") from e
        except (urllib.error.URLError, TimeoutError) as e:
            last_err = e
            time.sleep(2 ** (i + 1))
    raise FetchError(f"요청 {retries}회 실패: {url} ({last_err})")


def normalize_acceptance(s):
    """'2024-05-15T16:13:37.000Z' -> '2024-05-15T16:13:37Z' (UTC, 사전식 비교 가능한 형태)"""
    if not s:
        raise FetchError("acceptanceDateTime 없음. 공시 시각을 모르면 룩어헤드를 막을 수 없어서 중단.")
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?Z$", s)
    if not m:
        raise FetchError(f"acceptanceDateTime 형식 이상: {s}")
    return m.group(1) + "Z"


def list_13f_filings(cik=BERKSHIRE_CIK, getter=http_get):
    base = json.loads(getter(f"https://data.sec.gov/submissions/CIK{cik:010d}.json"))
    blocks = [base["filings"]["recent"]]
    for f in base["filings"].get("files", []):
        blocks.append(json.loads(getter(f"https://data.sec.gov/submissions/{f['name']}")))
    out = []
    for b in blocks:
        for i in range(len(b["accessionNumber"])):
            form = b["form"][i]
            if form not in ("13F-HR", "13F-HR/A"):
                continue
            out.append(
                {
                    "accession": b["accessionNumber"][i],
                    "form": form,
                    "filing_date": b["filingDate"][i],
                    "acceptance": normalize_acceptance(b["acceptanceDateTime"][i]),
                    "report_date": b["reportDate"][i] or None,
                }
            )
    out.sort(key=lambda f: f["acceptance"])
    return out


def fetch_filing_docs(cik, accession, getter=http_get):
    """(primary_doc.xml 텍스트, {정보표 후보 파일명: 텍스트}) 반환"""
    base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/"
    idx = json.loads(getter(base + "index.json"))
    names = [it["name"] for it in idx["directory"]["item"]]
    xmls = [n for n in names if n.lower().endswith(".xml")]
    primary = next((n for n in xmls if n.lower() == "primary_doc.xml"), None)
    if primary is None:
        raise FetchError(f"{accession}: primary_doc.xml 없음")
    primary_text = getter(base + primary).decode("utf-8", errors="strict")
    tables = {}
    for n in xmls:
        if n == primary:
            continue
        tables[n] = getter(base + n).decode("utf-8", errors="strict")
    return primary_text, tables
