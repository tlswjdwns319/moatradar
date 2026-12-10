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
        if name == "미국":
            try:
                ex, re_ = classify_failures()
                by = {}
                for sym in fail:
                    e, nm = ex.get(sym, ("목록없음", ""))
                    kind = "워런트/유닛/권리형(티커 끝 W,U,R 5자)" if re_.match(r"^[A-Z]{4}[WUR]$", sym) else e
                    by[kind] = by.get(kind, 0) + 1
                print("실패 분류(거래소):", dict(sorted(by.items(), key=lambda x: -x[1])))
                allx = {}
                for sym in syms:
                    allx[ex.get(sym, ("목록없음", ""))[0]] = allx.get(ex.get(sym, ("목록없음", ""))[0], 0) + 1
                print("전체 대상 거래소 분포:", dict(sorted(allx.items(), key=lambda x: -x[1])))
                print("실패 404 전체 목록:", ",".join(sorted(k for k, v in fail.items() if v == "http_404")))
            except Exception as e:
                print("실패 분류 오류:", repr(e)[:150])
    if os.environ.get("DART_API_KEY"):
        try:
            dart_test()
            krfin_test(int(os.environ.get('AIDATA_KRFIN_N', '150')))
        except Exception as e:
            print("DART 시험 오류:", type(e).__name__, str(e)[:200].replace(os.environ.get("DART_API_KEY", "x"), "***"))
    return 0


def dart_test():
    from . import dart
    cc = dart.corp_codes()
    print(f"DART 상장사 corp_code {len(cc)}개, 삼성전자(005930) -> {cc.get('005930')}")
    for y in (2025, 2024):
        st, msg, rows = dart.financials(cc["005930"], y)
        print(f"삼성전자 {y} 연결재무 status={st} msg={msg} 계정 {len(rows)}개")
        for r in rows[:400]:
            if r.get("account_nm") in ("매출액", "영업이익", "당기순이익", "자산총계", "부채총계", "자본총계") and r.get("sj_div") in ("IS", "CIS", "BS"):
                print("  ", r["sj_div"], r["account_nm"], r.get("thstrm_amount"))
        if rows:
            break


def classify_failures():
    """실패 종목을 SEC 거래소 정보로 분류한다. (거래소별, 워런트와 유닛 같은 파생 티커별)"""
    import re as _re
    from .. import edgar
    j = json.loads(edgar.http_get("https://www.sec.gov/files/company_tickers_exchange.json").decode("utf-8"))
    ex = {market.yahoo_symbol(r[2]): (r[3] or "none", r[1]) for r in j["data"]}
    return ex, _re


def krfin_test(n, workers=3):
    """한국 종목 표본으로 5개 체크 중 시총이 필요 없는 4개의 계산 성공률을 잰다(시총은 다음 단계).
    종목마다 재무 종류(연결, 별도)를 한 번만 정해서 두 연도에 같게 쓴다. 호출마다 시간을 잰다."""
    import random
    import time
    from concurrent.futures import ThreadPoolExecutor
    from . import dart, krfin
    cc = dart.corp_codes()
    codes = sorted(cc)
    random.Random(7).shuffle(codes)
    sample = (["005930"] + [c for c in codes if c != "005930"])[:n]
    t0 = time.time()
    calls = []

    def one(c):
        for kind in ("CFS", "OFS"):
            parts, bad = [], None
            for by in (2025, 2022):
                t1 = time.time()
                st, msg, rows = dart.financials(cc[c], by, kind)
                calls.append(time.time() - t1)
                if st == "000":
                    parts.append(krfin.extract(rows, by))
                else:
                    bad = f"{by}_{kind}_status_{st}"
                    break
            if not bad:
                return c, kind, parts, None
            if kind == "OFS" or not bad.startswith("2025_CFS_status_013"):
                return c, kind, parts, bad
        return c, "OFS", [], "none"

    ok, miss_count, fail, kinds, shown = 0, {}, {}, {}, 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for c, kind, parts, bad in ex.map(one, sample):
            try:
                if bad or not parts:
                    fail[c] = bad or "empty"
                    continue
                kinds[kind] = kinds.get(kind, 0) + 1
                r = krfin.checks(krfin.merge(*parts), None)
                m4 = [k for k in r["missing"] if k != "fcfy"]
                if not m4:
                    ok += 1
                for k in m4:
                    miss_count[k] = miss_count.get(k, 0) + 1
                if c == "005930" or (m4 and shown < 6):
                    shown += 1
                    print(c, kind, {k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items()})
            except Exception as e:
                fail[c] = type(e).__name__
    reasons = {}
    for w in fail.values():
        reasons[w] = reasons.get(w, 0) + 1
    cs = sorted(calls) or [0]
    print(f"표본 {len(sample)}개, 4개 체크 모두 계산 {ok}개, 실패 {len(fail)}개 {reasons}, 항목별 누락 {miss_count}, 재무 종류 {kinds}")
    print(f"호출 {len(calls)}회, 소요 {time.time() - t0:.0f}초, 호출당 중앙값 {cs[len(cs) // 2]:.2f}초, 90퍼센트 {cs[int(len(cs) * 0.9)]:.2f}초, 최대 {cs[-1]:.2f}초")


