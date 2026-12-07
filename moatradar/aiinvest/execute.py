"""aiexec: 결정 파일 -> 실제 시세로 체결 -> 장부와 요약 갱신. 데이터 접근은 fetch_bars 인자로 주입해서 오프라인 테스트가 된다."""
import json
import os
import urllib.request
from datetime import date, datetime, timedelta, timezone

from . import decision as D, ledger as L, store

UA = {"User-Agent": "Mozilla/5.0 moatradar-ai-exec"}


def yahoo_daily(symbol, opener=urllib.request.urlopen, rng="3mo"):
    """최근 3개월 일봉 {날짜: (open, close, volume, adjclose)}. 실패하면 예외."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range={rng}&interval=1d"
    with opener(urllib.request.Request(url, headers=UA), timeout=25) as r:
        j = json.loads(r.read().decode("utf-8"))
    res = j["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    adj = ((res["indicators"].get("adjclose") or [{}])[0].get("adjclose")) or [None] * len(res["timestamp"])
    out = {}
    for t, o, c, v, a in zip(res["timestamp"], q["open"], q["close"], q.get("volume") or [None] * len(adj), adj):
        if o is not None and c is not None:
            out[datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")] = (o, c, v, a if a is not None else c)
    return out


def yahoo_events(symbol, opener=urllib.request.urlopen):
    """최근 3개월 분할 {날짜: 배수}와 배당 {배당락일: 주당 금액}."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=3mo&interval=1d&events=div%7Csplit"
    with opener(urllib.request.Request(url, headers=UA), timeout=25) as r:
        j = json.loads(r.read().decode("utf-8"))
    ev = j["chart"]["result"][0].get("events") or {}
    sp = {datetime.fromtimestamp(v["date"], timezone.utc).strftime("%Y-%m-%d"): v["numerator"] / v["denominator"] for v in (ev.get("splits") or {}).values()}
    dv = {datetime.fromtimestamp(v["date"], timezone.utc).strftime("%Y-%m-%d"): v["amount"] for v in (ev.get("dividends") or {}).values()}
    return sp, dv


