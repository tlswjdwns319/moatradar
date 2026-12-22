"""거장 심사: 투자자 다섯 명의 관점으로 보유 개별주를 각각 따로 심사한다. 표시와 기록 전용이다.

- 매수, 매도, 점수, 등급에 전혀 쓰지 않는다. paper.py와 aiinvest는 이 모듈을 부르지 않는다(tests/test_panel.py가 지킨다).
- 다섯 명은 서로의 답을 못 본다(호출이 따로다). 의견이 갈리면 갈린 대로 보여 준다.
- 숫자는 SEC 공시와 시세에서 코드가 계산하고, AI는 그 표만 보고 판정한다. 자료에 없는 숫자를 쓰면 그 판정은 버린다(기권).
- 판정은 사람, 종목마다 한 달에 한 번만 기록하고, 정한 기간이 지나면 VOO 대비 결과로 채점한다.

투자자별 관점, 판정 형식, 기권과 채점 방식은 virattt/ai-hedge-fund(MIT, Copyright (c) 2024 Virat Singh)를 참고해 다시 썼다.
이름은 공개된 투자 철학을 흉내 낸 것이고 실제 인물의 의견이 아니다."""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

from . import ai, fundamentals, screen

SUMMARIES = ("summary.json", "summary_buffett.json", "summary_timing.json")
NOT_COMPANY = {"BRK-B", "GLD", "SGOV"}   # 지주사와 현금, 금은 같은 표로 심사할 수 없다
SIGNALS = ("bullish", "neutral", "bearish")
MAX_REASON = 160
FRESH_DAYS = 5    # 이 안에 받은 판정이 있으면 다시 안 묻는다(다시 돌리면 빠진 사람만 채운다)
KEEP_DAYS = 35    # 새로 못 받으면 이 기간까지는 지난 판정을 날짜와 함께 그대로 보여 준다

PERSONAS = {
    "buffett": {"name": "버핏", "days": 365, "view": "사업을 통째로 사서 십 년 들고 갈 주인의 눈으로 본다. 꾸준히 높은 자본수익률, 안정된 이익률, 적은 빚, 진짜 현금흐름을 먼저 보고 그다음 가격이 합리적인지 본다. 평범한 회사를 싸게 사는 것보다 훌륭한 회사를 적당한 값에 사는 걸 택한다. 훌륭해도 너무 비싸면 중립이다."},
    "munger": {"name": "멍거", "days": 365, "view": "뒤집어서 본다. 이 투자가 망한다면 무엇 때문일지부터 찾는다. 나빠지는 이익률, 늘어나는 빚, 무너지는 수익률을 싫어한다. 그림이 분명하지 않으면 어려운 것 더미에 넣고 중립을 준다. 나쁜 것 하나를 받느니 좋은 것 열 개를 놓친다."},
    "graham": {"name": "그레이엄", "days": 365, "view": "안전마진이 전부다. 이미 증명된 이익에 비해 값이 싼지, 재무가 튼튼한지, 이익이 해마다 안정적인지 본다. 미래 성장에 웃돈을 주는 걸 강하게 의심한다. 비싼 것 자체가 부정적인 사실이다."},
    "lynch": {"name": "린치", "days": 365, "view": "먼저 빠른 성장주, 우량주, 느린 성장주, 회생주 중 무엇인지 나눈다. 눈에 보이는 이익 성장률과 이익 대비 가격을 견준다. 성장보다 값이 한참 비싸면 이야기 값을 내는 것이다. 매출 성장이 이익 성장으로 이어지는지 본다."},
    "druckenmiller": {"name": "드러켄밀러", "days": 183, "view": "과거 수준보다 방향이 바뀌는 순간을 본다. 최근 매출과 이익률이 빨라지는지 꺾이는지, 가격이 그 변화를 이미 반영했는지 본다. 비싸도 가속 중이면 살 수 있고, 싸도 나빠지면 함정이다. 뚜렷한 변화가 없으면 중립이다."},
}

