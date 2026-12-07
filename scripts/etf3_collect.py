#!/usr/bin/env python3
"""TIGER 미국3개지수액티브(0273T0) 화면용 데이터 수집. 표준 라이브러리만 사용.

종가(Yahoo)와 실질 종목 비중(목표 40/40/20 x 지수별 미국 ETF 구성)을 data/etf3/etf3.json에 쓴다.
기존 장부, 엔진, 다른 data 파일은 읽지도 쓰지도 않는다. 실제 주문 기능 없음.
비중 검증에 실패하면 예외를 던지고 파일을 덮어쓰지 않는다.
"""
import json
import re
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "data" / "etf3" / "etf3.json"
SYMBOL = "0273T0.KS"
LISTED = "2026-12-01"
# Yahoo에 상장일 값이 없어 고정. 출처: view.asiae.co.kr/article/2026120209443621452 시세창의 전일가(2026-12-02 09:26)
# 12월 2일 누락 종가 교차 확인: https://markets.hankyung.com/stock/0273T0/chart
# https://alphasquare.co.kr/home/stock-summary?code=0273T0
SEED = {"2026-12-01": 10025, "2026-12-02": 10090}
KST = timezone(timedelta(hours=9))
RAW = "https://raw.githubusercontent.com/daggerok/{repo}/HEAD/api/{slug}/funds/{ticker}/"
SOURCES = {"SPY": ("SPDR", "spdr", 490, 515), "QQQM": ("Invesco", "invesco", 95, 112),
           "SCHD": ("Schwab", "schwab", 90, 110)}
MIX = {"SPY": 0.4, "QQQM": 0.4, "SCHD": 0.2}
ALIAS = {"GOOGL": "GOOG", "FOXA": "FOX", "NWSA": "NWS", "BRKB": "BRK.B", "BRK B": "BRK.B", "BF B": "BF.B"}
KO = dict(p.split(":") for p in (
    "AAPL:애플,NVDA:엔비디아,MSFT:마이크로소프트,GOOG:알파벳,AMZN:아마존,TSLA:테슬라,MU:마이크론,AVGO:브로드컴,META:메타,AMD:AMD,"
    "TXN:텍사스 인스트루먼트,AMGN:암젠,WMT:월마트,PEP:펩시코,COST:코스트코,QCOM:퀄컴,PG:P&G,SPCX:스페이스X,HD:홈디포,KO:코카콜라,"
    "CSCO:시스코,CVX:셰브론,PLTR:팔란티어,MRK:머크,PANW:팔로알토,UNH:유나이티드헬스,ADP:ADP,COP:코노코필립스,VZ:버라이즌,ABT:애보트,"
    "LLY:일라이릴리,BRK.B:버크셔 해서웨이,JPM:JP모건,V:비자,JNJ:존슨앤존슨,XOM:엑슨모빌,NFLX:넷플릭스,INTC:인텔").split(","))


def fetch(url):
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception:
            if attempt == 2:
                raise
            time.sleep(4 * (attempt + 1))


def parse(rows):
    weights, names, other = {}, {}, 0.0
    for r in rows:
        raw = str(r.get("Weight", "")).replace("%", "").replace(",", "").strip()
        weight = 0.0 if raw in ("", "-", "--") else float(raw)
        ticker = str(r.get("Ticker", ""))
        kind = str(r.get("Asset Category", ""))
        name = re.sub(r"[^A-Za-z0-9 .,&'()/-]", "", str(r.get("Name", "")))[:60]
        if (not re.fullmatch(r"[A-Z]{1,5}([./ ]?[A-Z])?", ticker) or ticker == "AGPXX"
                or re.search("Cash|Money|Future|Currency", kind) or re.search("E-?MINI", name.upper())):
            other += weight
            continue
        ticker = ALIAS.get(ticker, ticker)
        weights[ticker] = weights.get(ticker, 0.0) + weight
        names.setdefault(ticker, name or ticker)
    total = sum(weights.values()) + other
    if not 97 <= total <= 103:
        raise ValueError(f"비중 합계 이상: {total}")
    return {k: v * 100 / total for k, v in weights.items()}, names, other * 100 / total


