"""정식 운영 승인 게이트. 기본값은 초안 전용(draft_only): 결정 파일이 있어도 아무것도 체결하지 않는다.
사용자가 ai/AUTONOMY.json을 main에 병합하면 그 계좌만 자율 모드가 되고, 이후에는 거래마다 허락을 받지 않는다. 대신 이 파일의 한도 안에서만 체결된다.
- 이 파일을 바꾸는 PR은 AI가 열지 않는다(예약 작업 프롬프트로 금지). 병합은 사용자만 하므로 병합이 곧 승인이다.
- kill_switch가 true이면 전 계좌가 즉시 초안 전용으로 돌아간다. 이미 가진 포지션은 그대로 둔다.
- 공동(joint) 계좌는 독립 인증이 구현되기 전에는 승인 파일에 적혀 있어도 자율 모드가 되지 않는다."""
import json
import os
from datetime import datetime

from . import decision as D
from . import joint as J

ACCOUNTS = ("gpt", "claude", "joint")
MARKETS = ("US", "KR")


# 시장 자체를 사는 벤치마크는 개별 종목 베팅이 아니라서 주문당 한도와 종목별 하루 누적 한도에서 뺀다(하루 주문 건수 한도는 그대로).
# 설정 파일로 늘릴 수 없다. 코드에 고정.
BENCHMARK_TICKERS = ("VOO", "VT")

# 하루에 새로 사는 총량(시드 대비, 벤치마크 포함 모든 종목 합계)의 하드 상한. 코드 고정, 설정으로 늘릴 수 없다.
# 분할 진입(rules.ENTRY_DAILY_FRAC 3퍼센트)과 재투자(rules.SWEEP_DAILY_FRAC 5퍼센트)는 이 안에 들어가게 만들어진다. 이 상한은 손으로 만든 큰 결정이 한 번에 체결되는 것을 막는 안전망이다.
DAILY_BUY_CAP = 0.10


def load(path):
    try:
        return json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return None


def validate_config(cfg):
    err = []
    if not isinstance(cfg, dict) or not isinstance(cfg.get("accounts"), dict) or not cfg["accounts"]:
        return ["accounts 필요"]
    if cfg.get("approved_by") != "user" or not cfg.get("approved_at"):
        err.append("approved_by는 user, approved_at 필요")
    else:
        try:
            datetime.fromisoformat(cfg["approved_at"])
        except ValueError:
            err.append("approved_at 형식 오류")
    if not isinstance(cfg.get("kill_switch", False), bool):
        err.append("kill_switch는 bool")
    for acc, c in cfg["accounts"].items():
        if acc not in ACCOUNTS:
            err.append(f"{acc}: 알 수 없는 계좌")
            continue
        if not isinstance(c, dict) or c.get("autonomous") is not True:
            continue
        lim = c.get("limits") or {}
        w, n = lim.get("max_order_weight"), lim.get("max_orders_per_day")
        if not (D.num(w) and 0 < w <= 0.25):
            err.append(f"{acc}: max_order_weight는 0 초과 0.25 이하")
        if not (isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= 10):
            err.append(f"{acc}: max_orders_per_day는 1~10 정수")
        if not (isinstance(lim.get("markets"), list) and lim["markets"] and set(lim["markets"]) <= set(MARKETS)):
            err.append(f"{acc}: markets는 {MARKETS}의 부분집합")
    return err


def mode(cfg, account, ai_dir="ai"):
    """자율 모드는 설정이 유효하고, 비상 정지가 꺼져 있고, 그 계좌가 명시적으로 autonomous true일 때만.
    공동 계좌는 추가로 서명 인증(KEYS.json 등록과 사용자의 보관 분리 확인)이 검증되어야 한다."""
    if not cfg or validate_config(cfg) or cfg.get("kill_switch"):
        return "draft_only"
    if account == "joint" and not J.auth_status(ai_dir)["verified"]:
        return "draft_only"
    return "autonomous" if (cfg["accounts"].get(account) or {}).get("autonomous") is True else "draft_only"