def yahoo_quote(symbol, opener=urllib.request.urlopen):
    """장중 현재가 {price, time(UTC datetime)}. 15분 지연 가능성이 있는 야후 meta 값이라 시각이 신선한지는 호출하는 쪽이 본다. 실패하면 예외."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=1d&interval=5m"
    with opener(urllib.request.Request(url, headers=UA), timeout=25) as r:
        m = json.loads(r.read().decode("utf-8"))["chart"]["result"][0]["meta"]
    return {"price": float(m["regularMarketPrice"]), "time": datetime.fromtimestamp(m["regularMarketTime"], timezone.utc)}


SESSION = {"US": ("America/New_York", (9, 30), (16, 0)), "KR": ("Asia/Seoul", (9, 0), (15, 30))}
QUOTE_MAX_AGE = timedelta(minutes=30)       # 이보다 오래된 시세는 장중 체결에 쓰지 않는다(휴장일, 거래정지, 지연)


def _us_early_close(d):
    """미국 정규장 조기 마감일(13:00 ET): 추수감사절 다음 날, 12/24와 7/3(평일일 때)."""
    if d.weekday() >= 5:
        return False
    if (d.month, d.day) in ((12, 24), (7, 3)):
        return True
    thanksgiving = [x for x in (date(d.year, 11, n) for n in range(1, 31)) if x.weekday() == 3][3]
    return d == thanksgiving + timedelta(days=1)


def _close_hm(market, local_day):
    if market == "US" and _us_early_close(local_day):
        return (13, 0)
    return SESSION[market][2]


def session_open(market, now):
    """정규장 시간대인가(평일, 거래소 현지 시각 기준, 서머타임과 미국 조기 마감 반영). 공휴일은 시세 신선도 검사가 걸러낸다."""
    from zoneinfo import ZoneInfo
    tz, (h0, m0), _ = SESSION[market]
    t = now.astimezone(ZoneInfo(tz))
    return t.weekday() < 5 and (h0, m0) <= (t.hour, t.minute) < _close_hm(market, t.date())


def quote_usable(market, now, q):
    """지금이 정규장이고 시세 자체의 시각도 같은 정규장 안에 있어야 한다(마감 뒤 마지막 값, 전일 값 배제)."""
    return bool(q) and session_open(market, now) and session_open(market, q["time"]) \
        and q["time"].date() == now.date() and timedelta(0) <= now - q["time"] <= QUOTE_MAX_AGE and q["price"] > 0


def live_fetch(fetch, quote, now, clock=None):
    """일봉 조회 함수를 감싸서, 정규장 중 신선한 시세가 있으면 최신 일봉 종가를 현재가로 바꾼다. 청산과 익절 규칙이 장중 가격으로 판단하게 한다."""
    from zoneinfo import ZoneInfo

    def wrapped(symbol):
        bars = fetch(symbol)
        if symbol == "KRW=X":
            return bars
        market = "KR" if symbol.upper().endswith((".KS", ".KQ")) else "US"
        try:
            q = quote(symbol)
        except Exception:
            return bars
        if not quote_usable(market, clock() if clock else now, q):     # 신선도는 시세를 받은 뒤의 시각으로 본다
            return bars
        out = dict(bars)
        day = q["time"].astimezone(ZoneInfo(SESSION[market][0])).strftime("%Y-%m-%d")
        old = out.get(day)
        out[day] = (old[0] if old else q["price"], q["price"], (old[2] if old and len(old) > 2 else None), q["price"])
        return out
    return wrapped


OPEN_TIME = {"US": ("America/New_York", 9, 30), "KR": ("Asia/Seoul", 9, 0)}


def open_utc(market, day):
    """거래소 공식 개장 시각(UTC). 일봉 시가 체결은 실제 주문이 아니라 이 시각 기준의 모의 체결이다."""
    from zoneinfo import ZoneInfo
    tz, h, m = OPEN_TIME[market]
    d = datetime.fromisoformat(day)
    return d.replace(hour=h, minute=m, tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)


def first_bar_after(days, floor, market="US"):
    """개장 시각이 floor(관찰 시각과 접수 시각 중 늦은 쪽) 이후인 첫 거래일 봉. 이미 지난 시가는 쓰지 않는다."""
    for day in sorted(days):
        if open_utc(market, day) >= floor:
            t = days[day]
            if len(t) > 2 and t[2] == 0:
                continue                                  # 거래량 0 봉(거래정지 의심)은 건너뛰고 다음 정상 거래일로 간다
            return {"date": day, "open": t[0], "volume": t[2] if len(t) > 2 else None, "effective_at": open_utc(market, day).isoformat()}
    return None


def fx_before(fx_days, day):
    """체결일 이전에 이미 알 수 있던 가장 최근 환율 종가. 체결일 장 마감 후 종가는 쓰지 않는다."""
    prior = [d for d in fx_days if d < day]
    return fx_days[max(prior)][1] if prior else None


BENCH = ("VOO", "VT")


def benchmarks(since, fetch):
    """기준일 시가(계좌 체결과 같은 기준, 수수료와 슬리피지는 제외) 대비 최신 종가의 원화 수익률. 환율 변동까지 포함한다. 최신 봉이 장중이면 장중 가격이다. 실패한 지표는 None."""
    out = {"since": since}
    try:
        fx = fetch("KRW=X")
    except Exception:
        fx = None
    for b in BENCH:
        try:
            d = fetch(b)
            days = [x for x in sorted(d) if x >= since]
            if not days or not fx:
                raise ValueError("no data")
            fx0 = fx_before(fx, days[0])
            if not fx0:
                raise ValueError("체결 전 환율 없음")           # 가까운 날짜 환율로 대체하지 않는다(미래값이 섞일 수 있음)
            p0 = d[days[0]][0] * fx0       # 계좌 체결과 같은 기준: 그날 시가, 체결 전 알 수 있던 환율
            t0, t1 = d[days[0]], d[days[-1]]
            div_factor = 1.0
            if len(t0) > 3 and len(t1) > 3 and t0[1] and t1[1]:
                div_factor = (t1[3] / t1[1]) / (t0[3] / t0[1])   # 기간 중 배당 재투자 효과(총수익). 분모, 분자 모두 소급 조정값이라 비율만 쓴다
            p1 = d[days[-1]][1] * div_factor * fx[sorted(fx)[-1]][1]
            out[b] = {"return_pct": round((p1 / p0 - 1) * 100, 2), "from": days[0], "to": days[-1]}
        except Exception:
            out[b] = None
    return out


def run(root, accounts, now, fetch=yahoo_daily, fetch_events=yahoo_events, received_at=None, gate=None, quote=None, mark_fetch=None, clock=None):
    """root 아래 decisions를 읽어 체결하고 ledgers와 summary.json을 쓴다. 반환: (summary, 체결 목록).
    received_at(d): 엔진이 결정을 처음 접수한 시각. 기본은 지금이다. 시험과 재현에서만 바꾼다.
    quote(symbol) -> {price, time}: 장중 실행 모드(aitrigger). 이 모드는 order_type이 now 또는 limit인 살아 있는 결정만 보고, 정규장 중 신선한 시세가 있을 때 그 가격으로 체결한다(지정가는 조건이 맞을 때만).
    체결이 없으면 장부 접수 기록 말고는 아무것도 쓰지 않는다(요약 갱신과 불필요한 커밋 방지).
    gate(account, decisions, ledger, now) -> (실행 가능, 보류 목록): 정식 운영 승인 게이트. 운영(exec_main)은 항상 넘긴다. 보류된 결정은 접수 기록도 남기지 않으므로 승인 뒤에야 접수된다."""
    received_at = received_at or (lambda d: now.isoformat())
    clock = clock or (lambda: now)                          # 시세를 받은 뒤의 시각. 운영(aitrigger)은 실제 시계를 넣는다
    mf = mark_fetch or fetch                                # 평가용 시세. 기본은 체결 계산과 같은 시세, 장중 체결 뒤 갱신에서는 실시간 시세를 넣는다
    mseries = {}
    series, fx_days = {}, None
    ledgers, all_fills, marks_all, skipped_all = {}, [], {}, {}
    for a in accounts:
        led = store.load_ledger(root, a)
        led.setdefault("received", {})
        decs = store.load_decisions(root, a)
        if gate is not None:
            decs, held = gate(a, decs, led, now)
            skipped_all[a] = held
        if quote is not None:
            filled = {f["fill_id"] for f in led["fills"]}
            decs = [d for d in decs if isinstance(d, dict) and d.get("order_type") in ("now", "limit", "next_open") and d.get("state") in ("proposed", "approved")
                    and d.get("decision_id") and D.fill_id(d["decision_id"]) not in filled and not D.validate_decision(d, now)]
            if not decs:
                continue
        orig_received = dict(led["received"])
        plan, runnable = {}, []
        for d in decs:
            t, did = d.get("ticker"), d.get("decision_id")
            if not t or not did or D.validate_decision(d, now):
                runnable.append(d)                         # 검증 실패는 체결 단계에서 거부 사유가 기록된다
                continue
            h = D.decision_hash(d)
            rec = led["received"].get(did)
            if rec is None:
                rec = led["received"][did] = {"at": received_at(d), "hash": h}
            elif rec["hash"] != h and not any(f["decision_id"] == did for f in led["fills"]):
                if {"decision_id": did, "reason": "접수 후 내용이 바뀐 결정"} not in led["rejects"]:
                    led["rejects"].append({"decision_id": did, "reason": "접수 후 내용이 바뀐 결정"})
                continue
            runnable.append(d)
            if quote is not None:
                try:
                    q = quote(t)
                except Exception:
                    q = None
                at = clock()
                if quote_usable(d["market"], at, q):
                    fx = None
                    if d["currency"] == "USD":
                        if fx_days is None:
                            fx_days = fetch("KRW=X")
                        fx = fx_days[sorted(fx_days)[-1]][1]
                    plan[did] = ({"date": at.strftime("%Y-%m-%d"), "open": q["price"], "volume": None, "effective_at": at.isoformat(), "received_at": rec["at"], "quote_time": q["time"].isoformat()}, fx)
                continue
            if t not in series:
                try:
                    series[t] = fetch(t)
                except Exception as e:
                    series[t] = None
                    r = {"decision_id": did, "reason": "시세 실패 " + type(e).__name__}
                    if r not in led["rejects"]:
                        led["rejects"].append(r)
            if series[t]:
                floor = max(D.parse_time(d["observed_at"]), D.parse_time(rec["at"]))
                b = first_bar_after(series[t], floor, d["market"])
                if b and D.parse_time(b["effective_at"]) <= now:       # 개장 시각이 이미 지난 봉만
                    fx = None
                    if d["currency"] == "USD":
                        if fx_days is None:
                            fx_days = fetch("KRW=X")
                        fx = fx_before(fx_days, b["date"])
                    plan[did] = (dict(b, received_at=rec["at"]), fx)
        marks = {}
        for t in led["positions"]:
            if t not in mseries:
                try:
                    mseries[t] = mf(t)
                except Exception:
                    mseries[t] = None
            if mseries.get(t):
                last = sorted(mseries[t])[-1]
                px = mseries[t][last][1]
                if led["positions"][t]["currency"] == "USD":
                    if fx_days is None:
                        fx_days = fetch("KRW=X")
                    px *= fx_days[sorted(fx_days)[-1]][1]
                marks[t] = px
        new, done = L.run_decisions(led, runnable, plan, marks, now)
        held = sorted({f["ticker"] for f in new["fills"]} | set(new["positions"]))   # 이미 판 종목도 보유 중 받은 배당락이 있을 수 있다
        for t in held:                                    # 분할과 배당 반영 후 현금 정산
            try:
                sp, dv = fetch_events(t)
                cur = (new["positions"].get(t) or {}).get("currency") or next((f.get("currency") for f in new["fills"] if f["ticker"] == t), None)
                if cur == "USD" and dv:
                    if fx_days is None:
                        fx_days = fetch("KRW=X")
                    fxd = {k: v[1] for k, v in fx_days.items()}
                else:
                    fxd = {}
                L.apply_corporate_actions(new, t, sp, dv, fxd, now.strftime("%Y-%m-%d"))
            except Exception as e:
                r = {"decision_id": None, "reason": f"분할 배당 조회 실패 {t} {type(e).__name__}"}
                if r not in new["rejects"]:
                    new["rejects"].append(r)
        L.settle_receivables(new, now.strftime("%Y-%m-%d"))
        for t, pos in new["positions"].items():          # 이번 실행에서 새로 산 종목도 최신 종가로 평가
            if t not in marks:
                if t not in mseries:
                    try:
                        mseries[t] = mf(t)
                    except Exception:
                        mseries[t] = None
                if mseries.get(t):
                    px = mseries[t][sorted(mseries[t])[-1]][1]
                    if pos["currency"] == "USD":
                        if fx_days is None:
                            fx_days = fetch("KRW=X")
                        px *= fx_days[sorted(fx_days)[-1]][1]
                    marks[t] = px
        marks_all.update(marks)
        if quote is None or done or new["received"] != orig_received:
            store.save_ledger(root, new)
        ledgers[a] = new
        all_fills += done
    if quote is not None and not all_fills:
        return {}, []                                     # 장중 모드에서 체결이 없으면 요약과 기록을 건드리지 않는다
    summ = store.summary(ledgers, marks_all)
    from . import strategy
    for a, v in summ["accounts"].items():
        v["skipped_decisions"] = skipped_all.get(a, [])
        v["strategy_learning"] = strategy.export_fields(strategy.load(root, a))      # 계좌별 학습 상태(학습 전이면 collecting과 표본 수만)
    firsts = {a: min(f["date"] for f in led["fills"]) for a, led in ledgers.items() if led["fills"]}
    if firsts:
        age = (now.date() - datetime.fromisoformat(min(firsts.values())).date()).days
        rng = "3mo" if age <= 80 else ("1y" if age <= 350 else "5y")       # 장기 보유일수록 기준일이 조회 범위 밖으로 사라지지 않게 범위를 늘린다
        bf = (lambda sym: yahoo_daily(sym, rng=rng)) if fetch is yahoo_daily else fetch
        summ["benchmarks"] = benchmarks(min(firsts.values()), bf)           # 전체 공통 가장 이른 체결일 기준(참고용)
        for a, v in summ["accounts"].items():
            v["vs_voo_pp"], v["benchmarks"] = None, None
            if a in firsts:
                v["benchmarks"] = benchmarks(firsts[a], bf)                   # 계좌별 첫 체결일 기준
                vb = v["benchmarks"].get("VOO")
                if vb:
                    v["vs_voo_pp"] = round(v["return_pct"] - vb["return_pct"], 2)
    summ["history"] = store.append_history(root, now.strftime("%Y-%m-%d"), summ)
    for a, v in summ["accounts"].items():                 # UI 계약: 계좌별 history [{date, equity_krw, return_pct, valuation_complete}]
        v["history"] = [{"date": h["date"], "equity_krw": h["accounts"][a]["equity_krw"], "return_pct": h["accounts"][a]["return_pct"],
                         "valuation_complete": h["accounts"][a].get("valuation_complete", True)} for h in summ["history"] if a in h["accounts"]]
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(dict(summ, generated_at=now.isoformat()), f, ensure_ascii=False, indent=1, sort_keys=True)
    return summ, all_fills
