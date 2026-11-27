"""장기 학습: 청산된 거래를 장부에서 코드가 계산하고, 작성자가 원인과 교훈을 적는다.
- 손익, 보유일, VOO 대비는 장부에서 다시 계산해서 교훈 파일의 값과 대조한다. 결과를 바꿔 적을 수 없다.
- 이겼어도 운이었는지, 졌어도 판단은 맞았는지를 cause로 구분한다(결과와 판단을 분리).
- 교훈에서 나온 규칙은 작성자 본인만으로는 채택되지 않는다. 다른 AI가 같은 규칙 문구에 동의해야 adopted가 된다.
- 채택된 규칙은 다음 분석이 lessons_consulted로 명시해야 한다(rules.entry_decisions가 검사)."""
import hashlib
import json
import os

CAUSES = ("thesis_wrong", "thesis_right_timing_wrong", "thesis_right_luck_helped", "thesis_wrong_luck_saved", "execution_cost",
          "macro_shock", "rule_violation", "data_error", "unknown")
RULE_STATES = ("proposed", "adopted", "rejected")
AUTHORS = ("gpt", "claude")


def closed_trades(ledger, voo_return=None):
    """장부 체결에서 청산된 거래를 묶는다. 엔진은 매도 때 전량 청산하므로 첫 매수부터 매도까지가 한 거래.
    voo_return(from_date, to_date) -> 퍼센트 또는 None. 없으면 vs_voo_pp는 None(계산하지 않고 비워둔다)."""
    open_lots, out = {}, []
    for f in ledger["fills"]:
        t = f["ticker"]
        if f["side"] == "buy":
            o = open_lots.setdefault(t, {"ticker": t, "opened": f["date"], "buy_fill_ids": [], "cost_krw": 0.0, "shares": 0.0})
            o["buy_fill_ids"].append(f["fill_id"])
            o["shares"] += f.get("shares", 0.0)
            o["cost_krw"] += f["amount_krw"] + f.get("fee_krw", 0.0)
        elif t in open_lots:
            o = open_lots[t]
            sh = f.get("shares") or o["shares"]
            frac = min(1.0, sh / o["shares"]) if o["shares"] else 1.0       # 부분 매도면 판 수량만큼의 원가만 이 거래로 묶는다
            cost = o["cost_krw"] * frac
            if frac >= 1.0 - 1e-9:
                open_lots.pop(t)
            else:
                o["cost_krw"] -= cost
                o["shares"] -= sh
            o = {**o, "cost_krw": cost}
            proceeds = f["amount_krw"] - f.get("fee_krw", 0.0)
            pnl = proceeds - o["cost_krw"]
            pct = pnl / o["cost_krw"] * 100 if o["cost_krw"] else None
            from datetime import date
            days = (date.fromisoformat(f["date"]) - date.fromisoformat(o["opened"])).days
            v = voo_return(o["opened"], f["date"]) if voo_return else None
            out.append({"ticker": t, "opened": o["opened"], "closed": f["date"], "hold_days": days, "buy_fill_ids": o["buy_fill_ids"], "sell_fill_id": f["fill_id"],
                        "cost_krw": round(o["cost_krw"], 2), "proceeds_krw": round(proceeds, 2), "pnl_krw": round(pnl, 2),
                        "pnl_pct": round(pct, 4) if pct is not None else None, "vs_voo_pp": round(pct - v, 4) if (pct is not None and v is not None) else None,
                        "outcome": "win" if pnl > 0 else ("loss" if pnl < 0 else "flat")})
    return out


def lesson_id(account, trade):
    return "lesson-" + hashlib.sha256(f"{account}|{trade['ticker']}|{trade['sell_fill_id']}".encode("utf-8")).hexdigest()[:12]