def joint_signature_errors(d, keys):
    """공동 결정은 체결 직전에 두 AI의 서명을 다시 검증한다. 손으로 만든 결정 파일은 두 비밀키 없이는 통과할 수 없다."""
    from . import sign as S
    h = D.decision_hash(d)
    err = []
    got = {a.get("author"): a for a in d.get("approvals", []) if isinstance(a, dict)}
    for who in ("gpt", "claude"):
        a = got.get(who)
        pub = ((keys or {}).get("keys") or {}).get(who, {}).get("public")
        if not a or not pub or a.get("decision_hash") != h or not isinstance(a.get("signature"), str) or not S.verify(
                pub, S.message(d.get("thesis_id"), h, who, "support", a.get("approved_at")), a["signature"]):
            err.append(f"{who} 서명 검증 실패")
    return err


BUYABLE_GRADES = ("A+", "A0", "B+", "B0")      # 살 거면 이 등급이어야 한다. C+ 이하를 주면서 사는 모순을 막는다(2026-11-27 사용자 지적). 비중 상한은 두지 않는다


def _buy_grades(ai_dir, now):
    """(계좌, 시장:종목, 작성자) -> 주문 시각 이전에 기록된 유효한 buy_grade 여부. 검증을 통과한 커뮤니티 의견만 인정한다."""
    import os
    from . import community as C
    out = {}
    for fn, o in C._load(os.path.join(ai_dir, "community", "opinions")):
        if o is None or C.validate_opinion(o):
            continue
        if o.get("buy_grade") in BUYABLE_GRADES and o.get("ticker") and o.get("market") and o["created_at"] <= now.isoformat():
            out[(o["account_id"], f"{o['market']}:{o['ticker']}", o["author"])] = True
    return out


def _screen_pass(ai_dir, d):
    """공동 심사 점수 통과 여부. 내보낸 data/ai/community.json의 joint_screen에서 sizing.status가 proposal_ready이고
    결정 비중이 추천 비중 이하일 때만 True. 점수 통과가 B0 등급 대신 매수 자격이 된다(2026-11-27 사용자 지시: 점수 통과하면 사지게)."""
    import json, os
    fp = os.path.join(os.path.dirname(os.path.abspath(ai_dir)), "data", "ai", "community.json")
    try:
        with open(fp, encoding="utf-8") as f:
            items = json.load(f).get("joint_screen", {}).get("items", [])
    except (OSError, ValueError):
        return False
    for it in items:
        sz = it.get("sizing") or {}
        if it.get("ticker") == d.get("ticker") and sz.get("status") == "proposal_ready" and D.num(sz.get("target_weight")):
            w = d.get("target_weight") if D.num(d.get("target_weight")) else None
            return w is not None and w <= sz["target_weight"] + 1e-9
    return False