def exec_main():
    """aiexec: data/ai 아래 결정을 실제 시세로 체결한다(수동 실행용)."""
    from datetime import datetime, timezone
    from . import execute
    from . import autonomy
    root = os.environ.get("AIROOT", "data/ai")
    gate = autonomy.make_gate(autonomy.load(os.environ.get("AI_AUTONOMY", "ai/AUTONOMY.json")))   # 승인 파일이 없으면 모든 계좌가 초안 전용
    from . import joint
    accounts = ["gpt", "claude"] + (["joint"] if joint.auth_status("ai")["verified"] else [])      # 공동 계좌는 서명 인증이 검증된 뒤에만 장부가 생긴다
    summ, fills = execute.run(root, accounts, datetime.now(timezone.utc), gate=gate)
    from . import stock_history
    try:
        stock_history.update(root, datetime.now(timezone.utc), lambda t: execute.yahoo_daily(t, rng="5y"))
    except Exception as exc:
        print("[stock_history]", type(exc).__name__)
    print(f"체결 {len(fills)}건")
    print(json.dumps(summ, ensure_ascii=False, indent=1)[:3000])
    return 0


def trigger_main(quote=None, daily=None):
    """aitrigger: 장중 조건 주문 실행기. 정규장이 아니면 바로 끝난다. 하는 일은 셋이다.
    1) 청산과 익절 규칙을 장중 가격으로 판단해 매도 결정(order_type now)을 만든다(decide_main, 자율 승인된 계좌만 파일을 씀).
    2) order_type now나 limit인 살아 있는 결정을 정규장 중 신선한 시세로 체결한다(지정가는 조건이 맞을 때만).
    3) 체결이 있었을 때만 일반 실행을 한 번 더 돌려 요약을 갱신한다. 체결이 없으면 아무 파일도 안 바뀐다.
    LLM을 부르지 않는다. 판단은 분석 파일에 미리 적혀 있고 이 함수는 가격 조건만 본다."""
    from datetime import datetime, timezone
    from . import autonomy, execute, joint
    now = datetime.now(timezone.utc)
    if not any(execute.session_open(m, now) for m in ("KR", "US")):
        print("정규장 시간이 아님, 종료")
        return 0
    quote = quote or execute.yahoo_quote
    daily = daily or execute.yahoo_daily
    root = os.environ.get("AIROOT", "data/ai")
    gate = autonomy.make_gate(autonomy.load(os.environ.get("AI_AUTONOMY", "ai/AUTONOMY.json")))
    accounts = ["gpt", "claude"] + (["joint"] if joint.auth_status("ai")["verified"] else [])
    clock = lambda: datetime.now(timezone.utc)          # 시세 시각이 실행 시작 시각보다 뒤인 것은 정상이라 받은 뒤의 시각으로 검사한다
    decide_main(fetch=execute.live_fetch(daily, quote, now, clock=clock))
    _, fills = execute.run(root, accounts, now, fetch=daily, gate=gate, quote=quote, clock=clock)
    print(f"장중 체결 {len(fills)}건")
    if fills:
        execute.run(root, accounts, now, fetch=daily, gate=gate, mark_fetch=execute.live_fetch(daily, quote, now, clock=clock))   # 요약과 평가 갱신: 평가가도 체결에 쓴 실시간 시세로 맞춘다
    return 0


