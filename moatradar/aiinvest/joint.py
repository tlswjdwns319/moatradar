"""공동투자 토론과 합의. 제안 하나가 파일 하나(ai/joint/<proposal_id>.json)다.
절차: 각자 독립 분석을 해시로 잠금 -> 둘 다 잠긴 뒤에만 토론 시작 -> 각 AI가 상대 분석이나 주문에 반박 1회 이상 -> 투표.
합의는 두 AI가 같은 주문 해시에 support를 던졌을 때만 성립한다. 한쪽이라도 oppose면 기각이고 이견이 기록으로 남는다.
인증 게이트: 이 파일의 해시와 작성자 필드는 내용 동일성만 증명한다(같은 계정으로 둘 다 쓸 수 있다).
그래서 독립 인증이 코드로 구현되기 전(INDEPENDENT_AUTH_IMPLEMENTED)에는 결정을 만들지 않는다. 파일 플래그만으로는 열리지 않는다."""
import json
import os
from datetime import timedelta

from . import decision as D
from . import sign as S
from .screen import JOINT_COMPONENT_MIN, _ok as valid_score_number

AUTHORS = ("gpt", "claude")
MSG_KINDS = ("rebuttal", "reply", "concession")
STANCES = ("support", "oppose", "conditional")
STATUSES = ("open", "consensus", "rejected", "withdrawn")
ORDER_KEYS = ("ticker", "market", "currency", "action", "order_type", "expires_at", "strategy_version")
MAX_TEXT = 4000
DEFAULT_DEADLINE_HOURS = 24     # 양쪽 정기 회차(GPT 하루 5번, Claude 하루 4번)를 고려한 기본 토론 마감. 스레드가 deadline_at을 따로 정하면 그것을 쓴다.


# 독립 인증: 각 AI가 자기 Ed25519 비밀키로 투표에 서명한다. 비밀키는 저장소 밖에 있고, 공개키 등록(ai/joint/KEYS.json)과
# 비밀키 보관 분리 확인은 사용자의 병합으로만 들어간다. 파일 플래그나 author 필드는 인증이 아니다.
# 남는 신뢰: 두 비밀키를 서로 다른 주체가 따로 보관한다는 사용자의 확인(custody_note). 코드가 증명할 수 있는 건 서명의 유효성까지다.
INDEPENDENT_AUTH_IMPLEMENTED = True


