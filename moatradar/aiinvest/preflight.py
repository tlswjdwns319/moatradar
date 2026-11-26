"""분석을 잠그거나 상대 AI에게 넘기기 전에 기계가 먼저 거르는 사전 점검. 상대 AI의 교차검증은 판단에만 쓰이도록, 형식과 출처 실수는 여기서 끝낸다.
검사: 기본 검증기 통과, 해시, 위성마다 kill_rules, 모든 근거 source_id가 증거팩에 있음, 위성마다 시세나 재무나 공시 근거 하나 이상, 근거가 가리키는 시세가 장중에 수집된 일봉이 아님."""
import json
from datetime import datetime, timedelta, timezone

from . import analysis as A, evidence as E

KST = timezone(timedelta(hours=9))


def intraday_market(item):
    """시세 항목이 정규장 중에 수집된 오늘자 일봉인지(그러면 확정 종가가 아니다)."""
    if not isinstance(item, dict) or item.get("kind") != "market":
        return False
    try:
        t = datetime.fromisoformat(str(item["fetched_at"]).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        last = str((item.get("data") or {}).get("last_date") or item.get("published_at") or "")[:10]
    except (KeyError, ValueError):
        return False
    tick = str(item.get("ticker") or "")
    if tick.endswith((".KS", ".KQ")):
        k = t.astimezone(KST)
        return k.strftime("%Y-%m-%d") == last and 9 * 60 <= k.hour * 60 + k.minute < 15 * 60 + 40
    u = t.astimezone(timezone.utc)
    return u.strftime("%Y-%m-%d") == last and 13 * 60 + 30 <= u.hour * 60 + u.minute < 21 * 60 + 5


def check(a, known):
    """사전 점검 문제 목록(빈 리스트면 통과). known은 evidence.known_ids 결과."""
    err = list(A.validate_analysis(a))
    if not isinstance(a, dict) or not isinstance(a.get("satellite"), list):
        return err
    for s in a["satellite"]:
        t = s.get("ticker")
        ids = [e.get("source_id") for e in s.get("evidence") or [] if isinstance(e, dict)]
        miss = E.missing_sources([i for i in ids if i], known)
        if miss:
            err.append(f"{t}: 증거팩에 없는 source_id {miss[:3]}")
        if not E.has_primary_evidence(ids, known):
            err.append(f"{t}: 시세, 재무, 공시 근거가 하나도 없음(뉴스만으로는 불가)")
        if not s.get("kill_rules"):
            err.append(f"{t}: kill_rules 없음")
        for i in ids:
            if intraday_market(known.get(i)):
                err.append(f"{t}: {i}는 장중에 수집한 시세라 확정 종가로 쓸 수 없음(마감 후 수집분으로 교체)")
    return err


def main(paths, root="data/ai"):
    known = E.known_ids(root)
    bad = 0
    for p in paths:
        with open(p, encoding="utf-8") as f:
            a = json.load(f)
        errs = check(a, known)
        print(("통과 " if not errs else "실패 ") + p)
        for e in errs:
            print("  -", e)
        bad += bool(errs)
    return 1 if bad else 0