PROMPT = (
    "너는 {name}의 공개된 투자 철학을 흉내 내는 심사위원이다.\n관점: {view}\n\n"
    "아래 표에 있는 종목을 하나씩 따로 심사해라. 표에 없는 사실, 뉴스, 기억은 쓰지 마라. '자료 없음'은 모르는 것이지 나쁜 것이 아니다. 판단할 자료가 모자라면 neutral이다.\n"
    "signal은 bullish(지금 값에 좋게 본다), neutral(엇갈리거나 좋지만 비싸다), bearish(사업이 나빠지거나 값이 말이 안 된다) 중 하나다. "
    "confidence는 0에서 100 사이 정수로, 근거가 얼마나 뚜렷한지다.\n"
    "reason은 중학생도 알아듣는 한국어 반말 한 문장, 70자 안쪽이다. 숫자, 영어, 특수기호를 쓰지 마라. 사라거나 팔라고 권하지 마라.\n"
    '답은 JSON 배열만: [{{"ticker":"...","signal":"...","confidence":0,"reason":"..."}}]\n\n{table}'
)


def _load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def held_tickers(paper_dir, profiles=None):
    """세 모의계좌가 들고 있는 개별 기업. ETF, 금, 현금성은 뺀다."""
    from . import paper
    etfs = set(paper.BUFFETT_ETFS) | NOT_COMPANY
    kinds = {t: v.get("kind") for t, v in ((profiles or {}).get("symbols") or {}).items() if isinstance(v, dict)}
    out = set()
    for name in SUMMARIES:
        for p in _load(Path(paper_dir) / name, {}).get("positions", []):
            t = p["ticker"]
            if t not in etfs and kinds.get(t) in (None, "기업"):
                out.add(t)
    return sorted(out)


def yearly(annual, d, n=5):
    """d 이전에 공시된 값만으로 최근 n개 회계연도 표(오래된 것부터). 정정은 그때까지 나온 마지막 값."""
    def by_end(key):
        out = {}
        for r in sorted(annual.get(key) or [], key=lambda r: r["filed"]):
            if r["filed"] < d:
                out[r["end"]] = r["val"]
        return out
    c = {k: by_end(k) for k in ("rev", "op", "ni", "cfo", "capex")}
    rows = []
    for end in sorted(set(c["rev"]) | set(c["ni"]))[-n:]:
        cfo, capex = c["cfo"].get(end), c["capex"].get(end)
        rows.append({"end": end, "rev": c["rev"].get(end), "op": c["op"].get(end), "ni": c["ni"].get(end),
                     "fcf": cfo - capex if cfo is not None and capex is not None else None})
    return rows


def _pct(x):
    return "자료 없음" if x is None else f"{x * 100:.1f}%"


def _bil(x):
    return "자료 없음" if x is None else f"{x / 1e9:.2f}"


def render(ticker, m, years):
    ni = years[-1]["ni"] if years else None
    per = m["mcap"] / ni if m.get("mcap") and ni and ni > 0 else None
    fin = bool(m.get("fin"))
    lines = [f"[{ticker}]" + (" 금융주라 자본수익률은 ROE, 현금흐름은 순이익으로 대신했다" if fin else ""),
             f"이익 대비 가격(PER): {'자료 없음' if per is None else f'{per:.1f}배'}, 현금흐름 수익률: {_pct(m.get('fcfy'))}",
             f"자본수익률: {_pct(m.get('roic'))}, 5년 중 최저: {_pct(m.get('roic5min'))}, 부채비율: {'자료 없음' if m.get('de') is None else f'''{m['de']:.2f}배'''}",
             f"3년 매출 연평균 성장: {_pct(m.get('revcagr3'))}, 3년 이익률 변화: {'자료 없음' if m.get('opm_chg3') is None else f'''{m['opm_chg3'] * 100:+.1f}%p'''}",
             "연도별(10억 달러) 매출/영업이익/순이익/현금흐름:"]
    lines += [f"  {y['end'][:7]}: {_bil(y['rev'])} / {_bil(y['op'])} / {_bil(y['ni'])} / {_bil(y['fcf'])}" for y in years]
    return "\n".join(lines)


