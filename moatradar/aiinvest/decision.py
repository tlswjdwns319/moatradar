"""투자 결정 데이터 계약 검증기(단계 1 초안). 자연어 댓글이 아니라 이 구조의 JSON만 실행 대상이다.
이 모듈은 검증만 한다. 장부를 쓰지 않고 체결하지 않는다."""
import hashlib
import math
import json
import re
from datetime import datetime, timedelta

ACCOUNTS = ("gpt", "claude", "joint")
AUTHORS = ("gpt", "claude")
MARKETS = {"US": "USD", "KR": "KRW"}
ACTIONS = ("buy", "sell", "hold")
ORDER_TYPES = ("next_open", "limit", "now")     # now: 장중 실행기(aitrigger)가 지금 시세로 체결. 실행기가 못 잡으면 일일 실행이 다음 개장 시가로 체결한다.
STATES = ("proposed", "approved", "rejected", "filled", "expired", "canceled")
MAX_LIFETIME = timedelta(days=7)
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{5,63}$")
# 주문 조건 필드. 이 중 하나라도 바뀌면 해시가 달라져 기존 승인은 무효가 된다(근거 문구는 포함하지 않는다).
ORDER_FIELDS = ("account_id", "ticker", "market", "currency", "action", "target_weight", "target_amount",
                "order_type", "limit_price", "expires_at", "strategy_version")
OPTIONAL_HASH_FIELDS = ("sell_fraction", "source_order_hash")


def num(x):
    """유한한 숫자만 통과. bool, nan, inf는 거부한다(isinstance만으로는 True와 inf가 통과함)."""
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def parse_time(s):
    return datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def decision_hash(d):
    order = {k: d.get(k) for k in ORDER_FIELDS}
    # 부분 매도 조건과 원본 재량 주문 해시는 있을 때만 해시에 넣는다. 없으면(전량 매도, 기존 결정) 옛 해시가 그대로 유지된다.
    for k in OPTIONAL_HASH_FIELDS:
        if d.get(k) is not None:
            order[k] = d[k]
    return hashlib.sha256(json.dumps(order, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def fill_id(decision_id):
    """체결 id는 결정 id에서 결정적으로 만든다. 재시도해도 같은 id라서 중복 체결을 걸러낼 수 있다."""
    return "fill-" + hashlib.sha256(str(decision_id).encode("utf-8")).hexdigest()[:16]


def validate_decision(d, now):
    """오류 문자열 목록을 돌려준다. 빈 목록이면 형식상 유효. now는 시간대가 있는 datetime."""
    err = []
    if not isinstance(d, dict):
        return ["결정이 객체가 아님"]
    for k in ("decision_id", "account_id", "author", "model_id", "strategy_version", "ticker", "market", "currency",
              "action", "order_type", "observed_at", "expires_at", "rationale", "state"):
        if d.get(k) in (None, ""):
            err.append(f"필수 필드 없음: {k}")
    if err:
        return err
    if not ID_RE.match(str(d["decision_id"])):
        err.append("decision_id 형식 오류(소문자, 숫자, _, -, 6~64자)")
    if d["account_id"] not in ACCOUNTS:
        err.append("account_id 오류")
    if d["author"] not in AUTHORS:
        err.append("author 오류")
    if d["account_id"] in ("gpt", "claude") and d["author"] != d["account_id"]:
        err.append("독립 계좌는 자기 계좌의 결정만 낼 수 있음")
    if d["market"] not in MARKETS:
        err.append("market 오류")
    elif d["currency"] != MARKETS[d["market"]]:
        err.append("market과 currency가 안 맞음")
    if d["action"] not in ACTIONS:
        err.append("action 오류")
    if d["order_type"] not in ORDER_TYPES:
        err.append("order_type 오류")
    if d["state"] not in STATES:
        err.append("state 오류")
    if d["order_type"] == "limit" and not (num(d.get("limit_price")) and d["limit_price"] > 0):
        err.append("limit 주문에는 양수 limit_price 필요")
    if d["action"] == "buy":
        w, a = d.get("target_weight"), d.get("target_amount")
        if (w is None) == (a is None):
            err.append("buy는 target_weight 또는 target_amount 중 하나만")
        if w is not None and not (num(w) and 0 < w <= 1):
            err.append("target_weight는 0 초과 1 이하")
        if a is not None and not (num(a) and a > 0):
            err.append("target_amount는 양수")
    if d.get("sell_fraction") is not None and (d["action"] != "sell" or not (num(d["sell_fraction"]) and 0 < d["sell_fraction"] <= 1)):
        err.append("sell_fraction은 sell에서만, 0 초과 1 이하")
    if not isinstance(d.get("source_ids", []), list):
        err.append("source_ids는 목록")
    try:
        obs, exp = parse_time(d["observed_at"]), parse_time(d["expires_at"])
        if obs.tzinfo is None or exp.tzinfo is None:
            err.append("시각에는 시간대 필요")
        else:
            if exp <= obs:
                err.append("expires_at이 observed_at보다 늦어야 함")
            if exp - obs > MAX_LIFETIME:
                err.append("유효기간 최대 7일")
            if obs > now + timedelta(minutes=5):
                err.append("observed_at이 미래")
            if d["state"] in ("proposed", "approved") and exp <= now:
                err.append("만료된 결정")
    except ValueError:
        err.append("시각 형식 오류")
    if d["account_id"] == "joint" and d["state"] in ("approved", "filled"):
        err += joint_approval_errors(d)
    return err


def joint_approval_errors(d):
    """공동 계좌는 두 AI가 같은 주문 조건(해시)을 각각 승인해야 한다. 작성자 신원 증명은 아니다(내용 동일성만)."""
    h = decision_hash(d)
    ok = {a.get("author") for a in d.get("approvals", []) if isinstance(a, dict) and a.get("decision_hash") == h}
    return [] if ok >= set(AUTHORS) else ["공동 계좌는 두 AI가 현재 주문 조건과 같은 해시로 승인해야 함"]
