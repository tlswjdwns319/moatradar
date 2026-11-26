"""AI 투자 단계 1: 시장 유니버스와 일별 시세 요약 수집, 품질 보고. 읽기만 하고 장부를 쓰지 않는다.
데이터 접근은 Actions에서만 된다(샌드박스는 야후, SEC가 막힘). 전체 일봉 이력은 저장하지 않고 요약만 만든다."""
import json
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

UA = {"User-Agent": "Mozilla/5.0 moatradar-ai-data"}
MIN_BARS = 150   # 1년 요약에 이 정도 봉이 없으면 신규 상장이거나 거래 부진으로 본다


def yahoo_symbol(sec_ticker):
    """SEC 티커(BRK-B 등)는 야후 표기와 같다. 점이 있으면 야후식 하이픈으로."""
    return sec_ticker.replace(".", "-").upper()


def kr_symbol(code, market):
    return f"{str(code).zfill(6)}.{'KQ' if market == 'KOSDAQ' else 'KS'}"


def parse_summary(payload, now=None):
    """야후 chart 응답(1년 일봉)을 요약 하나로. 실패하면 ValueError(사유 문자열).
    now(조회 시각, epoch 초)를 주면 정규장이 아직 안 끝난 시각에 받은 값은 마지막 일봉을 버린다(마감 10분 전 장중 값을 종가로 쓰던 오류 수정).
    now를 안 주면 마지막 체결 시각(regularMarketTime)이 정규장 종료 60초 전보다 이르면 버린다."""
    res = (payload.get("chart") or {}).get("result")
    if not res:
        err = (payload.get("chart") or {}).get("error") or {}
        raise ValueError("no_result:" + str(err.get("code", ""))[:40])
    r = res[0]
    ts = r.get("timestamp") or []
    q = ((r.get("indicators") or {}).get("quote") or [{}])[0]
    adj = ((r.get("indicators") or {}).get("adjclose") or [{}])[0].get("adjclose") or []
    rows = [(t, o, h, l, c, v, a) for t, o, h, l, c, v, a in
            zip(ts, q.get("open", []), q.get("high", []), q.get("low", []), q.get("close", []), q.get("volume", []), adj or [None] * len(ts))
            if c is not None]
    if not rows:
        raise ValueError("empty")
    meta = r.get("meta") or {}
    partial_dropped = False
    reg = ((meta.get("currentTradingPeriod") or {}).get("regular")) or {}
    rmt = meta.get("regularMarketTime")
    in_session = isinstance(now, (int, float)) and isinstance(reg.get("start"), (int, float)) and isinstance(reg.get("end"), (int, float)) \
        and reg["start"] <= now < reg["end"]                       # 조회한 시각에 정규장이 진행 중이었다
    stale_trade = now is None and isinstance(rmt, (int, float)) and isinstance(reg.get("start"), (int, float)) and isinstance(reg.get("end"), (int, float)) \
        and reg["start"] <= rmt < reg["end"] - 60                  # 시각을 모를 때의 보수적 대용(예전엔 600초라 마감 10분 전 값이 통과했다)
    if len(rows) >= 2 and (in_session or stale_trade) and isinstance(reg.get("start"), (int, float)) and rows[-1][0] >= reg["start"] - 86400:
        rows = rows[:-1]                    # 정규장이 끝나기 전에 받은 값이면 마지막 일봉은 장중 값이라 종가로 쓰지 않는다
        partial_dropped = True
    last = rows[-1]
    closes = [x[4] for x in rows]
    vols = [x[5] or 0 for x in rows[-20:]]
    zero_vol = sum(1 for x in rows[-20:] if not x[5])
    return {"last_date": datetime.fromtimestamp(last[0], timezone.utc).strftime("%Y-%m-%d"), "last_close": last[4],
            "currency": meta.get("currency"), "bars": len(rows), "avg_vol20": sum(vols) / max(1, len(vols)),
            "avg_dollar_vol20": sum((x[4] or 0) * (x[5] or 0) for x in rows[-20:]) / max(1, len(rows[-20:])),
            "zero_vol20": zero_vol, "high52": max(closes), "low52": min(closes),
            "ret_1m": closes[-1] / closes[-22] - 1 if len(closes) > 22 and closes[-22] else None,
            "ret_12m": closes[-1] / closes[0] - 1 if closes[0] else None, "type": meta.get("instrumentType"), "partial_bar_dropped": partial_dropped}