def parse(text, tickers):
    """AI 답 검증. 형식이 틀리거나 이유에 숫자나 영어가 섞인 종목은 버린다(그 종목은 기권)."""
    a, b = text.find("["), text.rfind("]")
    if a < 0 or b <= a:
        raise ValueError("JSON 배열 없음")
    out, dup = {}, set()
    for r in json.loads(text[a:b + 1]):
        if not isinstance(r, dict) or r.get("ticker") not in tickers:
            continue
        t, sig, conf, why = r["ticker"], r.get("signal"), r.get("confidence"), r.get("reason")
        if t in out:
            dup.add(t)
        if sig not in SIGNALS or isinstance(conf, bool) or not isinstance(conf, (int, float)) or not 0 <= conf <= 100:
            continue
        why = why.strip() if isinstance(why, str) else ""
        if len(re.findall(r"[가-힣]", why)) < 6 or len(why) > MAX_REASON or re.search(r"[0-9A-Za-z<>]", why):
            continue
        out[t] = {"signal": sig, "confidence": int(round(conf)), "reason": why}
    return {t: v for t, v in out.items() if t not in dup}   # 같은 종목을 두 번 답하면 어느 쪽인지 모르니 버린다


def ask(prompt, tickers, opener=urllib.request.urlopen, sleep=time.sleep):
    """재미나이 한 번 호출(심사위원 한 명, 종목 전부). 실패하면 {} (전부 기권)."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        print("[panel] GEMINI_API_KEY 없음", file=sys.stderr)
        return {}, None
    body = json.dumps({"contents": [{"parts": [{"text": prompt}]}],
                       "generationConfig": {"maxOutputTokens": 16384, "temperature": 0, "responseMimeType": "application/json"}}).encode("utf-8")
    for model in list(ai._order(key, opener)):
        req = urllib.request.Request(f"{ai.BASE}/models/{model}:generateContent", data=body,
                                     headers={"Content-Type": "application/json", "x-goog-api-key": key})
        for attempt in (1, 2, 3):
            try:
                with opener(req, timeout=120) as r:
                    c0 = json.loads(r.read().decode("utf-8"))["candidates"][0]
                if c0.get("finishReason", "STOP") != "STOP":
                    raise ValueError("답 잘림")
                got = parse("".join(x.get("text", "") for x in c0["content"]["parts"] if not x.get("thought")), tickers)
                if got:
                    return got, model
                raise ValueError("쓸 수 있는 판정 없음")
            except urllib.error.HTTPError as e:
                print(f"[panel] {model} HTTP {e.code}", file=sys.stderr)
                if e.code in (404, 429):   # 없는 모델이거나 한도가 없는 모델은 다음 심사위원 때도 안 되니 이번 실행에서 뺀다
                    ai._drop(model)
                if e.code not in (500, 503) or attempt == 3:
                    break
                sleep(30 * attempt)
            except Exception as e:
                print(f"[panel] {model} 실패 {type(e).__name__}", file=sys.stderr)
    return {}, None


def tally(views):
    n = {s: sum(1 for v in views.values() if v["signal"] == s) for s in SIGNALS}
    n["abstain"] = len(PERSONAS) - len(views)
    n["split"] = n["bullish"] > 0 and n["bearish"] > 0
    return n


def log_views(log, symbols, today):
    """사람, 종목, 달마다 첫 판정만 남긴다. 매주 같은 말을 여러 번 세면 표본이 부풀려진다."""
    seen = {(e["who"], e["ticker"], e["date"][:7]) for e in log}
    for t, s in symbols.items():
        for who, v in s["views"].items():
            if v["date"] == today and (who, t, today[:7]) not in seen:
                log.append({"date": today, "who": who, "ticker": t, "signal": v["signal"], "confidence": v["confidence"], "excess": None})
    return log


def grade(log, today, get_rows):
    """기간이 지난 판정을 배당 포함 수익률로 VOO와 비교해 채운다. 가격을 못 구하면 비워 두고 다음에 다시 본다."""
    now = date.fromisoformat(today)
    for e in log:
        due = date.fromordinal(date.fromisoformat(e["date"]).toordinal() + PERSONAS[e["who"]]["days"]).isoformat()
        if e["excess"] is not None or due > now.isoformat():
            continue
        r = []
        for t in (e["ticker"], "VOO"):
            rows = get_rows(t) or []
            a, b = (next((x for x in rows if x[0] >= d), None) for d in (e["date"], due))
            r.append(b[1] / a[1] - 1 if a and b and a[1] > 0 else None)
        if None not in r:
            e["excess"] = round(r[0] - r[1], 6)
    return log


def scorecard(log):
    """중립은 방향이 없어 맞고 틀림을 세지 않는다."""
    out = {}
    for who in PERSONAS:
        mine = [e for e in log if e["who"] == who]
        done = [e for e in mine if e["excess"] is not None and e["signal"] != "neutral"]
        hits = sum((e["excess"] > 0) == (e["signal"] == "bullish") for e in done)
        out[who] = {"graded": len(done), "hits": hits, "pending": sum(e["excess"] is None for e in mine)}
    return out


def collect(tickers, today):
    """SEC 재무와 시세. 한 종목이 실패해도 나머지는 계속하고, 실패한 종목은 심사하지 않는다."""
    from . import edgar
    ciks, facts, missing = fundamentals.load_cik_map(), {}, []
    for t in tickers:
        try:
            raw = edgar.http_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{ciks[t]:010d}.json")
            annual = fundamentals.extract_annual(json.loads(raw.decode("utf-8")))
            rows, splits = screen.fetch(t)
            sh = [r for r in annual.get("shares", []) if r["filed"] < today]
            if sh and any(max(r["filed"] for r in sh) < sd <= today for sd, _ in splits):   # 공시 뒤에 분할하면 주식수가 옛날 기준이라 시가총액이 틀린다
                raise ValueError("분할 뒤 새 공시 전")
            years = yearly(annual, today)
            m = screen.metrics(annual, rows, splits, today)
            if len(years) < 3 or not m.get("mcap"):
                raise ValueError("재무나 시가총액 부족")
            facts[t] = render(t, m, years)
        except Exception as e:
            print(f"[panel] {t} 자료 실패 {type(e).__name__}", file=sys.stderr)
            missing.append(t)
    return facts, missing


def run(facts, missing, prev, now, asker=ask, get_rows=None):
    today = now.date().isoformat()
    age = lambda v: (now.date() - date.fromisoformat(v["date"])).days
    old = {t: {w: v for w, v in s.get("views", {}).items() if w in PERSONAS and v.get("date") and age(v) <= KEEP_DAYS}
           for t, s in prev.get("symbols", {}).items()}
    symbols, models = {t: {"views": dict(old.get(t, {}))} for t in facts}, set()
    for who, p in PERSONAS.items():
        todo = [t for t in facts if who not in symbols[t]["views"] or age(symbols[t]["views"][who]) > FRESH_DAYS]
        if not todo:
            continue
        got, model = asker(PROMPT.format(name=p["name"], view=p["view"], table="\n\n".join(facts[t] for t in todo)), set(todo))
        if model:
            models.add(model)
        for t, v in got.items():
            symbols[t]["views"][who] = {**v, "date": today}
    if not any(s["views"] for s in symbols.values()):
        raise RuntimeError("심사 결과가 하나도 없음. 이전 기록을 그대로 둔다")
    for s in symbols.values():
        s["tally"] = tally(s["views"])
    log = grade(log_views(list(prev.get("log", [])), symbols, today), today, get_rows or (lambda t: None))
    return {"version": 1, "updated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "models": sorted(models) or prev.get("models", []),
            "investors": {k: {"name": p["name"], "days": p["days"]} for k, p in PERSONAS.items()},
            "symbols": symbols, "missing": missing, "scorecard": scorecard(log), "log": log}


def main(data_dir):
    d = Path(data_dir) / "paper"
    now = datetime.now(timezone.utc)
    tickers = held_tickers(d, _load(d / "company_profiles.json", {}))
    facts, missing = collect(tickers, now.date().isoformat())
    if not facts:
        raise RuntimeError("심사할 자료가 하나도 없음")
    cache = {}

    def rows(t):
        if t not in cache:
            try:
                cache[t] = screen.fetch(t)[0]
            except Exception:
                cache[t] = None
        return cache[t]
    out = run(facts, missing, _load(d / "panel.json", {}), now, get_rows=rows)
    (d / "panel.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    lines = []
    for t, s in out["symbols"].items():
        c = s["tally"]
        lines.append(f"{t}: 긍정 {c['bullish']} 중립 {c['neutral']} 부정 {c['bearish']} 기권 {c['abstain']}" + (" (의견 갈림)" if c["split"] else ""))
    return lines + ([f"자료 부족: {', '.join(missing)}"] if missing else [])
