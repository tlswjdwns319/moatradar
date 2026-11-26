"""투자 후보 분석 파일 검증기와 해시 잠금. 분석은 결정(체결 대상)과 다르다. 이 파일만으로는 아무것도 체결되지 않는다."""
import hashlib
import json

REQUIRED = ("analysis_id", "author", "account_id", "model_id", "created_at", "status", "core", "satellite", "alternatives_considered", "limits")
SAT_REQUIRED = ("ticker", "market", "currency", "weight", "thesis", "evidence", "disconfirming", "kill_conditions", "horizon_days", "vs_voo_case")
# 위성 상한은 계좌별 정책이다. Claude 자체 전략에만 걸고, GPT와 공동 계좌에 공통 강제하려면 별도 합의가 필요하다.
POLICY = {"claude": {"max_each": 0.15, "max_total": 0.60}}   # 2026-11-26 사용자 지시로 완화(전술 칸 도입). 이 천장 안에서 비중과 현금 비율은 AI가 정한다.
SLEEVES = ("long", "tactical")
TACTICAL_MAX_DAYS = 90         # 전술 칸 보유 기간 상한(일). 엔진이 하루 한 번 돌아서 단타는 며칠에서 몇 주짜리 스윙이다.
TACTICAL_LOSS_CEILING = 40     # 전술 칸이 선언할 수 있는 종목당 최대 손실(퍼센트)의 천장. 목숨 걸고 하되 한 번에 죽지는 않게.
STATUSES = ("draft_unverified", "cross_checked", "approved_for_decision")
BENCH = ("VOO", "VT")           # 비교 기준 ETF. 사용자 지시(2026-11-26): 이들의 합계 보유 비중은 포트폴리오의 20퍼센트 미만으로 유지한다.
BENCH_CAP = 0.20


def lock_hash(a):
    body = {k: v for k, v in a.items() if k not in ("hash", "locked_at", "cross_checks")}    # 교차검증 기록은 잠금 뒤에 상대 AI가 덧붙이므로 해시에서 뺀다
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def reinvest_errors(a):
    """재투자 정책(선택). 배당, 매도 대금, 수익으로 쌓인 여분 현금을 AI가 어디에 쓸지 분석에 미리 적어둔다(잠금 해시에 포함되어 바꾸려면 새 분석과 교차검증 필요).
    mode: core(기본, 코어에 재투자), hold_cash(현금 유지도 판단), discretionary(자동 재투자 없음. 배당주, 새 종목, ETF 등 어디에 쓸지는 그때그때 새 분석 버전으로 판단), split(targets 비율대로 분할). targets는 이 분석의 코어나 위성 종목만, share 합 1 이하(나머지는 현금)."""
    r = a.get("reinvest")
    if r is None:
        return []
    if not isinstance(r, dict) or r.get("mode") not in ("core", "hold_cash", "split", "discretionary"):
        return ["reinvest.mode는 core, hold_cash, split, discretionary 중 하나"]
    if r["mode"] == "split":
        allowed = {a["core"]["ticker"]} | {s.get("ticker") for s in a.get("satellite", [])} if isinstance(a.get("core"), dict) else set()
        t = r.get("targets")
        if not isinstance(t, list) or not t:
            return ["reinvest.targets 필요"]
        tot = 0
        for x in t:
            if not isinstance(x, dict) or x.get("ticker") not in allowed or not (isinstance(x.get("share"), (int, float)) and not isinstance(x.get("share"), bool) and 0 < x["share"] <= 1):
                return ["reinvest.targets는 이 분석의 코어나 위성 종목과 0 초과 1 이하 share"]
            tot += x["share"]
        if tot > 1 + 1e-9:
            return ["reinvest.targets share 합이 1 초과"]
    if not isinstance(r.get("reason"), str) or len(r["reason"].strip()) < 10:
        return ["reinvest.reason 10자 이상(왜 이렇게 쓰는지)"]
    return []


