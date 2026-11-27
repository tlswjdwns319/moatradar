"""공동 심사 통과 종목에서 결정적인 공동 주문 제안 스레드를 만든다(멱등). 주문 권한도 서명도 만들지 않는다.
조건: 비중 추천이 proposal_ready이고, 양측 점수 기록에 명시적 승인(approval.max_buy_price)과 hard_risk 확인이 있고,
양측의 잠긴 승인 분석(approved_for_decision)이 있을 것. 주문은 양측 승인의 교집합(작은 비중, 낮은 상한가, 지정가).
같은 입력이면 같은 proposal_id라 다시 돌려도 중복이 안 생긴다. 주문 조건이 바뀌면 해시가 달라져 기존 투표는 무효이고 새 스레드가 필요하다."""
import hashlib
import json
import os
import re
from datetime import timedelta

from . import decision as D, joint as J

STRATEGY = "joint-screen-v2"


def _slug(t):
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")


def _analysis_ref(authored, who, ticker):
    d = os.path.join(authored, "analysis", who)
    best = None
    for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        try:
            a = json.load(open(os.path.join(d, fn), encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(a, dict) and a.get("account_id") == "joint" and a.get("status") == "approved_for_decision" \
                and any(s.get("ticker") == ticker for s in a.get("satellite") or []) and a.get("hash") and a.get("locked_at"):
            if best is None or a["locked_at"] > best["locked_at"]:
                best = {"analysis_id": a["analysis_id"], "hash": a["hash"], "locked_at": a["locked_at"]}
    return best


def observed_prices(items, data):
    """Use only the screen's evidence pack; never label a close as a live quote."""
    out = {}
    for it in items:
        ticker, day = it.get("ticker"), it.get("evidence_date")
        if not ticker or not day or not re.fullmatch(r"[A-Za-z0-9.^=-]+", ticker) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            continue
        try:
            with open(os.path.join(data, "evidence", day, ticker + ".json"), encoding="utf-8") as f:
                pack = json.load(f)
            rows = [x for x in pack.get("items", []) if x.get("kind") == "market" and x.get("ticker") == ticker]
            if rows:
                row = max(rows, key=lambda x: x.get("fetched_at") or "")
                px = row.get("data", {}).get("last_close")
                if D.num(px) and px > 0:
                    out[ticker] = px
        except (OSError, ValueError, TypeError):
            continue
    return out


def price_cap(record, evidence_date=None):
    """점수 기록이 허용하는 최대 매수가. 점수는 관측 가격을 보고 준다(2026-11-28 사용자 지시).
    새 방식: price_basis {reference_close, evidence_date, stance}가 있으면 이것만 쓴다. 상한은 reference_close 그대로(허용 오차 없음)이고
      stance가 buy일 때만 유효하다. hold이거나 stance가 없으면 매수 승인이 아니다. 증거 날짜가 심사 항목의 증거 날짜와 다르면 재채점 대기다.
    옛 방식: price_basis가 없고 approval.max_buy_price만 있으면 그 값(호환 분기). 두 경로를 섞지 않는다: price_basis가 있으면 approval은 무시한다.
    반환 (상한 또는 None, 출처 또는 None, 사유 또는 None)."""
    rec = record or {}
    pb = rec.get("price_basis")
    if pb is not None:
        if not isinstance(pb, dict):
            return None, None, "price_basis 형식 오류"
        px = pb.get("reference_close")
        if not (D.num(px) and 0 < px < float("inf")):
            return None, None, "price_basis.reference_close 없음"
        if pb.get("stance") != "buy":
            return None, None, "price_basis.stance가 buy가 아님(보류 또는 미기재)"
        if evidence_date and pb.get("evidence_date") != evidence_date:
            return None, None, f"price_basis 날짜 불일치(점수 {pb.get('evidence_date')}, 심사 {evidence_date}): 재채점 필요"
        return px, "score_basis", None
    ap = (rec.get("approval") or {}).get("max_buy_price")
    if D.num(ap) and 0 < ap < float("inf"):
        return ap, "approval", None
    return None, None, "price_basis 또는 approval.max_buy_price 없음"


def build_threads(items, scores, authored, now, available, existing_ids=(), horizon_hours=36, reference_prices=None, active_tickers=()):
    """items: community.json joint_screen.items, scores: {(author, ticker): 점수기록}, available: {ticker: 가용 비중 또는 None}.
    반환 (threads, skipped). skipped는 [{ticker, reason}]로 왜 못 만들었는지 남긴다."""
    out, skipped = [], []
    for it in items:
        t = it.get("ticker")
        sz = it.get("sizing") or {}
        why = None
        if t in set(active_tickers):
            why = "같은 종목의 유효한 공동 제안이 이미 있음(중복 방지)"
        elif sz.get("status") != "proposal_ready" or not D.num(sz.get("target_weight")):
            why = "점수 통과 아님(" + str(sz.get("reason") or sz.get("status")) + ")"
        else:
            prices, weights = [], [sz["target_weight"]]
            for who in J.AUTHORS:
                record = scores.get((who, t)) or {}
                expected = it.get(who + "_score_id")
                if expected and record.get("score_id") != expected:
                    why = f"{who} 점수 export 갱신 대기"
                    break
                ap = record.get("approval") or {}
                cap, _src, problem = price_cap(record, it.get("evidence_date"))
                if cap is None:
                    why = f"{who} 가격 근거 미충족: {problem}"
                    break
                prices.append(cap)
                if D.num(ap.get("max_weight")) and ap["max_weight"] > 0:
                    weights.append(ap["max_weight"])
            if why is None and reference_prices is not None:
                observed = reference_prices.get(t)
                if not D.num(observed) or observed <= 0:
                    why = "관측 가격 없음: 매수 적격 확인 대기"
                elif observed > min(prices):
                    why = f"관심종목/가격대기: 관측 종가 {observed:.2f}, 양측 승인 상한 {min(prices):.2f}"
            if why is None:
                aw = (available or {}).get(t)
                if not D.num(aw) or aw <= 0:
                    why = "가용 비중 없음 또는 불명"
                else:
                    weights.append(aw)
                    refs = {}
                    for w_ in J.AUTHORS:
                        rec = scores.get((w_, t)) or {}
                        if not rec.get("score_id") or not rec.get("created_at"):
                            why = f"{w_} 점수 기록 식별 정보 없음"
                            break
                        refs[w_] = {"analysis_id": rec["score_id"], "hash": J.score_hash(rec), "locked_at": rec["created_at"]}
        if why:
            skipped.append({"ticker": t, "reason": why})
            continue
        w, px = round(min(weights), 6), min(prices)
        cur = "KRW" if it.get("market") == "KR" else "USD"
        order = {"ticker": t, "market": it["market"], "currency": cur, "action": "buy", "order_type": "limit", "target_weight": w, "limit_price": px,
                 "expires_at": (now + timedelta(hours=horizon_hours)).isoformat(), "strategy_version": STRATEGY}
        digest = hashlib.sha256(json.dumps([order["ticker"], w, px, refs["gpt"]["hash"], refs["claude"]["hash"], now.strftime("%Y-%m-%d")], sort_keys=True).encode()).hexdigest()[:8]
        pid = f"screen-{_slug(t)}-{now.strftime('%Y%m%d')}-{digest}"[:64]
        if pid in existing_ids:
            continue
        th = {"proposal_id": pid, "proposer": "claude", "created_at": now.isoformat(), "order": order, "analyses": refs, "basis": "score", "messages": [], "votes": [], "status": "open"}
        errs = [e for e in J.validate_thread(th, now, authored)]
        if errs:
            skipped.append({"ticker": t, "reason": "스레드 검증 실패: " + "; ".join(errs[:2])})
            continue
        out.append(th)
    return out, skipped


def preopen_check(thread, now, authored, minutes_before_open=30, open_at=None):
    """개장 전 점검. 만료, 해시 변경, 서명, 합의 상태를 본다. 반환 {ready, problems}. 결정이나 장부는 만들지 않는다."""
    problems = []
    v = J.view(thread, now)
    if v["state"] in ("expired", "rejected", "withdrawn"):
        problems.append(f"스레드 상태 {v['state']}")
    problems += J.validate_thread(dict(thread, status="open"), now, authored)
    if v["state"] == "open":
        problems += [f"{a['who']} {a['needs']} 대기" for a in v["awaiting"]]
    if open_at is not None and now > open_at - timedelta(minutes=minutes_before_open) and v["state"] == "open":
        problems.append("개장 30분 전 시점에 합의 미성립")
    return {"ready": not problems and v["state"] == "consensus", "problems": problems}


def _latest_scores(authored):
    """ai/scores/<author>/*.json 중 종목별 최신 기록. 검증은 community export가 하고 여기서는 승인 필드만 읽는다."""
    best = {}
    for who in J.AUTHORS:
        d = os.path.join(authored, "scores", who)
        for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            try:
                o = json.load(open(os.path.join(d, fn), encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(o, dict) and o.get("ticker") and o.get("created_at"):
                k = (who, o["ticker"])
                if k not in best or o["created_at"] > best[k]["created_at"]:
                    best[k] = o
    return best


def write_status(skipped, data="data/ai", now=None):
    """건너뜀 사유를 data/ai/joint_queue_status.json로 남긴다(UI가 이유를 보여주는 용도). 사유가 같으면 파일을 다시 쓰지 않는다."""
    path = os.path.join(data, "joint_queue_status.json")
    items = sorted(({"ticker": s["ticker"], "reason": s["reason"]} for s in skipped), key=lambda x: x["ticker"])
    try:
        if json.load(open(path, encoding="utf-8")).get("waiting") == items:
            return False
    except (OSError, ValueError):
        pass
    json.dump({"schema_version": 1, "updated_at": (now.isoformat() if now else None), "waiting": items},
              open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return True


def main(authored="ai", data="data/ai", write=True):
    """community.json의 공동 심사 결과로 제안 스레드를 만든다. 이미 있는 제안은 건너뛴다. 서명과 결정은 만들지 않는다."""
    from datetime import datetime, timezone
    from . import capacity as CP
    now = datetime.now(timezone.utc).replace(microsecond=0)
    items = json.load(open(os.path.join(data, "community.json"), encoding="utf-8")).get("joint_screen", {}).get("items", [])
    led = json.load(open(os.path.join(data, "ledgers", "joint.json"), encoding="utf-8"))
    avail = {it["ticker"]: CP.available_weight(led, it["ticker"], now.strftime("%Y-%m-%d")) for it in items}
    jd = os.path.join(authored, "joint")
    existing = {fn[:-5] for fn in os.listdir(jd) if fn.endswith(".json")} if os.path.isdir(jd) else set()
    active = set()
    for fn in (os.listdir(jd) if os.path.isdir(jd) else []):
        if not fn.endswith(".json") or fn in ("KEYS.json", "ACTORS.json"):
            continue
        try:
            tj = json.load(open(os.path.join(jd, fn), encoding="utf-8"))
            if J.view(tj, now)["state"] in ("open", "consensus"):
                active.add(((tj.get("order") or {}).get("ticker")))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    th, skipped = build_threads(items, _latest_scores(authored), authored, now, avail, existing, reference_prices=observed_prices(items, data), active_tickers=active)
    for t in th:
        if write:
            json.dump(t, open(os.path.join(jd, t["proposal_id"] + ".json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("만듦:", t["proposal_id"], t["order"]["ticker"], t["order"]["target_weight"], t["order"]["limit_price"])
    for s in skipped:
        print("건너뜀:", s["ticker"], s["reason"])
    if write:
        write_status(skipped, data, now)
    return th, skipped


if __name__ == "__main__":
    main()
