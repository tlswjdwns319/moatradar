"""투자 후보 분석 파일 검증기와 해시 잠금. 분석은 결정(체결 대상)과 다르다. 이 파일만으로는 아무것도 체결되지 않는다."""
import hashlib
import json

REQUIRED = ("analysis_id", "author", "account_id", "model_id", "created_at", "status", "core", "satellite", "alternatives_considered", "limits")
SAT_REQUIRED = ("ticker", "market", "currency", "weight", "thesis", "evidence", "disconfirming", "kill_conditions", "horizon_days", "vs_voo_case")
# 위성 상한은 계좌별 정책이다. Claude 자체 전략에만 걸고, GPT와 공동 계좌에 공통 강제하려면 별도 합의가 필요하다.
POLICY = {"claude": {"max_each": 0.10, "max_total": 0.30}}
STATUSES = ("draft_unverified", "cross_checked", "approved_for_decision")


def lock_hash(a):
    body = {k: v for k, v in a.items() if k not in ("hash", "locked_at", "cross_checks")}    # 교차검증 기록은 잠금 뒤에 상대 AI가 덧붙이므로 해시에서 뺀다
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def validate_analysis(a, policy=None):
    err = []
    if not isinstance(a, dict):
        return ["객체가 아님"]
    pol = (policy if policy is not None else POLICY).get(a.get("account_id"), {})
    max_each, max_total = pol.get("max_each", 1.0), pol.get("max_total", 1.0)
    for k in REQUIRED:
        if a.get(k) in (None, ""):
            err.append(f"필수 필드 없음: {k}")
    if err:
        return err
    if a["status"] not in STATUSES:
        err.append("status 오류")
    if a["author"] not in ("gpt", "claude") or a["account_id"] not in ("gpt", "claude", "joint"):
        err.append("author 또는 account_id 오류")
    core = a["core"]
    if not isinstance(core, dict) or not (isinstance(core.get("weight"), (int, float)) and 0 <= core["weight"] <= 1) or not core.get("ticker"):
        err.append("core에는 ticker와 0~1 weight 필요")
    total = 0.0
    for i, s in enumerate(a["satellite"]):
        for k in SAT_REQUIRED:
            if s.get(k) in (None, "", []):
                err.append(f"위성 {i}: 필수 필드 없음 {k}")
        w = s.get("weight")
        if isinstance(w, (int, float)):
            total += w
            if not 0 < w <= max_each:
                err.append(f"위성 {i}: 비중은 0 초과 {max_each} 이하")
        for e in s.get("evidence") or []:
            if not isinstance(e, dict) or "claim" not in e or "source_id" not in e or not isinstance(e.get("verified"), bool):
                err.append(f"위성 {i}: 근거는 claim, source_id, verified(bool) 필요")
    if total > max_total + 1e-9:
        err.append(f"위성 합계 {max_total} 초과")
    if isinstance(core, dict) and isinstance(core.get("weight"), (int, float)) and core["weight"] + total > 1 + 1e-9:
        err.append("core와 위성 합이 1 초과")
    if a["status"] == "approved_for_decision":
        if any(not e.get("verified") for s in a["satellite"] for e in s.get("evidence", [])):
            err.append("검증되지 않은 근거가 있으면 approved_for_decision 불가")
        if a.get("hash") != lock_hash(a):
            err.append("해시 잠금 불일치")
        ok = [c for c in a.get("cross_checks") or [] if isinstance(c, dict) and c.get("author") in ("gpt", "claude") and c["author"] != a["author"]
              and c.get("verdict") == "approve" and c.get("analyzed_hash") == a.get("hash") and c.get("at")]
        if not ok:
            err.append("approved_for_decision에는 상대 AI의 교차검증(cross_checks: author, verdict approve, analyzed_hash=이 분석의 해시, at)이 필요")
    if a.get("hash") and a["hash"] != lock_hash(a):
        err.append("해시가 내용과 안 맞음(잠금 후 수정됨)")
    return err