def make_gate(cfg, ai_dir="ai"):
    """execute.run에 넘기는 게이트. gate(account, decisions, ledger, now) -> (실행 가능, 보류 목록)."""
    def gate(account, decisions, ledger, now):
        graded = _buy_grades(ai_dir, now)
        if mode(cfg, account, ai_dir) != "autonomous":
            return [], [{"decision_id": d.get("decision_id"), "reason": "초안 전용: 정식 운영 승인 전이라 체결하지 않음"} for d in decisions]
        lim = cfg["accounts"][account]["limits"]
        today = now.strftime("%Y-%m-%d")
        used = sum(1 for f in ledger["fills"] if str(f.get("recorded_at", ""))[:10] == today)
        ok, skipped = [], []
        day_w = {}                                                          # 종목별 하루 누적 매수 비중(같은 종목을 결정 id만 바꿔 쪼개는 우회 방지)
        for f in ledger["fills"]:
            if f.get("side") == "buy" and str(f.get("recorded_at", ""))[:10] == today:
                day_w[f["ticker"]] = day_w.get(f["ticker"], 0) + f["amount_krw"] / ledger["seed_krw"]
        # 이미 접수됐지만 아직 체결되지 않은 살아 있는 매수 결정은 오늘 체결될 수 있으므로 한도에 미리 넣는다.
        # (이걸 빼면 어제 접수한 6퍼센트와 4퍼센트가 오늘 체결되는 날 새 6퍼센트 주문이 심사를 통과해 하루 10퍼센트 한도를 넘는다.)
        filled_ids = {f.get("decision_id") for f in ledger["fills"]}
        for d in decisions:
            did = d.get("decision_id")
            if d.get("action") != "buy" or did not in ledger.get("received", {}) or did in filled_ids or D.validate_decision(d, now):
                continue
            sz = d["target_weight"] if D.num(d.get("target_weight")) else (d["target_amount"] / ledger["seed_krw"] if D.num(d.get("target_amount")) else 0)
            if d.get("ticker") not in BENCHMARK_TICKERS:
                day_w[d.get("ticker")] = day_w.get(d.get("ticker"), 0) + sz
        day_total = sum(day_w.values()) + sum(
            (d["target_weight"] if D.num(d.get("target_weight")) else d["target_amount"] / ledger["seed_krw"])
            for d in decisions if d.get("action") == "buy" and d.get("ticker") in BENCHMARK_TICKERS and d.get("decision_id") in ledger.get("received", {})
            and d.get("decision_id") not in filled_ids and not D.validate_decision(d, now) and (D.num(d.get("target_weight")) or D.num(d.get("target_amount"))))
        for d in sorted(decisions, key=lambda x: (x.get("observed_at", ""), x.get("decision_id", ""))):
            did = d.get("decision_id")
            already = did in ledger.get("received", {})                    # 이미 접수된 결정은 한도 재심사 없이 계속 진행
            why = None
            size = None
            if d.get("action") == "buy":
                if D.num(d.get("target_weight")):
                    size = d["target_weight"]
                elif D.num(d.get("target_amount")):
                    size = d["target_amount"] / ledger["seed_krw"]
            if account == "joint" and joint_signature_errors(d, J.load_keys(ai_dir)):
                why = "공동 승인 서명 검증 실패: " + ", ".join(joint_signature_errors(d, J.load_keys(ai_dir)))
            elif d.get("market") not in lim["markets"]:
                why = "허용 시장 밖"
            elif d.get("action") == "buy" and d.get("ticker") in BENCHMARK_TICKERS and d.get("market") == "US" and d.get("currency") == "USD":
                if d.get("target_weight") is None and d.get("target_amount") is None:
                    why = "매수 크기(target_weight나 target_amount) 없음"
            elif d.get("action") == "buy":
                w = d.get("target_weight")
                amt = d.get("target_amount")
                if w is None and amt is None:
                    why = "매수 크기(target_weight나 target_amount) 없음"
                elif w is not None and w > lim["max_order_weight"]:
                    why = f"주문 비중 한도 초과({w} > {lim['max_order_weight']})"
                elif amt is not None and amt > lim["max_order_weight"] * ledger["seed_krw"]:
                    why = "주문 금액 한도 초과"
                else:
                    size = w if w is not None else amt / ledger["seed_krw"]
                    if not already and day_w.get(d.get("ticker"), 0) + size > lim["max_order_weight"] + 1e-9:
                        why = "같은 종목 하루 누적 매수 한도 초과(결정을 쪼개도 한도는 같다)"
                    elif not already:
                        day_w[d.get("ticker")] = day_w.get(d.get("ticker"), 0) + size
            if why is None and d.get("action") == "buy" and did not in filled_ids:
                missing = [a for a in (("gpt", "claude") if account == "joint" else (account,))
                           if not graded.get((account, f"{d.get('market')}:{d.get('ticker')}", a))]
                if missing and account == "joint" and _screen_pass(ai_dir, d):
                    missing = []                                           # 공동은 점수 통과(비중은 추천 이하)가 등급을 대신한다
                if missing:
                    why = "매수 등급 없음 또는 B0 미만(" + ", ".join(missing) + "): 살 거면 B0 이상 buy_grade 의견이 먼저 기록돼야 한다. 점수와 행동이 모순이면 안 된다"
            if why is None and not already and size is not None and day_total + size > DAILY_BUY_CAP + 1e-9:
                why = f"하루 총 매수 한도 초과({DAILY_BUY_CAP}, 벤치마크 포함): 목표 비중은 며칠에 나눠서 채운다"
            if why is None and not already:
                if used >= lim["max_orders_per_day"]:
                    why = f"하루 주문 한도 초과({lim['max_orders_per_day']})"
                else:
                    used += 1
            if not why and not already and size is not None:
                day_total += size
            (skipped.append({"decision_id": did, "reason": why}) if why else ok.append(d))
        return ok, skipped
    return gate