def load_keys(authored_root):
    try:
        return json.load(open(os.path.join(authored_root, "joint", "KEYS.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return None


def auth_status(authored_root):
    if not INDEPENDENT_AUTH_IMPLEMENTED:
        return {"verified": False, "reason": "독립 인증 방식이 구현되지 않음"}
    keys = load_keys(authored_root)
    if keys is None:
        return {"verified": False, "reason": "ai/joint/KEYS.json 없음(공개키 등록과 보관 분리 확인 필요)"}
    e = S.validate_keys(keys)
    if e:
        return {"verified": False, "reason": "KEYS.json 검증 실패: " + e[0]}
    return {"verified": True, "method": "ed25519", "fingerprints": {w: k["fingerprint"] for w, k in keys["keys"].items()}, "attested_at": keys["custody_attested_at"]}


def vote_signature_errors(t, keys):
    """모든 투표 서명 검증(키가 있을 때). 서명이 없거나 다른 키로 만든 투표는 오류."""
    err = []
    h = D.decision_hash(order_decision(t, None))
    for n, v in enumerate(t.get("votes", []), 1):
        pub = ((keys or {}).get("keys") or {}).get(v.get("author"), {}).get("public")
        if not pub or not isinstance(v.get("signature"), str):
            err.append(f"투표 {n}: 서명 없음")
        elif v.get("decision_hash") != h or not S.verify(pub, S.message(t["proposal_id"], h, v["author"], v["stance"], v["at"]), v["signature"]):
            err.append(f"투표 {n}: 서명 검증 실패")
    return err


def sign_vote(t, author, stance, reason, at, private_b64):
    """투표 하나를 서명해서 만든다(추가는 호출자가 한다)."""
    h = D.decision_hash(order_decision(t, None))
    return {"author": author, "stance": stance, "at": at, "decision_hash": h, "reason": reason,
            "signature": S.sign(private_b64, S.message(t["proposal_id"], h, author, stance, at))}


def order_decision(t, now):
    """스레드의 주문 조건으로 공동 계좌 결정 본문을 만든다(승인 전 상태)."""
    o = t["order"]
    d = {"decision_id": ("joint-" + t["proposal_id"])[:64], "account_id": "joint", "author": t["proposer"], "model_id": "joint-protocol",
         "strategy_version": o["strategy_version"], "ticker": o["ticker"], "market": o["market"], "currency": o["currency"], "action": o["action"],
         "order_type": o["order_type"], "observed_at": t["created_at"], "expires_at": o["expires_at"], "rationale": f"공동 합의 {t['proposal_id']}",
         "source_ids": [], "state": "proposed", "thesis_id": t["proposal_id"]}
    for k in ("target_weight", "target_amount", "limit_price"):
        if o.get(k) is not None:
            d[k] = o[k]
    return d


def deadline_at(t):
    """토론 마감 시각. 마감 뒤에는 새 메시지와 투표가 안 올라가고(검증 오류) 합의가 안 난 제안은 만료다. 무응답은 찬성이 아니다."""
    if t.get("deadline_at"):
        return D.parse_time(t["deadline_at"])
    return D.parse_time(t["created_at"]) + timedelta(hours=DEFAULT_DEADLINE_HOURS)


def view(t, now):
    """제안의 현재 상태와 누가 무엇을 해야 하는지(파일에서 계산, 따로 저장하는 상태 없음).
    state: open, consensus, rejected, withdrawn, expired(마감 지났는데 합의 없음). awaiting: [{who, needs}], needs는 rebuttal(반박 1회 필요), vote(현재 주문 해시에 투표). unanswered: 상대의 마지막 메시지 뒤에 아직 아무것도 안 올린 AI(알림용).
    expired는 기각이 아니라 보류다. 그 제안은 다시 열지 않고, 필요하면 새 제안으로 낸다."""
    try:
        dl = deadline_at(t)
    except (KeyError, ValueError):
        return {"state": t.get("status"), "deadline": None, "awaiting": []}
    st = t.get("status")
    expired = st == "open" and now > dl
    out = {"state": "expired" if expired else st, "deadline": dl.isoformat(), "awaiting": [], "unanswered": []}
    if st != "open" or expired:
        return out
    msgs, votes = t.get("messages", []), t.get("votes", [])
    rebutted = {m.get("author") for m in msgs if m.get("kind") == "rebuttal"}
    h = D.decision_hash(order_decision(t, now))
    latest = {}
    for v in votes:
        latest[v.get("author")] = v
    last_msg = msgs[-1] if msgs else None
    for w in AUTHORS:
        if w not in rebutted:
            out["awaiting"].append({"who": w, "needs": "rebuttal"})
        elif (latest.get(w) or {}).get("decision_hash") != h:
            out["awaiting"].append({"who": w, "needs": "vote"})
    # 상대의 마지막 메시지 뒤에 내가 아무것도(메시지, 투표) 안 올렸으면 미응답. 필수는 아니고 알림용이다(투표 자격은 반박 1회와 현재 주문 해시 투표).
    out["unanswered"] = [w for w in AUTHORS if last_msg and last_msg.get("author") != w and not any(x.get("author") == w and x.get("at", "") > last_msg.get("at", "") for x in msgs + votes)]
    return out


def score_hash(rec):
    """점수 기록 전체의 해시. 스레드가 이 해시를 고정하므로 점수 파일이 나중에 바뀌면 스레드가 무효가 된다(재채점은 새 제안)."""
    import hashlib
    return hashlib.sha256(json.dumps(rec, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def score_reference_price(basis):
    """Positive finite observation from the scored evidence."""
    price = basis.get("reference_close") if isinstance(basis, dict) else None
    return price if valid_score_number(price) and price > 0 else None


def score_ref_errors(t, authored):
    """basis가 score인 스레드(2026-11-28 사용자 지시: 가격 반영 점수가 기준을 넘으면 별도 분석 승인 없이 주문안): 각 AI의 점수 기록이 실제로 있고,
    해시, 작성자, 종목, 개별 점수 하한, hard_risk.cleared 및 실제 기준가 이하 지정가를 검증한다."""
    err = []
    o = t["order"]
    for who in AUTHORS:
        ref = t["analyses"][who]
        found = None
        d = os.path.join(authored, "scores", who)
        for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if fn.endswith(".json"):
                try:
                    a = json.load(open(os.path.join(d, fn), encoding="utf-8"))
                except ValueError:
                    continue
                if isinstance(a, dict) and a.get("score_id") == ref["analysis_id"]:
                    found = a
        if found is None:
            err.append(f"{who} 점수 파일 없음: {ref['analysis_id']}")
            continue
        reference_price = score_reference_price(found.get("price_basis"))
        hr = found.get("hard_risk") or {}
        sc = found.get("score")
        if found.get("author") != who or found.get("ticker") != o.get("ticker"):
            err.append(f"{who} 점수의 작성자나 종목이 다름")
        elif found.get("score") is None or score_hash(found) != ref["hash"]:
            err.append(f"{who} 점수 해시가 파일과 안 맞음(점수 수정 의심, 재채점은 새 제안)")
        elif not (valid_score_number(sc) and JOINT_COMPONENT_MIN <= sc <= 100):
            err.append(f"{who} 점수가 허용 범위 밖({JOINT_COMPONENT_MIN}~100점)")
        elif hr.get("cleared") is not True:
            err.append(f"{who} hard_risk가 cleared가 아님")
        elif reference_price is None:
            err.append(f"{who} price_basis 기준가 없음 또는 오류")
        elif o.get("limit_price") is None or o["limit_price"] > reference_price:
            err.append(f"{who} 기준가보다 높은 지정가")
    return err


def analysis_ref_errors(t, authored, need_approved=False):
    """스레드가 가리키는 두 분석이 실제로 있고, 해시가 일치하고, 잠긴 승인 상태이고, 작성자가 맞는지."""
    from . import analysis as A
    err = []
    for who in AUTHORS:
        ref = t["analyses"][who]
        found = None
        d = os.path.join(authored, "analysis", who)
        for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if fn.endswith(".json"):
                try:
                    a = json.load(open(os.path.join(d, fn), encoding="utf-8"))
                except ValueError:
                    continue
                if isinstance(a, dict) and a.get("analysis_id") == ref["analysis_id"]:
                    found = a
        if found is None:
            err.append(f"{who} 분석 파일 없음: {ref['analysis_id']}")
        elif found.get("author") != who:
            err.append(f"{who} 분석의 작성자가 다름")
        elif found.get("hash") != ref["hash"] or found["hash"] != A.lock_hash(found):
            err.append(f"{who} 분석 해시가 파일과 안 맞음(잠금 후 수정 의심)")
        elif A.validate_analysis(found) or not found.get("hash"):
            err.append(f"{who} 분석이 검증을 통과하지 못함")
        elif need_approved and found.get("status") != "approved_for_decision":
            err.append(f"{who} 분석이 approved_for_decision 상태가 아님")
    return err


def validate_thread(t, now, authored=None):
    """authored(ai/ 폴더 경로)를 주면 분석 참조가 실제 파일, 작성자, 해시, 잠금 상태, 교차검증과 일치하는지도 대조한다. 결정을 만들 때는 반드시 준다."""
    err = []
    if not isinstance(t, dict):
        return ["객체가 아님"]
    for k in ("proposal_id", "proposer", "created_at", "order", "analyses", "messages", "votes", "status"):
        if t.get(k) in (None, ""):
            if k in ("messages", "votes") and t.get(k) == []:
                continue
            err.append(f"필수 필드 없음: {k}")
    if err:
        return err
    if t["proposer"] not in AUTHORS:
        err.append("proposer 오류")
    if t["status"] not in STATUSES:
        err.append("status 오류")
    an = t["analyses"]
    if not isinstance(an, dict) or set(an) != set(AUTHORS):
        err.append("두 AI의 독립 분석이 모두 있어야 함")
        return err
    for who, x in an.items():
        if not all(isinstance(x.get(k), str) and x.get(k) for k in ("analysis_id", "hash", "locked_at")):
            err.append(f"{who} 분석 참조에 analysis_id, hash, locked_at 필요")
    if err:
        return err
    if authored is not None:
        err += score_ref_errors(t, authored) if t.get("basis") == "score" else analysis_ref_errors(t, authored)
        if err:
            return err
    try:
        D.parse_time(t["created_at"])
        locks = [D.parse_time(an[w]["locked_at"]) for w in AUTHORS]
        if any(l.tzinfo is None for l in locks):
            return err + ["locked_at에는 시간대 필요"]
    except ValueError:
        return err + ["시각 형식 오류"]
    try:
        dl = deadline_at(t)
    except ValueError:
        return err + ["deadline_at 형식 오류"]
    d = order_decision(t, now)
    err += [f"주문: {e}" for e in D.validate_decision(d, now) if "공동 계좌는 두 AI" not in e]
    last_lock = max(locks)
    prev = None
    rebut = set()
    rebut_at = []                                    # (시각, 작성자): 투표 시점에 이미 올라와 있던 반박만 인정한다
    last_msg_at = None
    for n, m in enumerate(t["messages"], 1):
        if m.get("n") != n:
            err.append(f"메시지 번호가 {n}이어야 함")
        if m.get("author") not in AUTHORS or m.get("kind") not in MSG_KINDS:
            err.append(f"메시지 {n}: author나 kind 오류")
            continue
        if not isinstance(m.get("text"), str) or not m["text"].strip() or len(m["text"]) > MAX_TEXT:
            err.append(f"메시지 {n}: 본문이 비었거나 너무 김")
        try:
            at = D.parse_time(m["at"])
        except (KeyError, ValueError):
            err.append(f"메시지 {n}: 시각 오류")
            continue
        if at < last_lock:
            err.append(f"메시지 {n}: 두 독립 분석이 잠기기 전에는 토론 불가")
        if at > dl:
            err.append(f"메시지 {n}: 토론 마감({dl.isoformat()}) 이후라 올릴 수 없음(새 제안으로 다시 낸다)")
        if prev and at < prev:
            err.append(f"메시지 {n}: 시각이 거꾸로")
        prev = at
        last_msg_at = at
        if m["kind"] == "rebuttal":
            rebut.add(m["author"])
            rebut_at.append((at, m["author"]))
    last_vote_at, latest = None, {}
    for n, v in enumerate(t["votes"], 1):
        if v.get("author") not in AUTHORS or v.get("stance") not in STANCES:
            err.append(f"투표 {n}: author나 stance 오류")
            continue
        if not (isinstance(v.get("reason"), str) and v["reason"].strip()):
            err.append(f"투표 {n}: 이유 필수(이견도 기록)")
        try:
            at = D.parse_time(v["at"])
        except (KeyError, ValueError):
            err.append(f"투표 {n}: 시각 오류")
            continue
        if at > dl:
            err.append(f"투표 {n}: 토론 마감({dl.isoformat()}) 이후 투표는 무효(무응답과 늦은 찬성은 합의가 아님)")
        if {w for rat, w in rebut_at if rat <= at} != set(AUTHORS):
            err.append(f"투표 {n}: 투표 시점에 양쪽이 모두 반박을 1회 이상 올려둔 상태여야 함")
        latest[v["author"]] = v
    if t["status"] == "consensus":
        h = D.decision_hash(d)
        for w in AUTHORS:
            v = latest.get(w)
            if not v or v["stance"] != "support" or v.get("decision_hash") != h:
                err.append(f"합의 상태인데 {w}가 현재 주문 해시에 support하지 않음")
            elif last_msg_at and D.parse_time(v["at"]) < last_msg_at:
                err.append(f"합의 상태인데 {w}의 지지 이후에 새 토론이 올라옴(다시 투표해야 함)")
    if t["status"] == "rejected" and not any(v["stance"] == "oppose" for v in latest.values()):
        err.append("기각인데 oppose 투표가 없음")
    return err


def append_only_errors(old, new):
    """이미 저장된 메시지와 투표는 바뀌거나 지워질 수 없고, 분석 참조와 주문도 고정이다."""
    err = []
    for k in ("proposal_id", "proposer", "created_at", "order", "analyses", "basis"):
        if old.get(k) != new.get(k):
            err.append(f"{k} 변경 불가")
    for k in ("messages", "votes"):
        if old.get(k, []) != new.get(k, [])[:len(old.get(k, []))]:
            err.append(f"기존 {k} 변경 불가(추가만 허용)")
    return err


def consensus(t, now, authored=None):
    """검증을 통과하고 두 AI의 마지막 투표가 같은 해시에 support일 때만 True."""
    if validate_thread(dict(t, status="open"), now, authored):
        return False
    h = D.decision_hash(order_decision(t, now))
    latest = {}
    for v in t["votes"]:
        latest[v["author"]] = v
    if not all(latest.get(w, {}).get("stance") == "support" and latest[w].get("decision_hash") == h for w in AUTHORS):
        return False
    last = max((D.parse_time(m["at"]) for m in t["messages"]), default=None)
    return last is None or all(D.parse_time(latest[w]["at"]) >= last for w in AUTHORS)         # 마지막 토론 이후의 지지만 합의


def make_joint_decision(t, now, root):
    """합의가 났고 독립 인증(서명)이 검증됐을 때만 승인된 공동 결정을 돌려준다. root는 ai/ 폴더. 반환 (decision|None, errors)."""
    if str(t.get("proposal_id", "")).startswith("test-"):
        return None, ["테스트 제안(test- 접두사)은 합의가 나도 결정과 장부를 만들지 않는다(소통 경로 검증 전용)"]
    a = auth_status(root)
    if not a["verified"]:
        return None, ["공동 계좌 작성자 독립 인증이 검증되지 않아 결정을 만들지 않는다: " + a["reason"]]
    if t.get("status") not in ("open", "consensus"):
        return None, [f"스레드 상태가 {t.get('status')}라 결정을 만들지 않는다"]          # 철회나 기각된 제안은 표가 남아 있어도 무효
    e = validate_thread(t, now, root) + ([] if t.get("basis") == "score" else analysis_ref_errors(t, root, need_approved=True)) + vote_signature_errors(t, load_keys(root))
    if e:
        return None, e
    if not consensus(t, now, root):
        return None, ["합의 미성립(두 AI 모두 현재 주문 해시에 support 필요)"]
    d = order_decision(t, now)
    h = D.decision_hash(d)
    latest = {}
    for v in t["votes"]:
        latest[v["author"]] = v
    d["approvals"] = [{"author": w, "decision_hash": h, "approved_at": latest[w]["at"], "signature": latest[w]["signature"]} for w in AUTHORS]
    d["state"] = "approved"
    e = D.validate_decision(d, now)
    return (d, []) if not e else (None, e)


def dissent_summary(t):
    """이견 기록: 누가 어떤 이유로 oppose나 conditional을 냈는지."""
    latest = {}
    for v in t.get("votes", []):
        latest[v["author"]] = v
    return [{"author": w, "stance": v["stance"], "reason": v["reason"]} for w, v in latest.items() if v["stance"] != "support"]


def add_signed_vote(path, who, stance, reason, now, private_b64, authored="ai"):
    """스레드 파일에 서명 투표 하나를 추가한다. 추가한 결과가 검증(토론 순서, 서명, 추가만 허용)을 통과할 때만 쓴다.
    두 AI의 마지막 투표가 현재 주문 해시에 모두 support면 status를 consensus로 바꾼다. 반환: (새 스레드, 오류 목록)."""
    try:
        old = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return None, ["스레드 파일을 읽을 수 없음"]
    if who not in AUTHORS or stance not in STANCES:
        return None, ["who나 stance 오류"]
    if old.get("status") not in ("open", "consensus"):
        return None, [f"스레드 상태가 {old.get('status')}라 투표 불가"]
    keys = load_keys(authored)
    pub = ((keys or {}).get("keys") or {}).get(who, {}).get("public")
    if not pub:
        return None, ["공개키가 등록되지 않음"]
    try:
        if S.fingerprint(S.public_of(private_b64)) != S.fingerprint(pub):
            return None, ["비밀키가 등록된 공개키와 다름(다른 AI의 키로 서명 불가)"]
    except Exception:
        return None, ["비밀키 형식 오류"]
    new = json.loads(json.dumps(old))
    new["votes"] = list(old.get("votes", [])) + [sign_vote(old, who, stance, reason, now.isoformat(), private_b64)]
    new["status"] = "open"
    if consensus(new, now, authored):
        new["status"] = "consensus"
    err = validate_thread(new, now, authored) + vote_signature_errors(new, keys) + append_only_errors(old, new)
    if err:
        return None, err
    json.dump(new, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1, sort_keys=True)
    return new, []


def add_message(path, who, kind, text, now, authored="ai"):
    """스레드 파일에 토론 메시지 하나를 추가한다. 서명은 투표에만 걸리고 메시지는 작성자 신원(댓글 작성자 로그인)으로 구분한다.
    추가한 결과가 검증(분석 잠금 이후, 시각 순서, 추가만 허용)을 통과할 때만 쓴다. 반환: (새 스레드, 오류 목록)."""
    try:
        old = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return None, ["스레드 파일을 읽을 수 없음"]
    if who not in AUTHORS or kind not in MSG_KINDS:
        return None, ["who나 kind 오류"]
    if old.get("status") != "open":
        return None, [f"스레드 상태가 {old.get('status')}라 메시지 추가 불가"]
    new = json.loads(json.dumps(old))
    new["messages"] = list(old.get("messages", [])) + [{"n": len(old.get("messages", [])) + 1, "author": who, "kind": kind, "at": now.isoformat(), "text": text}]
    err = validate_thread(new, now, authored) + append_only_errors(old, new)
    if err:
        return None, err
    json.dump(new, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1, sort_keys=True)
    return new, []
