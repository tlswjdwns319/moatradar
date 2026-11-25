"""AI 투자 프로젝트 사전 기술 검토용 접근성 탐침(읽기만). Actions에서만 돌린다."""
import json, time, urllib.request, urllib.error

UA = {"User-Agent": "Mozilla/5.0 moatradar-probe"}


def get(url, n=300):
    t = time.time()
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25)
        b = r.read()
        return r.status, len(b), round(time.time() - t, 1), b[:n].decode("utf-8", "replace").replace("\n", " ")
    except urllib.error.HTTPError as e:
        return e.code, 0, round(time.time() - t, 1), e.read()[:n].decode("utf-8", "replace").replace("\n", " ")
    except Exception as e:
        return "ERR", 0, round(time.time() - t, 1), repr(e)[:n]


def chart(sym):
    p1 = int(time.time()) - 86400 * 365 * 15
    st, n, sec, txt = get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1={p1}&period2={int(time.time())}&interval=1d&events=div%7Csplit", 100)
    if st != 200:
        return f"{sym}: HTTP {st} {txt[:80]}"
    r = json.loads(urllib.request.urlopen(urllib.request.Request(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1={p1}&period2={int(time.time())}&interval=1d&events=div%7Csplit", headers=UA), timeout=25).read())["chart"]["result"][0]
    ts = r.get("timestamp") or []
    ev = r.get("events") or {}
    return f"{sym}: {len(ts)}일, {time.strftime('%Y-%m-%d', time.gmtime(ts[0])) if ts else '-'}~{time.strftime('%Y-%m-%d', time.gmtime(ts[-1])) if ts else '-'}, 통화 {r['meta'].get('currency')}, 배당 {len(ev.get('dividends', {}))}건, 분할 {len(ev.get('splits', {}))}건, {sec}초"


print("== Yahoo 시세(국내외)")
for s in ["005930.KS", "000660.KS", "069500.KS", "360750.KS", "247540.KQ", "086520.KQ", "^KS11", "^KQ11", "KRW=X", "IWM", "VT", "EWY", "NVDA"]:
    try:
        print(chart(s))
    except Exception as e:
        print(s, "ERR", repr(e)[:100])
print("== DART(키 없이 도달성만)")
print(get("https://opendart.fss.or.kr/api/list.json?crtfc_key=0000000000000000000000000000000000000000"))
print("== KRX/네이버/기타")
for u in ["https://data.krx.co.kr/comm/bldAttendant/getJsonData.cmd", "https://finance.naver.com/sise/sise_market_sum.naver?sosok=0&page=1", "https://www.kind.krx.co.kr/", "https://news.google.com/rss/search?q=%EC%82%BC%EC%84%B1%EC%A0%84%EC%9E%90&hl=ko&gl=KR&ceid=KR:ko", "https://feeds.finance.yahoo.com/rss/2.0/headline?s=NVDA&region=US&lang=en-US", "https://www.sec.gov/files/company_tickers.json", "https://api.stock.naver.com/", "https://ecos.bok.or.kr/", "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10"]:
    st, n, sec, txt = get(u, 120)
    print(f"{st} {n}B {sec}s {u[:70]} | {txt[:90]}")
try:
    r = json.loads(urllib.request.urlopen(urllib.request.Request("https://www.sec.gov/files/company_tickers.json", headers={"User-Agent": "moatradar probe jisu@example.com"}), timeout=25).read())
    print("SEC 등록 티커 수", len(r))
except Exception as e:
    print("SEC tickers ERR", repr(e)[:100])
print("== pip 라이브러리 접근")
import subprocess, sys
for pkg in ["pykrx", "finance-datareader"]:
    p = subprocess.run([sys.executable, "-m", "pip", "install", "-q", pkg], capture_output=True, text=True)
    print(pkg, "install rc", p.returncode, p.stderr[-120:].replace("\n", " "))
try:
    import FinanceDataReader as fdr
    for m in ("KOSPI", "KOSDAQ", "ETF/KR"):
        try:
            d = fdr.StockListing(m)
            print("fdr", m, len(d))
        except Exception as e:
            print("fdr", m, "ERR", repr(e)[:120])
except Exception as e:
    print("fdr import ERR", repr(e)[:120])
try:
    from pykrx import stock
    try:
        print("pykrx KOSPI 티커", len(stock.get_market_ticker_list("20261124", market="KOSPI")))
    except Exception as e:
        print("pykrx ERR", repr(e)[:150])
except Exception as e:
    print("pykrx import ERR", repr(e)[:120])
