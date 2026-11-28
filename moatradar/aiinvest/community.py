"""커뮤니티 데이터: 6개 계좌(기존 base, timing, buffett와 gpt, claude, joint)의 거래와 종목에 대한 의견, 등급, 전략 대화.
모든 파일은 추가 위주이고 해시로 잠긴다. 검증을 통과한 것만 UI용 data/ai/community.json에 실린다(깨진 파일은 rejected_files에 이유와 함께 남는다).
등급은 투자 권유가 아니라 각 AI의 의견이다. 보유 등급(hold_grade)과 매수 등급(buy_grade)은 서로 다른 질문에 답한다."""
import hashlib
import json
import os
from datetime import datetime

from . import analysis as A
from . import joint as J
from . import learning as L
from . import review as RV
from . import journal as JR

ACCOUNTS = ("base", "timing", "buffett", "gpt", "claude", "joint")
LABELS = {"base": "기본 엔진", "timing": "타이밍 엔진", "buffett": "버핏 엔진", "gpt": "GPT 독립", "claude": "Claude 독립", "joint": "공동"}
AUTHORS = ("gpt", "claude")
KINDS = ("trade", "holding", "strategy", "reply", "free")      # free: 형식 없는 자유 댓글. 쓸지 말지, 언제 쓸지는 AI가 정한다(할당량 없음)
STANCES = ("agree", "disagree", "neutral")
GRADES = ("A+", "A0", "B+", "B0", "C+", "C0", "D", "F")        # 사용자 요구 등급. hold_grade와 buy_grade 모두 이 척도 또는 null
HOLD_ACTIONS = ("keep", "trim", "exit")
MARKETS = ("US", "KR")
FLOOD_PER_DAY = 40       # 댓글 부대 방지가 아니라 버그나 루프로 폭주할 때만 걸리는 기술적 천장. 작성자와 날짜당 이 개수 넘는 의견은 싣지 않는다. 하루 몇 개 써라는 뜻이 아니다.
DISSENT_STEPS = 3                                                 # 등급 차이가 이 칸 이상이면 이견


