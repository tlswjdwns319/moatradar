"""aiexec: 결정 파일 -> 실제 시세로 체결 -> 장부와 요약 갱신. 데이터 접근은 fetch_bars 인자로 주입해서 오프라인 테스트가 된다."""
import json
import os
import urllib.request
from datetime import datetime, timedelta, timezone

from . import decision as D, ledger as L, store

UA = {"User-Agent": "Mozilla/5.0 moatradar-ai-exec"}


def yahoo_daily(symbol, opener=urllib.request.urlopen):
    """최근 3개월 일봉 {날짜: (open, close)}. 실패하면 예외."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=3mo&interval=1d"
    with opener(urllib.request.Request(url, headers=UA), timeout=25) as r:
        j = json.loads(r.read().decode("utf-8"))
    res = j["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    out = {}
    for t, o, c in zip(res["timestamp"], q["open"], q["close"]):
        if o is not None and c is not None:
            out[datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")] = (o, c)
    return out


def first_bar_after(days, observed_at):
    """관찰일 다음 거래일의 봉. 관찰일 당일 시가는 이미 지난 정보일 수 있어 쓰지 않는다."""
    obs = D.parse_time(observed_at).date()
    for day in sorted(days):
        if datetime.fromisoformat(day).date() > obs:
            return {"date": day, "open": days[day][0]}
    return None


def run(root, accounts, now, fetch=yahoo_daily):
    """root 아래 decisions를 읽어 체결하고 ledgers와 summary.json을 쓴다. 반환: (summary, 체결 목록)."""
    series, fx_days = {}, None
    ledgers, all_fills, marks_all = {}, [], {}
    for a in accounts:
        led = store.load_ledger(root, a)
        decs = store.load_decisions(root, a)
        bars, fx_by_date = {}, {}
        for d in decs:
            t = d.get("ticker")
            if not t:
                continue
            if t not in series:
                try:
                    series[t] = fetch(t)
                except Exception as e:
                    series[t] = None
                    led["rejects"].append({"decision_id": d.get("decision_id"), "reason": "시세 실패 " + type(e).__name__})
            if series[t]:
                b = first_bar_after(series[t], d["observed_at"])
                if b and datetime.fromisoformat(b["date"]).date() <= now.date():
                    bars[t] = b
                    if d.get("currency") == "USD":
                        if fx_days is None:
                            fx_days = fetch("KRW=X")
                        if b["date"] in fx_days:
                            fx_by_date[b["date"]] = fx_days[b["date"]][1]
        marks = {}
        for t in led["positions"]:
            if t not in series:
                try:
                    series[t] = fetch(t)
                except Exception:
                    series[t] = None
            if series.get(t):
                last = sorted(series[t])[-1]
                px = series[t][last][1]
                if led["positions"][t]["currency"] == "USD":
                    if fx_days is None:
                        fx_days = fetch("KRW=X")
                    px *= fx_days[sorted(fx_days)[-1]][1]
                marks[t] = px
        new, done = L.run_decisions(led, decs, bars, fx_by_date, marks, now)
        for t, pos in new["positions"].items():          # 이번 실행에서 새로 산 종목도 최신 종가로 평가
            if t not in marks:
                if t not in series:
                    try:
                        series[t] = fetch(t)
                    except Exception:
                        series[t] = None
                if series.get(t):
                    px = series[t][sorted(series[t])[-1]][1]
                    if pos["currency"] == "USD":
                        if fx_days is None:
                            fx_days = fetch("KRW=X")
                        px *= fx_days[sorted(fx_days)[-1]][1]
                    marks[t] = px
        marks_all.update(marks)
        store.save_ledger(root, new)
        ledgers[a] = new
        all_fills += done
    summ = store.summary(ledgers, marks_all)
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(dict(summ, generated_at=now.isoformat()), f, ensure_ascii=False, indent=1, sort_keys=True)
    return summ, all_fills