def demo_main():
    """aidemo: 임시 폴더에 시험 결정(Claude 계좌 VOO 50퍼센트, KODEX200 20퍼센트)을 만들어 끝까지 돌린다. 레포에 쓰지 않는다."""
    import tempfile
    from datetime import datetime, timedelta, timezone
    from . import execute
    now = datetime.now(timezone.utc)
    root = tempfile.mkdtemp()
    obs = (now - timedelta(days=6)).replace(hour=2, minute=0, second=0, microsecond=0)
    for did, tk, mk, cur, w in (("claude-demo-voo-0001", "VOO", "US", "USD", 0.5), ("claude-demo-kodex200-0001", "069500.KS", "KR", "KRW", 0.2)):
        d = {"decision_id": did, "account_id": "claude", "author": "claude", "model_id": "demo", "strategy_version": "demo", "ticker": tk, "market": mk,
             "currency": cur, "action": "buy", "target_weight": w, "order_type": "next_open", "observed_at": obs.isoformat(),
             "expires_at": (obs + timedelta(days=7)).isoformat(), "rationale": "end to end demo", "source_ids": [], "state": "proposed"}
        os.makedirs(os.path.join(root, "decisions", "claude"), exist_ok=True)
        json.dump(d, open(os.path.join(root, "decisions", "claude", did + ".json"), "w", encoding="utf-8"))
    for sym in ("VOO", "069500.KS", "AAPL", "005930.KS"):
        print("이벤트", sym, execute.yahoo_events(sym))
    for sym in ("VOO", "KRW=X", "069500.KS"):
        dd = execute.yahoo_daily(sym)
        print("원본", sym, {k: v for k, v in sorted(dd.items())[-6:]})
    summ, fills = execute.run(root, ["claude"], now, received_at=lambda d: d["observed_at"])      # 데모는 관찰 시각에 접수된 것으로 가정
    print(f"데모 체결 {len(fills)}건")
    for f in fills:
        print(f["ticker"], f["side"], f["date"], f["effective_at"], f"가격(원) {f['price_krw']:.1f}", f"금액(원) {f['amount_krw']:.0f}", f"수수료(원) {f['fee_krw']:.0f}")
    print("벤치마크:", json.dumps(summ.get("benchmarks"), ensure_ascii=False))
    print("계좌 요약:", {k: {kk: vv for kk, vv in v.items() if kk in ("equity_krw", "return_pct", "vs_voo_pp", "fills", "rejects")} for k, v in summ["accounts"].items()})
    return 0


WATCH_MAX = 30


def watchlist(authored, acc):
    """AI가 직접 정한 조사 종목. 형식이 틀리면 조용히 무시하지 않고 비운다(증거 수집이 잘못된 입력으로 깨지지 않게). 티커 형식과 개수 상한만 확인한다."""
    import re
    try:
        j = json.load(open(os.path.join(authored, "research", acc, "watchlist.json"), encoding="utf-8"))
        ts = j["tickers"]
        if not isinstance(ts, list) or not isinstance(j.get("why"), str) or len(j["why"].strip()) < 20:
            return set()
        ok = [x for x in ts if isinstance(x, str) and re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,9}", x)]
        return set(ok[:WATCH_MAX])
    except (OSError, ValueError, KeyError, TypeError):
        return set()


def _watch_tickers(root, authored="ai"):
    """증거를 모을 종목: 분석 파일에 적힌 종목과 AI 계좌 보유 종목. 사람이 지정하지 않아도 판단 대상이 자동으로 따라온다."""
    t = set()
    base = os.path.join(authored, "analysis")
    for acc in (os.listdir(base) if os.path.isdir(base) else []):
        for fn in os.listdir(os.path.join(base, acc)):
            if fn.endswith(".json"):
                a = json.load(open(os.path.join(base, acc, fn), encoding="utf-8"))
                t.add(a["core"]["ticker"])
                t |= {s["ticker"] for s in a.get("satellite", [])}
    for acc in ("gpt", "claude"):                                                   # 각 AI가 스스로 정한 조사 대상(ai/research/<계좌>/watchlist.json)
        t |= watchlist(authored, acc)
    for acc in ("gpt", "claude"):
        p = os.path.join(root, "ledgers", acc + ".json")
        if os.path.exists(p):
            t |= set(json.load(open(p, encoding="utf-8"))["positions"])
    t |= {x.strip() for x in os.environ.get("AI_EXTRA_TICKERS", "").split(",") if x.strip()}       # 시험과 수동 확인용 추가 종목
    return sorted(t)


def _kr_corp_codes(dart, errors, tries=3):
    """DART 회사코드 목록. 계속 실패하면 빈 목록으로 두고(KR은 시세와 뉴스만) 나머지 수집은 계속한다."""
    for n in range(tries):
        try:
            return dart.corp_codes()
        except Exception as e:                                             # 예외 이름만 남긴다(요청 주소에 키가 들어 있다)
            name = type(e).__name__
            print("DART 회사코드 실패", f"{n + 1}/{tries}", name)
    errors.append(f"KR corp_codes {name}")
    return {}