def sleeve_errors(a):
    """장기 칸과 전술 칸(선택). sleeves = {long_weight, tactical_weight, tactical_max_loss_pct}를 선언하면 위성마다 sleeve(long, tactical)를 적어야 한다.
    칸별 비중 합은 선언을 넘을 수 없고, 전술 위성은 보유 기간 TACTICAL_MAX_DAYS 이하와 손실 규칙(loss_from_cost_pct)이 선언한 최대 손실 이하여야 한다."""
    sl = a.get("sleeves")
    if sl is None:
        return []
    if not isinstance(sl, dict):
        return ["sleeves는 객체"]
    err = []
    num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)
    for k in ("long_weight", "tactical_weight"):
        if not (num(sl.get(k)) and 0 <= sl[k] <= 1):
            err.append(f"sleeves.{k}는 0~1")
    ml = sl.get("tactical_max_loss_pct")
    if not (num(ml) and 0 < ml <= TACTICAL_LOSS_CEILING):
        err.append(f"sleeves.tactical_max_loss_pct는 0 초과 {TACTICAL_LOSS_CEILING} 이하")
    if err:
        return err
    used = {"long": 0.0, "tactical": 0.0}
    for i, s in enumerate(a.get("satellite", [])):
        k = s.get("sleeve")
        if k not in SLEEVES:
            err.append(f"위성 {i}: sleeve는 {SLEEVES} 중 하나")
            continue
        if num(s.get("weight")):
            used[k] += s["weight"]
        if k == "tactical":
            if not (num(s.get("horizon_days")) and 0 < s["horizon_days"] <= TACTICAL_MAX_DAYS):
                err.append(f"위성 {i}: 전술 칸 보유 기간은 {TACTICAL_MAX_DAYS}일 이하")
            lc = [r.get("value") for r in s.get("kill_rules") or [] if isinstance(r, dict) and r.get("type") == "loss_from_cost_pct" and num(r.get("value"))]
            if not lc or min(lc) > ml:
                err.append(f"위성 {i}: 전술 칸은 loss_from_cost_pct 손절이 선언한 최대 손실 {ml} 이하여야 함")
    for k, w in (("long", sl["long_weight"]), ("tactical", sl["tactical_weight"])):
        if used[k] > w + 1e-9:
            err.append(f"{k} 칸 위성 합 {used[k]:.3f}가 선언 {w} 초과")
    if sl["long_weight"] + sl["tactical_weight"] + (a["core"]["weight"] if isinstance(a.get("core"), dict) and num(a["core"].get("weight")) else 0) > 1 + 1e-9:
        err.append("sleeves와 core 합이 1 초과")
    return err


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
    err += reinvest_errors(a)
    err += sleeve_errors(a)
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
        lp = s.get("entry_limit_price")
        if lp is not None and not (isinstance(lp, (int, float)) and not isinstance(lp, bool) and lp > 0):
            err.append(f"위성 {i}: entry_limit_price는 양수(현지 통화 가격)")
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
        # 독립 계좌(claude, gpt)는 상대 AI의 승인 없이 자기 판단으로 매매한다(사용자 지시 2026-11-26). 상대의 교차검증은 기록되고 UI에 보이지만 필수가 아니고 reject도 막지 못한다.
        # 대신 형식과 증거는 기계가 막는다(해시, 검증된 근거, 증거팩 source_id, kill_rules, 장중 시세 금지는 rules.entry_decisions). 공동 계좌만 상대 AI의 승인이 필수다.
        if a["account_id"] == "joint":
            last = {}      # 같은 해시에 대한 상대 AI의 가장 마지막 판정이 approve여야 한다(나중에 reject가 오면 막힌다)
            for c in a.get("cross_checks") or []:
                if isinstance(c, dict) and c.get("author") in ("gpt", "claude") and c["author"] != a["author"] and c.get("analyzed_hash") == a.get("hash") and c.get("at"):
                    last[c["author"]] = c.get("verdict")
            if not [w for w, v in last.items() if v == "approve"]:
                err.append("공동 계좌의 approved_for_decision에는 상대 AI의 교차검증(cross_checks: author, verdict approve, analyzed_hash=이 분석의 해시, at)이 필요")
    if a["status"] != "draft_unverified" and isinstance(core, dict) and core.get("ticker") in BENCH and isinstance(core.get("weight"), (int, float)) and core["weight"] >= BENCH_CAP:
        err.append(f"비교 기준 ETF({core['ticker']}) 코어 비중은 {BENCH_CAP:.0%} 미만이어야 함(VOO는 이겨야 할 기준선)")
    if a.get("hash") and a["hash"] != lock_hash(a):
        err.append("해시가 내용과 안 맞음(잠금 후 수정됨)")
    return err


def add_cross_check(a, who, verdict, analyzed_hash, notes, now):
    """상대 AI의 교차검증 기록을 덧붙인다(해시에서 빠지는 필드). 검증자가 본 해시를 직접 말해야 하고, 파일의 실제 해시와 같아야 한다.
    반환 (분석, 오류 목록). 오류가 있으면 분석은 바뀌지 않는다."""
    err = []
    if not isinstance(a, dict) or not a.get("hash"):
        return a, ["잠기지 않은 분석(hash 없음)"]
    if who not in ("gpt", "claude") or who == a.get("author"):
        err.append("교차검증은 분석을 쓴 AI의 상대만 할 수 있음")
    if verdict not in ("approve", "reject"):
        err.append("verdict는 approve 또는 reject")
    if a["hash"] != lock_hash(a):
        err.append("분석 해시가 내용과 안 맞음")
    if analyzed_hash != a["hash"]:
        err.append("검증자가 본 해시가 이 분석의 해시와 다름(내용이 바뀌었거나 다른 버전을 봤음)")
    notes = (notes or "").strip()
    if not notes:
        err.append("무엇을 직접 확인했는지 notes 필요")
    prev = [c for c in a.get("cross_checks") or [] if isinstance(c, dict) and c.get("author") == who and c.get("analyzed_hash") == analyzed_hash]
    if prev and prev[-1].get("verdict") == verdict and prev[-1].get("notes") == notes:
        err.append("직전과 같은 내용의 중복 교차검증")
    if err:
        return a, err
    b = dict(a)
    b["cross_checks"] = list(a.get("cross_checks") or []) + [{"author": who, "verdict": verdict, "analyzed_hash": analyzed_hash, "at": now.replace(microsecond=0).isoformat(), "notes": notes[:1500]}]
    return b, []