def fetch_summary(symbol, opener=urllib.request.urlopen, timeout=25):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=1y&interval=1d&events=div%7Csplit"
    with opener(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return parse_summary(json.loads(r.read().decode("utf-8")), now=time.time())


def _one(symbol, opener, retries, sleep):
    t0 = time.time()
    last = ""
    for i in range(retries + 1):
        try:
            s = fetch_summary(symbol, opener)
            return symbol, s, "", round(time.time() - t0, 2)
        except urllib.error.HTTPError as e:
            last = f"http_{e.code}"
            if e.code in (404, 400):       # 없는 종목이라 재시도 무의미
                break
        except ValueError as e:
            last = str(e)
            if last.startswith("no_result") or last == "empty":
                break
        except Exception as e:             # 네트워크, 타임아웃
            last = "net_" + type(e).__name__
        if i < retries:
            sleep(1.5 * (i + 1))
    return symbol, None, last, round(time.time() - t0, 2)


def collect(symbols, opener=urllib.request.urlopen, workers=8, retries=2, sleep=time.sleep):
    """종목별 요약 {symbol: summary}와 실패 {symbol: 사유}, 지연 목록을 돌려준다."""
    out, fail, lat = {}, {}, []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for sym, s, why, sec in ex.map(lambda x: _one(x, opener, retries, sleep), symbols):
            lat.append(sec)
            if s:
                out[sym] = s
            else:
                fail[sym] = why
    return out, fail, lat


def last_weekday(today):
    d = today
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def quality_report(symbols, out, fail, lat, today, stale_days=5):
    """성공률, 신선도, 실패 사유 분포, 거래 부진(거래량 0)과 봉 부족 개수. 문자열 목록."""
    n = len(symbols)
    ok = len(out)
    ref = last_weekday(today).isoformat()
    stale = [s for s, v in out.items() if (datetime.fromisoformat(ref) - datetime.fromisoformat(v["last_date"])).days > stale_days]
    short = [s for s, v in out.items() if v["bars"] < MIN_BARS]
    zero = [s for s, v in out.items() if v["zero_vol20"] >= 10]
    reasons = {}
    for w in fail.values():
        reasons[w] = reasons.get(w, 0) + 1
    lat_sorted = sorted(lat) or [0]
    return [f"대상 {n}개, 수집 성공 {ok}개 ({ok / max(1, n) * 100:.1f}%), 실패 {len(fail)}개",
            f"실패 사유 분포: {dict(sorted(reasons.items(), key=lambda x: -x[1])[:8])}",
            f"신선도: 기준일 {ref}보다 {stale_days}일 넘게 오래된 종목 {len(stale)}개 (예: {stale[:5]})",
            f"봉 {MIN_BARS}개 미만 {len(short)}개, 최근 20일 중 거래량 0이 10일 이상 {len(zero)}개",
            f"종목당 소요 중앙값 {lat_sorted[len(lat_sorted) // 2]}초, 90퍼센트 {lat_sorted[int(len(lat_sorted) * 0.9)]}초, 최대 {lat_sorted[-1]}초"]


def us_universe(sec_json):
    """SEC company_tickers.json 파싱 -> 야후 심볼 목록(중복 제거, 순서 유지)."""
    seen, out = set(), []
    for v in (sec_json.values() if isinstance(sec_json, dict) else sec_json):
        t = yahoo_symbol(v.get("ticker", ""))
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def kr_universe(listings):
    """listings: [(code, market)] -> 야후 심볼 목록. market은 KOSPI, KOSDAQ, ETF."""
    return [kr_symbol(c, m) for c, m in listings]