def evidence_main():
    """aievidence: 관찰 종목의 시세, 뉴스 제목, 공시, 재무 증거 팩을 data/ai/evidence/<날짜>/ 에 만든다(Actions에서만 네트워크 가능)."""
    import urllib.request
    from datetime import datetime, timezone
    from .. import edgar
    from . import dart, evidence as E, rules
    root = os.environ.get("AIROOT", "data/ai")
    now = datetime.now(timezone.utc)
    ciks = {r["ticker"]: r["cik_str"] for r in json.loads(edgar.http_get("https://www.sec.gov/files/company_tickers.json").decode("utf-8")).values()}
    kr_codes = None
    errors = []
    for tk in _watch_tickers(root, os.environ.get("AI_AUTHORED", "ai")):
        mk, _ = rules.infer_market(tk)
        fetchers = {"summary": market.fetch_summary,
                    "news": lambda t: urllib.request.urlopen(urllib.request.Request(f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={t}&region=US&lang=en-US", headers=market.UA), timeout=25).read().decode("utf-8")}
        if mk == "US" and tk in ciks:
            cik = f"{int(ciks[tk]):010d}"
            fetchers["filings"] = lambda t, c=cik: json.loads(edgar.http_get(f"https://data.sec.gov/submissions/CIK{c}.json").decode("utf-8"))
            fetchers["facts"] = lambda t, c=cik: json.loads(edgar.http_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{c}.json").decode("utf-8"))
        elif mk == "KR" and os.environ.get("DART_API_KEY"):
            if kr_codes is None:
                kr_codes = _kr_corp_codes(dart, errors)
            cc = kr_codes.get(tk.split(".")[0])
            if cc:
                from datetime import timedelta
                fetchers["kr_history"] = lambda t, c=cc: dart.v2_history(c, now.year)
                fetchers["kr_industry"] = lambda t, c=cc: dart.industry(c)
                fetchers["filings"] = lambda t, c=cc: json.loads(dart._get("list.json", {"corp_code": c, "bgn_de": (now - timedelta(days=120)).strftime("%Y%m%d"), "end_de": now.strftime("%Y%m%d"), "page_count": 30}).decode("utf-8"))
        pack, errs = E.collect(tk, mk, fetchers, now)
        errors += errs
        try:
            E.save_pack(root, now.strftime("%Y-%m-%d"), pack)
        except ValueError as e:                                              # 한 종목의 저장 거부가 나머지 종목 수집을 막지 않게 한다. 오류는 숨기지 않고 남긴다
            errors.append(f"{tk} 저장 거부: {str(e)[:160]}")
            print(tk, "저장 거부:", str(e)[:200])
            continue
        kinds = {}
        for i in pack["items"]:
            kinds[i["kind"]] = kinds.get(i["kind"], 0) + 1
        print(tk, len(pack["items"]), "items", kinds, errs)
        for i in pack["items"][:3]:
            print("   ", i["kind"], (i.get("published_at") or "")[:10], i["title"][:90])
    print("오류", len(errors), errors[:10])
    return 0


def export_main():
    """aiexport: UI에 줄 data/ai/community.json 생성. 검증 실패 파일은 싣지 않고 rejected_files에 남긴다."""
    from datetime import datetime, timezone
    from . import community, evidence as E, store
    root = os.environ.get("AIROOT", "data/ai")
    ledgers = {a: store.load_ledger(root, a) for a in ("gpt", "claude")}
    out = community.write_community(root, datetime.now(timezone.utc), E.known_ids(root), ledgers, os.environ.get("AI_AUTHORED", "ai"))
    print("의견", len(out["opinions"]), "분석", len(out["analyses"]), "판단기록", len(out["reviews"]), "공동 스레드", len(out["joint"]["threads"]), "거부 파일", len(out["rejected_files"]))
    for r in out["rejected_files"][:10]:
        print(" 거부:", r)
    return 0


def latest_marks(ledger, fetch):
    """보유 종목의 최신 종가(현지통화)와 원화 평가액. 시세를 못 받은 종목은 빠진다(규칙이 판단 불가로 보류하게)."""
    last, val, fx = {}, {}, None
    for t, p in ledger["positions"].items():
        if p["shares"] <= 0:
            continue
        try:
            bars = fetch(t)
            px = bars[max(bars)][1]
            if p["currency"] == "USD":
                fxb = fx if fx is not None else fetch("KRW=X")
                fx = fxb
                rate = fxb[max(fxb)][1]
            else:
                rate = 1.0
            if px and px > 0 and rate and rate > 0:
                last[t], val[t] = px, p["shares"] * px * rate
        except Exception as e:
            print("시세 실패(규칙 판단 보류):", t, type(e).__name__)
    return last, val


def decide_main(fetch=None):
    """aidecide: 승인된(approved_for_decision + 상대 AI 교차검증 + 해시 잠금) 분석만 결정 파일로 바꾼다. LLM 호출 없음, 비용 없음.
    분석 검증이 하나라도 실패하면 매수뿐 아니라 청산도 만들지 않는다(변조된 분석의 규칙으로 매도가 나가면 안 된다).
    자율 모드가 아닌 계좌는 파일을 쓰지 않고 만들어질 결정만 출력한다(초안 전용). 보유 종목의 가격과 손실 청산 규칙은 최신 종가로 판단하고, 시세를 못 받으면 보류로 보고한다.
    접수되지 않은 채 만료된 청산 결정은 새 만료 시각으로 다시 만든다(접수된 결정은 그대로 둔다). 공동 계좌는 합의와 서명이 검증된 제안만 결정이 된다."""
    from datetime import datetime, timezone
    from . import autonomy, evidence as E, joint, learning, journal, rules, store, strategy, decision as D
    from . import execute
    fetch = fetch or execute.yahoo_daily
    now = datetime.now(timezone.utc)
    root = os.environ.get("AIROOT", "data/ai")
    authored = os.environ.get("AI_AUTHORED", "ai")
    cfg = autonomy.load(os.environ.get("AI_AUTONOMY", os.path.join(authored, "AUTONOMY.json")))
    known = E.known_ids(root)
    total = 0

    def write(acct, mode, d):
        nonlocal total
        ddir = os.path.join(root, "decisions", acct)
        if mode == "autonomous":
            os.makedirs(ddir, exist_ok=True)
            json.dump(d, open(os.path.join(ddir, d["decision_id"] + ".json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            total += 1
        print(acct, "[쓰기]" if mode == "autonomous" else "[초안 전용, 쓰지 않음]", d["action"], d["ticker"], d.get("target_weight") or (str(int(d["target_amount"])) + "원" if d.get("target_amount") else "전량"))

    for acct in ("gpt", "claude"):
        mode = autonomy.mode(cfg, acct, authored)
        ddir = os.path.join(root, "decisions", acct)
        led = store.load_ledger(root, acct)
        existing = set()
        for n in sorted(os.listdir(ddir)) if os.path.isdir(ddir) else []:
            if not n.endswith(".json"):
                continue
            did = n[:-5]
            try:
                old = json.load(open(os.path.join(ddir, n), encoding="utf-8"))
                expired_unreceived = did not in led.get("received", {}) and D.parse_time(old["expires_at"]) <= now
            except (ValueError, KeyError, TypeError):
                expired_unreceived = False
            if "-exit-" in did and expired_unreceived:
                continue                                    # 시장이 닫혀 있다가 만료된 청산은 같은 id로 새 만료 시각을 달아 다시 낸다
            existing.add(did)
        lessons = learning.load_lessons(authored, acct)
        tcap = journal.tactical_cap(journal.build_report(authored, root, now.date(), known)["calibration"].get(acct))      # 판돈은 맞힌 만큼만(전술 칸 천장)
        adir = os.path.join(authored, "analysis", acct)
        approved = []
        for fn in sorted(os.listdir(adir)) if os.path.isdir(adir) else []:
            if not fn.endswith(".json"):
                continue
            try:
                a = json.load(open(os.path.join(adir, fn), encoding="utf-8"))
            except ValueError:
                print(acct, fn, "JSON 오류, 건너뜀")
                continue
            if a.get("status") == "approved_for_decision":
                approved.append((str(a.get("created_at")), fn, a))
        approved.sort(key=lambda x: (x[0], x[1]))
        # 다른 계좌 명의(joint 등) 분석은 진입과 재투자에 안 쓴다. 이 계좌 승인본에 없는 보유 종목의 청산 규칙만 빌려 쓰고, 매도 결정은 이 계좌 명의로 낸다
        # (그대로 내면 장부가 "다른 계좌의 결정"으로 거부해서 손절이 안 걸린다)
        covered = {s.get("ticker") for x in approved if x[2].get("account_id") == acct for s in x[2].get("satellite", [])}
        approved.sort(key=lambda x: x[2].get("account_id") == acct)      # 안정 정렬: 빌려 쓰는 분석이 앞, 자기 최신 승인본이 맨 뒤
        busy, committed = set(), 0.0                         # 체결 안 된 채 살아 있는 주문이 있는 종목과, 이미 재투자로 약속된 비중
        outstanding, exiting = {}, set()                    # 분할 진입으로 나갔지만 아직 체결 안 된 금액(종목별 원)과, 청산 주문이 살아 있는 종목
        filled_ids = {f.get("decision_id") for f in led["fills"]} | {r.get("decision_id") for r in led.get("rejects", [])}
        for did in existing:
            try:
                old = json.load(open(os.path.join(ddir, did + ".json"), encoding="utf-8"))
                unexpired = D.parse_time(old["expires_at"]) > now
                live = did not in led.get("received", {}) and unexpired
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if live:
                busy.add(old.get("ticker"))
                if old.get("action") == "buy" and "-sweep-" in did:
                    committed += old.get("target_weight") or 0.0
            if unexpired and did not in filled_ids:          # 접수됐든 아니든 체결도 거부도 안 된 살아 있는 주문
                if old.get("action") == "buy" and "-sweep-" not in did:
                    outstanding[old.get("ticker")] = outstanding.get(old.get("ticker"), 0.0) + float(old.get("target_amount") or (old.get("target_weight") or 0.0) * led["seed_krw"])
                elif old.get("action") == "sell":
                    exiting.add(old.get("ticker"))
        for idx, (_, fn, a) in enumerate(approved):
            mine = a.get("account_id") == acct
            active = mine and idx == len(approved) - 1                # 계좌마다 활성 분석은 가장 최근 승인본 하나. 옛 승인본은 이미 보유한 포지션의 청산 규칙에만 쓴다(진입과 재투자는 중복 배정되므로 안 만든다)
            plan, errs = rules.entry_decisions(a, now, known, lessons, existing, tcap)
            if errs:
                print(acct, fn, "거부(청산도 만들지 않음):", errs[:3])
                continue
            ds = []
            last, val = latest_marks(led, fetch) if led["positions"] else ({}, {})
            hits = rules.triggered_exits(a, led, last, val, now.date().isoformat())
            if not mine:
                hits = [h for h in hits if h[0] not in covered | exiting]
            ex = rules.exit_decisions(a if mine else dict(a, account_id=acct), hits, now, existing)
            if not mine:
                exiting |= {d["ticker"] for d in ex}
            if active:                                       # 목표 비중은 도달할 모양이고, 오늘 사는 양은 하루 총량 상한 안에서 나눠서 낸다
                sst = strategy.load(root, acct)                # 계좌별 학습 상태(활성 버전이 학습된 것일 때만 배분을 조금 기울인다)
                feats = {d["ticker"]: strategy.latest_features(known, d["ticker"], now.isoformat()) for d in plan}
                tl = strategy.tilt(sst, feats)
                ds, serr = rules.stage_entries(plan, led, now, outstanding, exiting | {h[0] for h in hits}, existing, tl)
                if serr:
                    print(acct, fn, "분할 진입 거부:", serr[:3])
                if ds and mode == "autonomous":                # 반영한 버전과 결과를 남긴다(학습 전이면 version v0, 보정 없음). 초안 전용 계좌는 파일을 쓰지 않는다
                    sst["applied"] = (sst.get("applied") or [])[-29:] + [{"at": now.isoformat(), "version": sst["active"], "tilt": tl, "decisions": [{"id": d["decision_id"], "ticker": d["ticker"], "target_amount": d.get("target_amount")} for d in ds]}]
                    strategy.save(root, sst)
            for h in hits:
                if "판단 불가" in h[2]:
                    print(acct, fn, "보류:", h[0], h[2])
            if active:
                skip = busy | {d["ticker"] for d in ex}      # 대기 중인 주문이나 오늘 청산하는 종목에는 재투자 안 함
                sw, swerr = rules.sweep_decisions(a, led, val, now, existing, skip, committed) if val or not led["positions"] else ([], ["시세 없음"])
                ds += sw
            ds += ex
            for d in ds:
                write(acct, mode, d)
                existing.add(d["decision_id"])
        odir = os.path.join(authored, "orders", acct)                    # AI가 판단으로 직접 내는 주문(팔고 싶으면 팔고 사고 싶으면 산다)
        orders = []
        for fn in sorted(os.listdir(odir)) if os.path.isdir(odir) else []:
            if fn.endswith(".json"):
                try:
                    orders.append(json.load(open(os.path.join(odir, fn), encoding="utf-8")))
                except ValueError:
                    print(acct, "orders", fn, "JSON 오류, 건너뜀")
        ods, oerr = rules.discretionary_decisions(acct, orders, led, known, now, existing)
        for e in oerr:
            print(acct, "주문 거부:", e)
        for d in ods:
            write(acct, mode, d)
            existing.add(d["decision_id"])
    jdir = os.path.join(authored, "joint")
    jmode = autonomy.mode(cfg, "joint", authored)
    for fn in sorted(os.listdir(jdir)) if os.path.isdir(jdir) else []:
        if not fn.endswith(".json") or fn in ("KEYS.json", "AUTH.json"):
            continue
        try:
            t = json.load(open(os.path.join(jdir, fn), encoding="utf-8"))
        except ValueError:
            continue
        d, errs = joint.make_joint_decision(t, now, authored)
        if d is None:
            if t.get("status") == "consensus":
                print("joint", fn, "결정 안 만듦:", errs[:2])
            continue
        if os.path.exists(os.path.join(root, "decisions", "joint", d["decision_id"] + ".json")):
            continue
        write("joint", jmode, d)
    print(f"결정 파일 {total}개 작성")
    return 0


def signals_main():
    """aisignals: 시장한테 먼저 묻는다. 유동성 큰 미국 종목들의 5년 수정종가로 신호별 VOO 대비 초과수익 예측력을 잰다. 결과는 data/ai/research/signals.json.
    AI_SIGNALS_N(기본 400)개 종목. 읽기만 하고 장부와 결정은 건드리지 않는다."""
    import urllib.request
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timezone
    from .. import edgar
    from . import execute, market, signals
    n = int(os.environ.get("AI_SIGNALS_N", "400") or 400)
    syms = market.us_universe(json.loads(edgar.http_get("https://www.sec.gov/files/company_tickers.json").decode("utf-8")))[:n * 2]     # SEC 목록은 대체로 시가총액 큰 순서
    bench = execute.yahoo_daily("VOO", rng="5y")
    dates = sorted(bench)

    def one(sym):
        try:
            d = execute.yahoo_daily(sym, rng="5y")
            return sym, d if len(d) > 400 else None
        except Exception:
            return sym, None
    with ThreadPoolExecutor(8) as ex:
        got = dict(x for x in ex.map(one, syms) if x[1])
    got = dict(list(got.items())[:n])
    prices = {s: [d[t][3] if t in d else None for t in dates] for s, d in got.items()}      # 수정종가(배당과 분할 반영)
    out = signals.study(prices, dates, [bench[t][3] for t in dates])
    rep = {"generated_at": datetime.now(timezone.utc).isoformat(), "names": len(prices), "days": len(dates), "from": dates[0], "to": dates[-1], "horizon_days": 21,
           "caveat": signals.__doc__, "signals": {s: dict(out[s], verdict=signals.verdict(out[s])) for s in out}}
    os.makedirs(os.path.join(os.environ.get("AIROOT", "data/ai"), "research"), exist_ok=True)
    json.dump(rep, open(os.path.join(os.environ.get("AIROOT", "data/ai"), "research", "signals.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"종목 {len(prices)}개, {dates[0]} ~ {dates[-1]} ({len(dates)}거래일)")
    for s, r in rep["signals"].items():
        print(f"{s:10s} {r['verdict']:6s} IC {r.get('ic_mean')} 상위초과 {r.get('top_excess_mean')} 상하위차 {r.get('top_minus_bottom')} 연도 {r.get('years_positive')} {r.get('by_year')}")
    return 0


def krscreen_main():
    """aikrscreen: 코스피, 코스닥 전체를 DART 재무로 훑어 후보를 뽑는다(읽기 전용, data/ai/screen 아래만 씀). 하루 호출 한도 때문에 이어서 돈다."""
    import time
    from datetime import datetime, timezone
    from . import dart, krscreen
    root = os.environ.get("AIROOT", "data/ai")
    now = datetime.now(timezone.utc)
    year = now.year - 1
    cc = dart.corp_codes()
    names = {}
    codes = sorted(cc)
    path = os.path.join(root, "screen", "kr_stage1.json")
    state = {}
    if os.path.exists(path):
        old = json.load(open(path, encoding="utf-8"))
        if old.get("year") == year:
            state = old.get("results", {})
    limit = int(os.environ.get("KRSCREEN_LIMIT", "0") or 0)
    if limit:
        codes = codes[:limit]

    def fin(c, y, div):
        st, _msg, rows = dart.financials(cc[c], y, div)
        return st, rows
    done = krscreen.run_stage1(codes, names, fin, state, year, budget_s=int(os.environ.get("KRSCREEN_BUDGET", "900")), workers=int(os.environ.get("KRSCREEN_WORKERS", "8")))
    covered = sum(1 for c in codes if c in state)
    ok = sum(1 for v in state.values() if v.get("m"))
    krscreen.save(path, {"year": year, "updated": now.isoformat(), "results": state})
    rows = [{"code": c, "m": v["m"]} for c, v in state.items() if v.get("m")]
    cands = krscreen.rank_candidates(rows, top=40)

    def shares(c, y):
        st, rws = dart.shares(cc[c], y)
        return krscreen.common_shares(rws)

    def price(c):
        return krscreen.pick_price(c, market.fetch_summary)

    full = krscreen.stage2(cands, shares, price)
    out = {"built_at": now.isoformat(), "year": year, "universe": len(codes), "covered": covered, "with_metrics": ok, "candidates": full,
           "note": "검증 대상 후보이며 매수 신호가 아니다. 단일 시점 재무, 생존 편향, 일회성 이익 미제거."}
    krscreen.save(os.path.join(root, "screen", "kr_candidates.json"), out)
    print(f"처리 {done}개, 누적 {covered}/{len(codes)}, 지표 계산 {ok}개, 후보 {len(full)}개")
    for e in full[:15]:
        print(e["code"], round(e["m"]["rev_cagr2"] * 100), "%성장", round(e["m"]["opm"] * 100), "%마진", "FCF수익률", None if e.get("fcf_yield") is None else round(e["fcf_yield"] * 100, 1), "12m", None if e.get("ret_12m") is None else round(e["ret_12m"] * 100), e.get("stage2_error", ""))
    return 0


def krverify_main():
    """aikrverify: 한국 스크리닝 후보를 공시 위험, 최신 분기 추세, 규모, 가치로 다시 거른다(읽기 전용, data/ai/screen 아래만 씀)."""
    from datetime import timedelta
    from . import dart, krscreen, krverify
    root = os.environ.get("AIROOT", "data/ai")
    now = datetime.now(timezone.utc)
    cands = json.load(open(os.path.join(root, "screen", "kr_candidates.json"), encoding="utf-8"))["candidates"]
    cc, names = dart.corp_codes(), dart.corp_names()
    out = []
    for c in cands:
        code = c["code"]
        e = {"code": code, "name": names.get(code), "symbol": c.get("symbol"), "m": c["m"], "fcf_yield": c.get("fcf_yield"), "mcap": c.get("mcap"),
             "ret_12m": c.get("ret_12m"), "ret_1m": c.get("ret_1m"), "liquid": c.get("liquid"), "data_suspect": c.get("data_suspect")}
        try:
            st, rows = dart.filings(cc[code], (now - timedelta(days=180)).strftime("%Y%m%d"), now.strftime("%Y%m%d"))
            red, watch = krverify.title_flags(rows)
            e["filings_checked"] = len(rows)
            e["filings_window"] = [(now - timedelta(days=180)).strftime("%Y%m%d"), now.strftime("%Y%m%d")]
        except Exception as ex:
            red, watch, e["filings_error"] = {}, {}, type(ex).__name__
            red = {"공시 확인 실패": [{"rcept_no": None, "report_nm": type(ex).__name__, "rcept_dt": None, "corrected": False}]}
        q = {"rev_yoy": None, "op_yoy": None}
        for rc in ("11014", "11012"):
            try:
                for div in ("CFS", "OFS"):
                    stt, _m, rws = dart.financials(cc[code], now.year, div, rc)
                    if rws:
                        q = krverify.quarter_trend(rws, report=rc, fs_div=div)
                        break
                if q.get("rev_yoy") is not None:
                    break
            except Exception as ex:
                q["error"] = type(ex).__name__
        e.update({"red": red, "watch": watch, "quarter": q})
        e["verdict"] = krverify.judge(c, red, watch, q)
        out.append(e)
    passed = [e for e in out if e["verdict"]["status"] == "pass"]
    review = [e for e in out if e["verdict"]["status"] == "review_required"]
    krscreen.save(os.path.join(root, "screen", "kr_verify.json"), {"built_at": now.isoformat(), "checked": len(out), "passed": len(passed), "review_required": len(review), "items": out,
                  "note": "걸러내기 결과이며 매수 신호가 아니다. 키워드는 공시 제목 기준이고 일회성 이익과 업황은 사람이나 상대 AI가 확인해야 한다."})
    print(f"검증 {len(out)}개, 통과 {len(passed)}개, 확인 필요 {len(review)}개")
    for e in out:
        v = e["verdict"]
        q = e["quarter"]
        print("KRV", v["status"].upper(), e["code"], e["name"], "FCF수익률", None if e["fcf_yield"] is None else round(e["fcf_yield"] * 100, 1), "시총(억)", None if not e["mcap"] else round(e["mcap"] / 1e8),
              "누적매출yoy", None if q.get("rev_yoy") is None else round(q["rev_yoy"] * 100), "누적영업이익yoy", None if q.get("op_yoy") is None else round(q["op_yoy"] * 100), "12m", None if e["ret_12m"] is None else round(e["ret_12m"] * 100),
              "|", "; ".join(v["why_not"] + v["notes"])[:200])
    return 0
