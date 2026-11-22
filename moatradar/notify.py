"""텔레그램 알림. 설정이 없으면 조용히 넘어가지 않고 예외를 던진다."""
import json
import os
import urllib.request

from . import ai
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
NOTIFY_WINDOW_DAYS = 10  # 이보다 오래된 공시는 백필로 보고 알림 안 보냄


def send(text):
    token = os.environ.get("MOATRADAR_TG_TOKEN", "").strip()
    chat = os.environ.get("MOATRADAR_TG_CHAT_ID", "").strip()
    if not token or not chat:
        raise RuntimeError("MOATRADAR_TG_TOKEN / MOATRADAR_TG_CHAT_ID 가 없음")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({"chat_id": chat, "text": text}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        if r.status != 200:
            raise RuntimeError(f"텔레그램 전송 실패 HTTP {r.status}")


def _kst(acceptance):
    dt = datetime.strptime(acceptance, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return dt.astimezone(KST).strftime("%Y-%m-%d %H:%M")


def is_recent(rec, today):
    d = datetime.strptime(rec["filing_date"], "%Y-%m-%d").date()
    return (today - d).days <= NOTIFY_WINDOW_DAYS


def format_new_filing(rec, events):
    mine = [e for e in events if e["observable_at"] == rec["acceptance"]]
    kind = "원공시" if rec["form"] == "13F-HR" else f"수정공시({rec['amendment_type']})"
    lines = [f"[MoatRadar] 버크셔 13F {kind}", f"기준분기 {rec['period']} | 접수 {_kst(rec['acceptance'])} KST"]
    if not mine:
        lines.append("변화 이벤트 없음(보유 종목 {}개)".format(len(rec["positions"])))
        return "\n".join(lines)
    counts = {}
    for e in mine:
        counts[e["action"]] = counts.get(e["action"], 0) + 1
    lines.append(
        "신규 {NEW} / 증가 {INCREASED} / 감소 {DECREASED} / 청산 {EXITED}".format(
            **{k: counts.get(k, 0) for k in ("NEW", "INCREASED", "DECREASED", "EXITED")}
        )
    )
    for act, label in (("NEW", "신규"), ("EXITED", "청산")):
        for e in [x for x in mine if x["action"] == act][:8]:
            flag = " (검증 필요)" if e["flags"] else ""
            lines.append(f"{label}: {e['name']}{flag}")
    for e in top_moves(mine):
        lines.append(f"{gauge(e['pct_change'])} {e['pct_change'] * 100:+.1f}% {e['name']}")
    flagged = sum(1 for e in mine if e["flags"])
    if flagged:
        lines.append(f"주의: 분할 또는 CUSIP 변경 의심 {flagged}건은 신호에서 제외")
    note = ai.comment(facts_text(rec, mine))
    if note:
        lines.append(note)
    return "\n".join(lines)


def gauge(pct, width=10):
    """변화율 게이지. 가운데가 0, 오른쪽이 증가, 왼쪽이 감소. 100퍼센트에서 가득 참."""
    half = width // 2
    n = min(half, int(round(abs(pct) * half)))
    if pct >= 0:
        return "[" + "-" * half + "#" * n + "-" * (half - n) + "]"
    return "[" + "-" * (half - n) + "#" * n + "-" * half + "]"


def top_moves(mine, n=5):
    mv = [e for e in mine if e["action"] in ("INCREASED", "DECREASED") and not e["flags"] and e["pct_change"] is not None]
    return sorted(mv, key=lambda e: abs(e["pct_change"]), reverse=True)[:n]


def facts_text(rec, mine):
    parts = [f"기준분기 {rec['period']}"]
    for act, label in (("NEW", "신규"), ("EXITED", "청산")):
        names = [e["name"] for e in mine if e["action"] == act and not e["flags"]]
        if names:
            parts.append(f"{label}: " + ", ".join(names[:8]))
    for e in top_moves(mine, 3):
        parts.append(f"{e['name']} {e['action']} {e['pct_change'] * 100:+.1f}%")
    return "\n".join(parts) if len(parts) > 1 else ""


def format_failure(detail):
    return f"[MoatRadar] 13F 수집 실패, 신호 없음\n{detail}"
