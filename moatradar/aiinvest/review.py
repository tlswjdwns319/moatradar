"""일일 판단 기록: 매수하지 않는 것도 투자 판단이다. 억지로 종목을 찾지 않되, 안 하는 이유를 검증 가능한 형태로 남긴다.
review 파일 ai/reviews/<account>/<날짜>.json 하나가 하루 판단 전체다: 보유 종목 재평가, 신규 증거 확인, 후보 검토, 최종 결정(현금 보유 포함), 복기 연결.
이 파일은 주문이 아니다. 주문은 승인된 분석과 rules가 만든다."""
import hashlib
import json
from datetime import date

from . import evidence as E
from . import learning as LN

DECISIONS = ("no_action_cash", "hold_all", "propose_entry", "propose_trim", "propose_exit")
VERDICTS = ("keep", "trim", "exit")
CAND = ("pass", "watch", "buy")
RELEVANCE = ("none", "low", "material")
REQUIRED = ("review_id", "account_id", "author", "created_at", "as_of", "decision", "holdings", "new_items_checked", "candidates_considered", "vs_voo_note")


def lock_hash(r):
    return hashlib.sha256(json.dumps({k: v for k, v in r.items() if k != "hash"}, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _long(x, n):
    return isinstance(x, str) and len(x.strip()) >= n


def validate_review(r, known=None):
    err = []
    if not isinstance(r, dict):
        return ["객체가 아님"]
    for k in REQUIRED:
        if r.get(k) is None or r.get(k) == "":
            err.append(f"필수 필드 없음: {k}")
    if err:
        return err
    if r["author"] not in ("gpt", "claude") or r["account_id"] not in ("gpt", "claude"):
        err.append("author와 account_id는 gpt 또는 claude(공동 계좌 판단은 joint 스레드로 한다)")
    elif r["author"] != r["account_id"]:
        err.append("독립 계좌 판단은 계좌 주인만 쓴다")
    try:
        date.fromisoformat(r["as_of"])
    except ValueError:
        err.append("as_of는 YYYY-MM-DD")
    if r["decision"] not in DECISIONS:
        err.append(f"decision은 {DECISIONS}")
    if not _long(r["vs_voo_note"], 20):
        err.append("vs_voo_note: 왜 그냥 VOO가 아닌지(또는 VOO가 맞는지) 구체적으로")
    ids = []
    for n, h in enumerate(r["holdings"]):
        if h.get("verdict") not in VERDICTS or not h.get("ticker") or h.get("market") not in ("US", "KR"):
            err.append(f"보유 {n}: ticker, market, verdict({VERDICTS}) 필요")
        if not _long(h.get("reason"), 20) or not h.get("source_ids"):
            err.append(f"보유 {n}: 이유(20자 이상)와 근거 source_ids 필요")
        if not isinstance(h.get("thesis_intact"), bool) or h.get("rule_status") not in ("none_triggered", "triggered"):
            err.append(f"보유 {n}: thesis_intact(bool)와 rule_status(none_triggered, triggered) 필요")
        elif h["rule_status"] == "triggered" and h.get("verdict") == "keep":
            err.append(f"보유 {n}: 청산 규칙이 걸렸는데 keep(규칙을 무시하려면 사용자 승인이 필요)")
        elif h["thesis_intact"] is False and h.get("verdict") == "keep":
            err.append(f"보유 {n}: 근거가 깨졌다고 적고 keep은 모순")
        ids += h.get("source_ids") or []
    for n, i in enumerate(r["new_items_checked"]):
        if not i.get("source_id") or i.get("relevance") not in RELEVANCE or not _long(i.get("note"), 5):
            err.append(f"신규 증거 {n}: source_id, relevance({RELEVANCE}), note 필요")
        ids.append(i.get("source_id"))
    if not r["new_items_checked"] and not _long(r.get("no_new_items_reason"), 10):
        err.append("확인한 신규 증거가 없으면 no_new_items_reason(왜 없는지)이 필요")
    buys = []
    for n, c in enumerate(r["candidates_considered"]):
        if c.get("verdict") not in CAND or not c.get("ticker") or not _long(c.get("reason"), 20):
            err.append(f"후보 {n}: ticker, verdict({CAND}), 이유(20자 이상) 필요")
        if c.get("verdict") == "buy":
            buys.append(c)
            if not c.get("source_ids"):
                err.append(f"후보 {n}: buy에는 근거 source_ids 필요")
        ids += c.get("source_ids") or []
    d = r["decision"]
    if d == "no_action_cash":
        if not _long(r.get("cash_rationale"), 30):
            err.append("현금 보유 판단에는 cash_rationale(30자 이상: 왜 지금 살 만한 게 없는지)이 필요")
        if not r["candidates_considered"] and not _long(r.get("no_candidates_reason"), 20):
            err.append("검토한 후보가 없으면 no_candidates_reason(어떻게 찾았고 왜 없는지)이 필요")
        if buys:
            err.append("buy 후보가 있는데 현금 보유는 모순")
    if d == "propose_entry" and not buys:
        err.append("propose_entry에는 buy 후보가 1개 이상 필요")
    if d in ("hold_all", "no_action_cash") and any(h.get("verdict") in ("trim", "exit") for h in r["holdings"] if isinstance(h, dict)):
        err.append("보유 종목에 trim이나 exit 판단이 있는데 결정이 매매 없음으로 되어 있음")
    if d == "propose_exit" and not any(h.get("verdict") == "exit" for h in r["holdings"]):
        err.append("propose_exit에는 exit 판단 보유가 필요")
    if d == "propose_trim" and not any(h.get("verdict") == "trim" for h in r["holdings"]):
        err.append("propose_trim에는 trim 판단 보유가 필요")
    if known is not None:
        miss = E.missing_sources([i for i in ids if i], known)
        if miss:
            err.append(f"증거 팩에 없는 source_id: {miss[:3]}")
        for n, h in enumerate(r["holdings"]):
            if h.get("source_ids") and not E.has_primary_evidence(h["source_ids"], known):
                err.append(f"보유 {n}: 뉴스 제목만으로는 근거가 안 됨")
    if r.get("hash") and r["hash"] != lock_hash(r):
        err.append("해시 불일치(잠금 후 수정 의심)")
    return err


def coverage_errors(r, ledger, lessons=None, voo_return=None):
    """장부와 대조: 실제 보유 종목을 전부 재평가했는지, 청산된 거래의 복기가 밀리지 않았는지."""
    err = []
    judged = {(h.get("ticker"), h.get("market")) for h in r["holdings"]}
    for t, p in ledger["positions"].items():
        if p["shares"] > 0 and (t, p["market"]) not in judged:
            err.append(f"보유 종목 {t} 재평가가 없음")
    stale = [t["ticker"] for t in LN.pending_reviews(ledger, lessons or [], voo_return)]
    if stale and not _long(r.get("postmortem_deferred_reason"), 15):
        err.append(f"청산된 거래 복기 미작성: {stale} (미루려면 postmortem_deferred_reason)")
    return err