def load(ticker, today):
    repo, slug, low, high = SOURCES[ticker]
    base = RAW.format(repo=repo, slug=slug, ticker=ticker)
    info = fetch(base + "meta.json")["holdings"]
    rows = []
    for page in info["pages"]:
        if not re.fullmatch(r"(\./)?holdings/\d{3}\.json", page):
            raise ValueError("예상 밖 경로")
        rows += fetch(base + page.removeprefix("./"))["rows"]
    weights, names, other = parse(rows)
    as_of = None
    for fmt in ("%Y-%m-%d", "%d-%b-%Y"):
        try:
            as_of = datetime.strptime(str(info.get("asOfDate")), fmt).date()
        except ValueError:
            pass
    if not low <= len(weights) <= high or as_of is None or (today - as_of).days > 10:
        raise ValueError(f"{ticker}: 종목수 또는 기준일 이상 {len(weights)} {as_of}")
    return weights, names, other, str(as_of)


def closes(chart, now):
    """Yahoo chart 응답에서 확정 종가만 [날짜, 종가]로 꺼낸다. 장 마감 전 당일 값은 버린다."""
    result = chart["chart"]["result"][0]
    out = {}
    for ts, close in zip(result.get("timestamp") or [], result["indicators"]["quote"][0].get("close") or []):
        day = datetime.fromtimestamp(ts, KST).date()
        if close is None or close <= 0 or str(day) < LISTED:
            continue
        if day == now.date() and (now.hour, now.minute) < (15, 45):
            continue
        out[str(day)] = round(float(close))
    return sorted([d, c] for d, c in out.items())


def change_entry(old, new, as_of):
    before = {r[0]: r[2] for r in old}
    after = {r[0]: r[2] for r in new}
    moves = sorted(((k, after[k] - before[k]) for k in before.keys() & after.keys()), key=lambda x: -abs(x[1]))[:10]
    return {"as_of": as_of, "added": sorted(after.keys() - before.keys()),
            "removed": sorted(before.keys() - after.keys()), "moves": [[k, round(v, 3)] for k, v in moves]}


def build(old, funds, prices, now):
    names = {}
    for t in MIX:
        for k, v in funds[t][1].items():
            names.setdefault(k, v)
    holdings = [[k, KO.get(k, n), round(sum(funds[t][0].get(k, 0.0) * w for t, w in MIX.items()), 5)]
                for k, n in names.items()]
    holdings.sort(key=lambda r: (-r[2], r[0]))
    as_of = max(funds[t][3] for t in MIX)
    log = list(old.get("log", []))
    if old.get("holdings") and old.get("as_of") != as_of:
        log = ([change_entry(old["holdings"], holdings, as_of)] + log)[:60]
    merged = {**SEED, **dict(old.get("prices", []))}
    merged.update(dict(prices))
    return {"version": 1, "updated": now.isoformat(timespec="minutes"), "as_of": as_of,
            "other_pct": round(sum(funds[t][2] * w for t, w in MIX.items()), 5),
            "prices": sorted([d, c] for d, c in merged.items()), "holdings": holdings, "log": log}


def main():
    now = datetime.now(KST)
    old = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    funds = {t: load(t, now.date()) for t in SOURCES}
    try:
        prices = closes(fetch(f"https://query1.finance.yahoo.com/v8/finance/chart/{SYMBOL}?range=2y&interval=1d"), now)
        price_error = None if prices else "종가 없음"
    except Exception as e:  # 시세 실패는 숨기지 않고 워크플로를 실패시키되, 비중은 갱신한다.
        prices, price_error = [], f"{type(e).__name__}: {e}"
    data = build(old, funds, prices, now)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    print("as_of", data["as_of"], "companies", len(data["holdings"]), "prices", data["prices"][-6:])
    if price_error:
        raise SystemExit("시세 수집 실패: " + price_error)


if __name__ == "__main__":
    main()