def validate_lesson(l, ledger, voo_return=None):
    err = []
    if not isinstance(l, dict):
        return ["객체가 아님"]
    for k in ("lesson_id", "account_id", "author", "trade", "cause", "explanation", "what_would_change", "created_at"):
        if l.get(k) in (None, ""):
            err.append(f"필수 필드 없음: {k}")
    if err:
        return err
    if l["author"] not in AUTHORS:
        err.append("author 오류")
    if l["cause"] not in CAUSES:
        err.append(f"cause는 {CAUSES} 중 하나")
    if len(l["explanation"].strip()) < 20 or len(l["what_would_change"].strip()) < 10:
        err.append("explanation과 what_would_change를 구체적으로 적어야 함")
    real = [t for t in closed_trades(ledger, voo_return) if t["sell_fill_id"] == (l["trade"] or {}).get("sell_fill_id")]
    if not real:
        err.append("장부에 없는 거래(청산 기록 없음)")
    else:
        for k in ("ticker", "opened", "closed", "pnl_krw", "pnl_pct", "outcome", "buy_fill_ids"):
            if real[0].get(k) != l["trade"].get(k):
                err.append(f"거래 {k}가 장부 계산과 다름(결과 변조 불가)")
        if l["lesson_id"] != lesson_id(l["account_id"], real[0]):
            err.append("lesson_id가 거래와 안 맞음")
        out = real[0]["outcome"]
        if out == "loss" and l["cause"] in ("thesis_right_luck_helped", "thesis_wrong_luck_saved"):
            err.append("손실 거래에 운이 도왔다는 원인은 쓸 수 없음")
        if out == "win" and l["cause"] in ("thesis_wrong", "thesis_right_timing_wrong"):
            err.append("이익 거래에 판단 오류 원인을 쓰려면 thesis_wrong_luck_saved를 쓸 것(결과와 판단 분리)")
    if l["cause"] == "unknown":
        l.setdefault("needs_followup", True)
    r = l.get("proposed_rule")
    if r is not None:
        if not (isinstance(r, dict) and isinstance(r.get("text"), str) and len(r["text"].strip()) >= 10 and r.get("state") in RULE_STATES):
            err.append("proposed_rule은 text(10자 이상)와 state가 필요")
        elif r["state"] == "adopted":
            by = set(r.get("adopted_by", []))
            if not (by >= set(AUTHORS) and l["author"] in by and (by - {l["author"]})):
                err.append("채택은 작성자와 다른 AI가 모두 adopted_by에 있어야 함(자기 합리화 방지)")
            if not (isinstance(r.get("rule_id"), str) and r["rule_id"]):
                err.append("채택 규칙에는 rule_id 필요")
    return err


def lessons_digest(lessons):
    by = {}
    for l in lessons:
        c = by.setdefault(l["cause"], {"n": 0, "win": 0, "loss": 0})
        c["n"] += 1
        c[l["trade"]["outcome"] if l["trade"]["outcome"] in ("win", "loss") else "n"] += 0 if l["trade"]["outcome"] == "flat" else 1
    adopted = [{"rule_id": l["proposed_rule"]["rule_id"], "text": l["proposed_rule"]["text"], "from": l["lesson_id"]}
               for l in lessons if (l.get("proposed_rule") or {}).get("state") == "adopted"]
    return {"count": len(lessons), "by_cause": by, "adopted_rules": adopted, "open_followups": sum(1 for l in lessons if l.get("needs_followup"))}


def consult_errors(analysis, lessons):
    """채택된 규칙이 있는데 분석이 확인하지 않았으면 오류. 분석의 lessons_consulted에 rule_id를 모두 적어야 한다."""
    need = {r["rule_id"] for r in lessons_digest(lessons)["adopted_rules"]}
    got = set(analysis.get("lessons_consulted") or [])
    miss = sorted(need - got)
    return [f"채택된 규칙을 확인하지 않음: {miss}"] if miss else []


def load_lessons(root, account=None):
    base = os.path.join(root, "lessons")
    out = []
    if not os.path.isdir(base):
        return out
    for acc in sorted(os.listdir(base)):
        if account and acc != account:
            continue
        d = os.path.join(base, acc)
        for fn in sorted(os.listdir(d)):
            if fn.endswith(".json"):
                out.append(json.load(open(os.path.join(d, fn), encoding="utf-8")))
    return out


def pending_reviews(ledger, lessons, voo_return=None):
    """청산됐는데 아직 교훈이 안 쓰인 거래 목록. 학습 누락을 눈에 보이게 한다."""
    done = {l["trade"]["sell_fill_id"] for l in lessons}
    return [t for t in closed_trades(ledger, voo_return) if t["sell_fill_id"] not in done]
