"""내부자 공개시장 매수(SEC Form 4). SEC가 분기마다 올리는 구조화 데이터(Insider Transactions Data Sets)로 만든다.
임원이나 이사가 자기 돈으로 장내에서 산 것(거래코드 P)만 센다. 공시 제출일 이전의 정보만 쓴다(공시된 뒤에야 알 수 있으므로).
근거: Lakonishok-Lee 2001, Jeng-Metrick-Zeckhauser 2003(내부자 매수 뒤 초과수익), Cohen-Malloy-Pomorski 2012(기회적 내부자). 발표 뒤 효과가 줄었을 수 있어 검증 구간으로만 판정한다.
"""
import csv
import io
import json
import os
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

BASE = "https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/{y}q{q}_form345.zip"
ALT = "https://www.sec.gov/files/datastandardsinnovation/data/insider-transactions-data-sets/{y}q{q}_form345.zip"


def parse_zip(blob):
    """zip 바이트에서 임원, 이사의 공개시장 매수만 뽑는다. [(티커, 제출일, 소유자CIK, 금액)]. 가격이나 수량이 없으면 금액 None."""
    out = []
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        names = {n.upper(): n for n in z.namelist()}

        def rows(stem):
            fn = next((names[k] for k in names if k.endswith(stem + ".TSV")), None)
            if fn is None:
                return []
            return csv.DictReader(io.TextIOWrapper(z.open(fn), encoding="utf-8", errors="replace"), delimiter="\t")

        sub = {}
        for r in rows("SUBMISSION"):
            tk = (r.get("ISSUERTRADINGSYMBOL") or "").strip().upper()
            if tk and r.get("DOCUMENT_TYPE", "4") in ("4", "4/A"):
                try:
                    fd = datetime.strptime(r["FILING_DATE"], "%d-%b-%Y").date().isoformat()
                except (ValueError, KeyError):
                    continue
                sub[r["ACCESSION_NUMBER"]] = (tk, fd)
        owners = {}
        for r in rows("REPORTINGOWNER"):
            rel = (r.get("RPTOWNER_RELATIONSHIP") or "")
            if "Officer" in rel or "Director" in rel:
                owners.setdefault(r["ACCESSION_NUMBER"], r.get("RPTOWNER_CIK") or r.get("RPTOWNERCIK") or "?")
        for r in rows("NONDERIV_TRANS"):
            acc = r.get("ACCESSION_NUMBER")
            if r.get("TRANS_CODE") != "P" or acc not in sub or acc not in owners:
                continue
            if r.get("TRANS_ACQUIRED_DISP_CD") not in ("A", None, ""):
                continue
            try:
                val = float(r["TRANS_SHARES"]) * float(r["TRANS_PRICEPERSHARE"])
            except (ValueError, KeyError, TypeError):
                val = None
            out.append((sub[acc][0], sub[acc][1], owners[acc], val))
    return out


def load(cache_dir, first_year=2010, last=None, ua=None, opener=urllib.request.urlopen):
    """분기별 zip을 받아(캐시에 압축 결과만 저장) 티커별 매수 목록을 반환: {티커: [(제출일, 소유자, 금액)]}. 못 받은 분기는 건너뛰고 빠진 분기를 같이 반환."""
    cache = Path(cache_dir) / "insider"
    cache.mkdir(parents=True, exist_ok=True)
    now = datetime.utcnow()
    last = last or (now.year, (now.month - 1) // 3 + 1)
    ua = ua or os.environ.get("SEC_USER_AGENT", "moatradar research")
    by, missing = {}, []
    for y in range(first_year, last[0] + 1):
        for q in range(1, 5):
            if (y, q) > last:
                break
            cp = cache / f"{y}q{q}.json"
            if cp.exists():
                rows = json.loads(cp.read_text(encoding="utf-8"))
            else:
                rows = None
                for url in (BASE, ALT):
                    try:
                        req = urllib.request.Request(url.format(y=y, q=q), headers={"User-Agent": ua})
                        with opener(req, timeout=120) as r:
                            rows = parse_zip(r.read())
                        break
                    except Exception:
                        continue
                if rows is None:
                    missing.append(f"{y}q{q}")
                    continue
                if (y, q) < last:   # 아직 진행 중인 분기는 캐시하지 않는다(다음에 새로 받는다)
                    cp.write_text(json.dumps(rows), encoding="utf-8")
            for tk, fd, owner, val in rows:
                by.setdefault(tk, []).append((fd, owner, val))
    return by, missing


def window_stats(buys, d, days=90):
    """d 이전(엄격히) days일 안의 매수: (서로 다른 소유자 수, 금액 합). 금액을 모르는 건이 하나라도 있으면 금액 합은 그것만 뺀 값이다. 매수가 없으면 (0, 0.0)."""
    from datetime import timedelta
    lo = (datetime.strptime(d, "%Y-%m-%d") - timedelta(days=days)).date().isoformat()
    sel = [(o, v) for fd, o, v in (buys or []) if lo <= fd < d]
    return len({o for o, _ in sel}), sum(v for _, v in sel if v)
