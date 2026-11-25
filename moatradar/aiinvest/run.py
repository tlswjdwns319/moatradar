"""aidata 명령: 전체 유니버스 시세 수집 시험(읽기만). 결과는 로그로 보고하고 장부와 data/paper는 건드리지 않는다."""
import json
import os
from datetime import datetime, timezone

from . import market


def main():
    from .. import edgar
    limit = int(os.environ.get("AIDATA_LIMIT", "0") or 0)
    today = datetime.now(timezone.utc).date()
    us = market.us_universe(json.loads(edgar.http_get("https://www.sec.gov/files/company_tickers.json").decode("utf-8")))
    kr = []
    try:
        import FinanceDataReader as fdr
        for m, col in (("KOSPI", "Code"), ("KOSDAQ", "Code"), ("ETF/KR", "Symbol")):
            d = fdr.StockListing(m)
            code_col = col if col in d.columns else ("Code" if "Code" in d.columns else d.columns[0])
            kr += [(c, "ETF" if m == "ETF/KR" else m) for c in d[code_col].astype(str)]
    except Exception as e:
        print("한국 종목 목록 실패:", repr(e)[:150])
    krs = market.kr_universe(kr)
    print(f"미국 {len(us)}개, 한국 {len(krs)}개 (목록 기준)")
    for name, syms in (("미국", us), ("한국", krs)):
        if limit:
            syms = syms[:limit]
        t0 = datetime.now(timezone.utc)
        out, fail, lat = market.collect(syms, workers=int(os.environ.get("AIDATA_WORKERS", "8")))
        sec = (datetime.now(timezone.utc) - t0).total_seconds()
        print(f"== {name} 수집 ({sec:.0f}초) ==")
        for line in market.quality_report(syms, out, fail, lat, today):
            print(line)
        usd = sum(1 for v in out.values() if v["currency"] == "USD")
        krw = sum(1 for v in out.values() if v["currency"] == "KRW")
        liquid = sum(1 for v in out.values() if v["avg_dollar_vol20"] >= (5e6 if name == "미국" else 5e8))
        print(f"통화 USD {usd}개, KRW {krw}개, 최소 유동성(일평균 거래대금 미국 500만 달러, 한국 5억원) 통과 {liquid}개")
        print("실패 예시:", dict(list(fail.items())[:8]))
    return 0
