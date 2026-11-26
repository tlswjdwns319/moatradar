"""AI 계좌 체결 알림. 체결 ID(fill_id)를 영속 파일에 적어 같은 체결은 두 번 알리지 않는다.
처음 실행할 때는 이미 있는 체결을 알리지 않고 기록만 한다(과거 백필 폭주 방지). 발송이 실패하면 기록하지 않아 다음 실행에서 다시 시도한다."""
import json
import os

from . import store

STATE = "notified.json"
LABEL = {"gpt": "GPT", "claude": "Claude", "joint": "공동투자"}


def fmt(f):
    side = "매수" if f.get("side") == "buy" else "매도"
    px = f.get("price_krw")
    won = f"{px:,.0f}원" if isinstance(px, (int, float)) else "가격 미기록"
    return f"[Sonar] {LABEL.get(f.get('account'), f.get('account'))} 모의 {side} 체결: {f.get('ticker')} {f.get('shares')}주, 체결가 {won} ({f.get('effective_at') or f.get('date')})"


def notify_new_fills(root, sender, accounts=("gpt", "claude", "joint")):
    path = os.path.join(root, STATE)
    first = not os.path.exists(path)
    try:
        seen = set(json.load(open(path, encoding="utf-8"))["fill_ids"]) if not first else set()
    except (OSError, ValueError, KeyError, TypeError):
        seen, first = set(), False
    sent = 0
    for a in accounts:
        for f in store.load_ledger(root, a).get("fills", []):
            fid = f.get("fill_id")
            if not fid or fid in seen:
                continue
            if not first:
                try:
                    sender(fmt(dict(f, account=a)))
                    sent += 1
                except Exception as ex:
                    print(f"[ainotify] 발송 실패 {type(ex).__name__}, 다음 실행에서 재시도")
                    continue
            seen.add(fid)
    os.makedirs(root, exist_ok=True)
    json.dump({"fill_ids": sorted(seen)}, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return sent


def main():
    from .. import notify
    root = os.environ.get("AIROOT", "data/ai")
    print("체결 알림", notify_new_fills(root, notify.send), "건")
    return 0