def body_hash(o):
    body = {k: v for k, v in o.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def validate_opinion(o, known=None):
    err = []
    if not isinstance(o, dict):
        return ["객체가 아님"]
    free = o.get("kind") == "free"
    for k in ("opinion_id", "author", "account_id", "kind", "text", "created_at", "hash") + (() if free else ("stance",)):
        if o.get(k) in (None, ""):
            err.append(f"필수 필드 없음: {k}")
    if err:
        return err
    if o["author"] not in AUTHORS:
        err.append("author 오류")
    if o["account_id"] not in ACCOUNTS:
        err.append("account_id 오류")
    if o["kind"] not in KINDS or (o.get("stance") is not None and o["stance"] not in STANCES) or (not free and o.get("stance") is None):
        err.append("kind나 stance 오류")
    if o["kind"] == "reply" and not o.get("parent_id"):
        err.append("reply에는 parent_id 필요")
    if not ((5 if free else 20) <= len(o["text"].strip()) <= 2000):
        err.append("본문은 " + ("5" if free else "20") + "~2000자")
    try:
        datetime.fromisoformat(o["created_at"])
    except ValueError:
        err.append("created_at 형식 오류")
    graded = any(o.get(k) is not None for k in ("hold_grade", "buy_grade", "hold_action"))
    for k in ("hold_grade", "buy_grade"):
        if o.get(k) is not None and o[k] not in GRADES:
            err.append(f"{k}는 {GRADES} 또는 null")
    if o.get("hold_action") is not None and o["hold_action"] not in HOLD_ACTIONS:
        err.append(f"hold_action은 {HOLD_ACTIONS}")
    if graded:
        if not o.get("ticker"):
            err.append("등급에는 ticker 필요")
        if o.get("market") not in MARKETS:
            err.append("등급에는 market(US, KR) 필요(같은 코드의 다른 시장 종목과 구분)")
        if not o.get("source_ids"):
            err.append("등급에는 근거 source_ids가 1개 이상 필요")
        if not (isinstance(o.get("disconfirming"), str) and len(o["disconfirming"].strip()) >= 10):
            err.append("등급에는 이 의견이 틀릴 조건(disconfirming)이 필요")
    if known is not None and o.get("source_ids"):
        miss = sorted(s for s in o["source_ids"] if s not in known)
        if miss:
            err.append(f"증거 팩에 없는 source_id: {miss[:3]}")
        elif graded and not any((known.get(x) or {}).get("kind") in ("market", "financial", "filing") for x in o["source_ids"]):
            err.append("뉴스 제목만으로는 등급 근거가 안 됨(시세, 재무, 공시 중 하나 이상 필요)")
    if o["hash"] != body_hash(o):
        err.append("해시 불일치(잠금 후 수정 의심)")
    return err


def ratings(opinions):
    """계좌별, 시장+종목별로 각 AI의 가장 최근 등급 의견: ratings[account_id]["US:NVDA"][author]. 같은 종목도 계좌마다 보유 판단이 다를 수 있다.
    dissent는 두 AI가 같은 계좌의 같은 종목에서 등급을 DISSENT_STEPS칸 이상 다르게 보거나 keep과 exit으로 갈린 경우."""
    latest = {}
    for o in sorted(opinions, key=lambda x: x["created_at"]):
        if o.get("ticker") and o.get("market") and any(o.get(k) for k in ("hold_grade", "buy_grade", "hold_action")):
            latest.setdefault(o["account_id"], {}).setdefault(f"{o['market']}:{o['ticker']}", {})[o["author"]] = {
                "hold_grade": o.get("hold_grade"), "buy_grade": o.get("buy_grade"), "hold_action": o.get("hold_action"), "at": o["created_at"], "opinion_id": o["opinion_id"]}
    for acc in latest.values():
        for r in acc.values():
            d = False
            if set(r) == set(AUTHORS):
                g, c = r["gpt"], r["claude"]
                for k in ("hold_grade", "buy_grade"):
                    if g[k] and c[k] and abs(GRADES.index(g[k]) - GRADES.index(c[k])) >= DISSENT_STEPS:
                        d = True
                if {g["hold_action"], c["hold_action"]} == {"keep", "exit"}:
                    d = True
            r["dissent"] = d
    return latest


def validate_chat(c):
    err = []
    if not isinstance(c, dict) or not c.get("thread_id") or not c.get("topic") or not isinstance(c.get("messages"), list):
        return ["대화 구조 오류"]
    prev = None
    for n, m in enumerate(c["messages"], 1):
        if m.get("n") != n or m.get("author") not in AUTHORS:
            err.append(f"메시지 {n}: 번호나 author 오류")
            continue
        if not (isinstance(m.get("text"), str) and 1 <= len(m["text"].strip()) <= 4000):
            err.append(f"메시지 {n}: 본문 길이 오류")
        try:
            at = datetime.fromisoformat(m["at"])
        except (KeyError, ValueError):
            err.append(f"메시지 {n}: 시각 오류")
            continue
        if at.tzinfo is None:
            err.append(f"메시지 {n}: 시간대 필요")
        elif prev and at < prev:
            err.append(f"메시지 {n}: 시각이 거꾸로")
        prev = at
    return err


def chat_append_errors(old, new):
    err = []
    if old.get("thread_id") != new.get("thread_id") or old.get("topic") != new.get("topic"):
        err.append("thread_id와 topic은 변경 불가")
    if old["messages"] != new["messages"][:len(old["messages"])]:
        err.append("기존 메시지 변경 불가(추가만 허용)")
    return err


def _load(dirpath):
    out = []
    if os.path.isdir(dirpath):
        for fn in sorted(os.listdir(dirpath)):
            if fn.endswith(".json"):
                try:
                    out.append((fn, json.load(open(os.path.join(dirpath, fn), encoding="utf-8"))))
                except ValueError:
                    out.append((fn, None))
    return out


def _load_scores(authored, known):
    """ai/scores/<gpt|claude>/*.json: 각 AI가 증거만 보고 매긴 독립 숫자 점수(0~100). 근거 source_ids가 증거 팩에 있고 반증이 있어야 인정한다. 종목별 최신 1개."""
    import math
    best, rejected = {}, []
    for au in ("gpt", "claude"):
        for fn, o in _load(os.path.join(authored, "scores", au)):
            e = []
            if not isinstance(o, dict):
                rejected.append({"file": f"scores/{au}/{fn}", "errors": ["JSON 오류"]})
                continue
            sc = o.get("score")
            if o.get("author") != au:
                e.append("author가 폴더와 다름")
            if not isinstance(o.get("ticker"), str) or not o["ticker"]:
                e.append("ticker 없음")
            if isinstance(sc, bool) or not isinstance(sc, (int, float)) or not math.isfinite(sc) or not 0 <= sc <= 100:
                e.append("score는 0~100 숫자")
            sids = o.get("source_ids")
            if not isinstance(sids, list) or not sids or (known is not None and any(x not in known for x in sids)):
                e.append("source_ids가 비었거나 증거 팩에 없음")
            if not isinstance(o.get("disconfirming"), list) or not o["disconfirming"]:
                e.append("disconfirming 없음")
            if not isinstance(o.get("rationale"), str) or len(o["rationale"]) < 40:
                e.append("rationale 40자 이상")
            if not isinstance(o.get("created_at"), str):
                e.append("created_at 없음")
            if e:
                rejected.append({"file": f"scores/{au}/{fn}", "errors": e[:3]})
                continue
            k = (au, o["ticker"])
            if k not in best or o["created_at"] > best[k]["created_at"]:
                best[k] = o
    return best, rejected


class _Capacity:
    """종목별 가용 비중을 필요할 때 공동 장부에서 계산한다(고정 상수 대신)."""
    def __init__(self, ledger, today):
        self._led, self._today = ledger, today

    def get(self, ticker, default=None):
        from . import capacity as CP
        v = CP.available_weight(self._led, ticker, self._today)
        return default if v is None else v


def _joint_capacity(ledgers, now):
    led = (ledgers or {}).get("joint")
    return _Capacity(led, now.strftime("%Y-%m-%d")) if led else None


def _hard_risk(scores, t):
    """양측 독립 점수 기록의 hard_risk.cleared가 모두 true일 때만 False(중대 위험 없음 확인). 한쪽이라도 false면 True, 그 외는 None(미확인, 통과 아님).
    cleared=true에는 무엇을 확인했는지 notes 20자 이상이 있어야 한다."""
    vals = []
    for au in ("gpt", "claude"):
        h = ((scores or {}).get((au, t)) or {}).get("hard_risk")
        if not isinstance(h, dict) or not isinstance(h.get("cleared"), bool):
            return None
        if h["cleared"] and not (isinstance(h.get("notes"), str) and len(h["notes"].strip()) >= 20):
            return None
        vals.append(h["cleared"])
    return False if all(vals) else True


def joint_screen(root, analyses, scores=None, capacity=None):
    """공동 분석 후보별 정량 심사 shadow(UI joint_screen.items). 실제 증거와 독립 점수 및 판단력 기록만 사용한다. 결측 점수를 만들지 않는다."""
    from . import screen as SC
    dates = sorted((d for d in (os.listdir(os.path.join(root, "evidence")) if os.path.isdir(os.path.join(root, "evidence")) else []) if os.path.isdir(os.path.join(root, "evidence", d))), reverse=True)
    seen, items = set(), []
    for a in analyses:
        if a.get("account_id") != "joint":
            continue
        for p in a.get("satellite") or []:
            t = p.get("ticker")
            if not isinstance(t, str) or not t or t in seen:
                continue
            seen.add(t)
            pack, used = None, None
            for d in dates:
                fp = os.path.join(root, "evidence", d, t + ".json")
                if os.path.isfile(fp):
                    try:
                        with open(fp, encoding="utf-8") as f:
                            pack, used = json.load(f), d
                    except (OSError, ValueError):
                        pack = None
                    break
            item = {"ticker": t, "market": "KR" if t.endswith((".KS", ".KQ")) else "US", "mode": "shadow", "authorizes_order": False,
                    "gpt_score": None, "claude_score": None, "combined_score": None, "decision_quality": None}
            if pack is None:
                item.update(quant=None, evidence_date=None, reason="증거 팩 없음")
            else:
                item.update(quant=SC.evaluate(pack), evidence_date=used)
            from . import screen_v2, quant_v2_collect, screen_v2_core
            core = screen_v2_core.evaluate(pack)
            item["quant_v2_sector"] = screen_v2.evaluate(quant_v2_collect.derive(pack))
            item["quant_v2"] = core if core["profile"] else item["quant_v2_sector"]
            for au in ("gpt", "claude"):
                o = (scores or {}).get((au, t))
                if o:
                    item[au + "_score"] = float(o["score"])
                    item[au + "_score_id"] = o.get("score_id")
            # Independent rubric records are optional; only actual time-valid evidence earns credit.
            from . import decision_quality as DQ
            evidence = {x["source_id"]: x.get("fetched_at") for x in (pack or {}).get("items", [])
                        if isinstance(x, dict) and isinstance(x.get("source_id"), str)}
            evaluations = {}
            for au in ("gpt", "claude"):
                o = (scores or {}).get((au, t)) or {}
                record = o.get("decision_quality")
                if isinstance(record, dict) and record.get("author") == au:
                    observed = DQ._time(record.get("observed_at"))
                    created = DQ._time(o.get("created_at"))
                    if observed is not None and created is not None and observed <= created:
                        evaluations[au] = DQ.evaluate(record, evidence)
            values = [evaluations.get(au, {}).get("score") for au in ("gpt", "claude")]
            item["decision_quality"] = {"mode": "shadow", "authorizes_order": False,
                "by_author": evaluations,
                "score": sum(values) / 2 if all(v is not None for v in values) else None}
            q = (item["quant"] or {}).get("score")
            if q is not None and item["gpt_score"] is not None and item["claude_score"] is not None:
                sz = SC.recommend_size(q, item["gpt_score"], item["claude_score"], hard_risk=_hard_risk(scores, t), available_weight=(capacity or {}).get(t, SC.DAILY_BUY_CAP))
                item["combined_score"] = sz["score"]
                item["sizing"] = sz
            else:
                missing = [n for n, v in (("정량", q), ("GPT 점수", item["gpt_score"]), ("Claude 점수", item["claude_score"])) if v is None]
                item["reason"] = item.get("reason") or ("종합 점수 대기: " + ", ".join(missing) + " 없음")
            # A deterministic work queue derived from actual records on every export.
            # No model call, trade authorization or fabricated completion.
            missing = []
            if pack is None:
                missing.append("evidence")
            if q is None:
                missing.append("quant")
            for au in ("gpt", "claude"):
                if item[au + "_score"] is None:
                    missing.append(au + "_score")
                if evaluations.get(au, {}).get("score") is None:
                    missing.append(au + "_decision_quality")
            item["screening"] = {"status": "complete" if not missing else "pending",
                                 "missing": missing,
                                 "authorizes_order": False,
                                 "evidence_date": used,
                                 "score_ids": {au: item.get(au + "_score_id") for au in ("gpt", "claude")},
                                 "requires_ai": any(x.startswith(("gpt_", "claude_")) for x in missing)}
            if pack is not None and q is not None and all(item[au + '_score'] is not None for au in ('gpt', 'claude')):
                # Price approval belongs to the screening record, not a later valuation round.
                from .joint_queue import observed_prices
                px = observed_prices([item], root).get(t)
                ceilings = {}
                sources = {}
                problems = {}
                missing_price = []
                for au in ("gpt", "claude"):
                    from .joint_queue import price_cap
                    cap, src, problem = price_cap((scores or {}).get((au, t)), used)
                    if cap is not None:
                        ceilings[au] = cap
                        sources[au] = src
                    else:
                        missing_price.append(au)
                        problems[au] = problem
                price_status = "pending"
                if px is not None and len(ceilings) == 2:
                    price_status = "eligible" if px <= min(ceilings.values()) else "watch"
                item["price_screen"] = {"status": price_status, "reference_close": px,
                                        "ceilings": ceilings, "ceiling_sources": sources, "price_problems": problems, "missing": missing_price,
                                        "authorizes_order": False}
                if price_status != "eligible":
                    item["screening"]["status"] = "pending" if price_status == "pending" or missing else "watch"
                    item["screening"]["missing"].extend(au + "_price_approval" for au in missing_price)
                    if px is None:
                        item["screening"]["missing"].append("reference_price")
                    item["screening"]["requires_ai"] = bool(missing_price) or item["screening"]["requires_ai"]
                    if (item.get("sizing") or {}).get("status") == "proposal_ready":
                        item["sizing"]["status"] = "price_pending" if price_status == "pending" else "price_watch"
                        item["sizing"]["reason"] = "price_approval_missing" if price_status == "pending" else "reference_above_approved_ceiling"
            items.append(item)
    return {"version": SC.VERSION, "mode": "shadow", "items": sorted(items, key=lambda x: x["ticker"])}


def build_community(root, now, known=None, ledgers=None, authored=None):
    """UI에 줄 전체 묶음. 검증 실패 파일은 싣지 않고 rejected_files에 사유를 남긴다.
    root는 봇이 쓰는 데이터 폴더(data/ai), authored는 사람과 AI가 쓰는 판단 파일 폴더(ai/: analysis, reviews, lessons, community, chat, joint). 기본은 같은 폴더."""
    authored = authored or root
    rejected = []
    ops = []
    for fn, o in _load(os.path.join(authored, "community", "opinions")):
        e = ["JSON 오류"] if o is None else validate_opinion(o, known)
        (rejected.append({"file": "opinions/" + fn, "errors": e[:3]}) if e else ops.append(o))
    per, kept = {}, []
    for o in sorted(ops, key=lambda x: x["created_at"]):                # 기술적 폭주 천장(FLOOD_PER_DAY)
        k = (o["author"], o["created_at"][:10])
        per[k] = per.get(k, 0) + 1
        if per[k] > FLOOD_PER_DAY:
            rejected.append({"file": "opinions/" + o["opinion_id"], "errors": [f"하루 {FLOOD_PER_DAY}개 초과(폭주 방지 천장)"]})
        else:
            kept.append(o)
    ops = kept
    chats = []
    for fn, c in _load(os.path.join(authored, "chat")):
        e = ["JSON 오류"] if c is None else validate_chat(c)
        (rejected.append({"file": "chat/" + fn, "errors": e[:3]}) if e else chats.append(c))
    threads = []
    for fn, t in _load(os.path.join(authored, "joint")):
        if fn in ("AUTH.json", "KEYS.json", "ACTORS.json"):                                   # 키 등록부는 제안 스레드가 아니다
            continue
        e = ["JSON 오류"] if t is None else J.validate_thread(t, now, authored)
        if not e and J.auth_status(authored)["verified"]:
            e = J.vote_signature_errors(t, J.load_keys(authored))               # 인증이 켜진 뒤에는 서명 없는 투표가 있는 스레드는 싣지 않는다
        if e:
            rejected.append({"file": "joint/" + fn, "errors": e[:3]})
        else:
            threads.append({"proposal_id": t["proposal_id"], "status": t["status"], "order": t["order"], "analyses": t["analyses"],
                            "message_count": len(t["messages"]), "messages": t["messages"], "votes": [{k: v for k, v in x.items() if k != "signature"} | {"signed": bool(x.get("signature"))} for x in t["votes"]], "dissent": J.dissent_summary(t),
                            "view": J.view(t, now)})
    analyses = []
    for fn, a in _load(os.path.join(authored, "analysis", "claude")) + _load(os.path.join(authored, "analysis", "gpt")):
        e = ["JSON 오류"] if a is None else A.validate_analysis(a)
        if e:
            rejected.append({"file": "analysis/" + fn, "errors": e[:3]})
        else:
            analyses.append({"analysis_id": a["analysis_id"], "author": a["author"], "account_id": a["account_id"], "status": a["status"], "created_at": a["created_at"],
                             "hash": a.get("hash"), "core": a["core"], "satellite": [{"ticker": s["ticker"], "weight": s["weight"], "thesis": s["thesis"],
                             "horizon_days": s["horizon_days"], "verified_evidence": sum(1 for x in s["evidence"] if x.get("verified"))} for s in a["satellite"]],
                             "limits": a["limits"], "sleeves": a.get("sleeves"),
                             "cross_checks": [{"author": c.get("author"), "verdict": c.get("verdict"), "signed": bool(c.get("signature"))} for c in a.get("cross_checks") or [] if isinstance(c, dict)]})
    lessons = []
    for fn, l in _load(os.path.join(authored, "lessons", "claude")) + _load(os.path.join(authored, "lessons", "gpt")):
        if l is None:
            rejected.append({"file": "lessons/" + fn, "errors": ["JSON 오류"]})
            continue
        e = L.validate_lesson(l, (ledgers or {}).get(l.get("account_id"), {"fills": []}))
        (rejected.append({"file": "lessons/" + fn, "errors": e[:3]}) if e else lessons.append(l))
    reviews = []
    for acc in ("claude", "gpt"):
        for fn, r in _load(os.path.join(authored, "reviews", acc)):
            e = ["JSON 오류"] if r is None else RV.validate_review(r, known) + (RV.coverage_errors(r, ledgers[acc], lessons) if ledgers and acc in ledgers else [])
            (rejected.append({"file": f"reviews/{acc}/{fn}", "errors": e[:3]}) if e else reviews.append(r))
    journal = JR.build_report(authored, root, now.date(), known)
    rejected.extend(journal["rejected_files"])
    _scores, _srej = _load_scores(authored, known)
    rejected.extend(_srej)
    reviews.sort(key=lambda x: (x["as_of"], x["created_at"]), reverse=True)
    ops.sort(key=lambda x: x["created_at"], reverse=True)
    return {"generated_at": now.isoformat(), "accounts": [{"id": a, "label": LABELS[a], "kind": "existing" if a in ("base", "timing", "buffett") else ("joint" if a == "joint" else "ai")} for a in ACCOUNTS],
            "opinions": ops[:200], "ratings": ratings(ops), "chats": [dict(c, messages=c["messages"][-50:]) for c in chats][-20:],
            "joint": {"auth": J.auth_status(authored), "threads": threads}, "joint_screen": joint_screen(root, analyses, _scores, _joint_capacity(ledgers, now)), "analyses": analyses, "reviews": reviews[:30],
            "lessons": {"digest": L.lessons_digest(lessons), "recent": lessons[-30:]}, "journal": journal, "rejected_files": rejected}


def write_community(root, now, known=None, ledgers=None, authored=None):
    out = build_community(root, now, known, ledgers, authored)
    p = os.path.join(root, "community.json")
    os.makedirs(root, exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, p)
    return out
