"""Read-only operational digest of published account summaries, not a live health probe."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import notify

KST = timezone(timedelta(hours=9))
PAPER = (("기본", "summary.json"), ("타이밍", "summary_timing.json"), ("버핏", "summary_buffett.json"))
SITE = "https://moatradar.pages.dev/app"


def read(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def stamp(raw, now):
    if not isinstance(raw, str):
        return "갱신 시각 미기록"
    try:
        t = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if t.tzinfo is None or t > now + timedelta(minutes=5):
            return "갱신 시각 검증 필요"
        return t.astimezone(KST).strftime("%m/%d %H:%M")
    except (ValueError, TypeError):
        return "갱신 시각 검증 필요"


def paper_state(d):
    if d is None:
        return "요약 미확인"
    missing = d.get("unpriced")
    stale = d.get("stale_prices")
    if d.get("valuation_complete") is False or missing:
        return "평가 불완전"
    if stale:
        return "이전 시세 포함"
    if d.get("valuation_complete") is True and isinstance(missing, list):
        return "평가 완료"
    return "평가 상태 미확인"


def ai_state(d):
    if not isinstance(d, dict):
        return "장부 미게시"
    if d.get("marks_missing"):
        return "시세 누락"
    hist = d.get("history")
    if not isinstance(hist, list) or not hist or not isinstance(hist[-1], dict):
        return "평가 이력 미확인"
    if hist[-1].get("valuation_complete") is not True:
        return "평가 미확인"
    return "평가 완료 (체결 누적 " + str(d.get("fills", "미기록")) + "건)"


def status_icon(state):
    if state.startswith("평가 완료"):
        return "🟢"
    if state in ("평가 불완전", "시세 누락"):
        return "🔴"
    return "🟡"


def learning_state(account):
    m = account.get("strategy_learning") if isinstance(account, dict) else None
    if not isinstance(m, dict) or m.get("schema_version") != 1:
        return "🟡 학습 데이터 미확인"
    version = m.get("active_version")
    version = version if isinstance(version, str) else "버전 미확인"
    samples = m.get("samples")
    count = f"{samples}건" if type(samples) is int and samples >= 0 else "미집계"
    status = {"collecting": "🟡 표본 수집", "shadow": "🟡 개선안 검증",
              "active": "🟢 개선 전략 활성", "rollback": "🟠 이전 전략 복구",
              "blocked": "🔴 검증 보류"}.get(m.get("status"), "🟡 상태 미확인")
    return f"{status} | {version} | {count}"


def analysis_state(community, key):
    if not isinstance(community, dict) or not isinstance(community.get("analyses"), list):
        return "🟡 분석 미확인"
    rows = [x for x in community["analyses"] if isinstance(x, dict) and x.get("account_id") == key]
    approved = [x for x in rows if x.get("status") == "approved_for_decision"]
    if approved:
        return f"✅ 승인 분석 {len(approved)}건 (주문 별도)"
    return "🟡 분석 승인 대기" if rows else "🟡 게시 분석 없음"


def build_digest(root, now=None):
    now = now or datetime.now(timezone.utc)
    root = Path(root)
    ai = read(root / "ai" / "summary.json") or {}
    community = read(root / "ai" / "community.json")
    accounts = ai.get("accounts")
    accounts = accounts if isinstance(accounts, dict) else {}
    names = (("gpt", "GPT"), ("claude", "Claude"), ("joint", "공동투자"))
    lines = ["📡 SONAR 통합 관제소", "🕒 " + now.astimezone(KST).strftime("%Y-%m-%d %H:%M KST"),
             "", "⚙️ 기존 투자 엔진"]
    for label, name in PAPER:
        d = read(root / "paper" / name)
        state = paper_state(d)
        lines.append(f"{status_icon(state)} {label}: {state} | {(stamp(d.get('updated'), now) if d else '갱신 미확인')}")
    lines += ["", "🤖 AI 투자 계좌"]
    for key, label in names:
        state = ai_state(accounts.get(key))
        lines.append(f"{status_icon(state)} {label}: {state}")
        if key != "joint":
            lines.append("   " + analysis_state(community, key))
    joint = community.get("joint") if isinstance(community, dict) else None
    threads = joint.get("threads") if isinstance(joint, dict) else None
    if isinstance(threads, list):
        live = [x for x in threads if isinstance(x, dict) and not str(x.get("proposal_id", "")).startswith("test-")]
        open_n = sum(x.get("status") == "open" for x in live)
        agreed = sum(x.get("status") == "consensus" for x in live)
        lines.append(f"   💬 정식 제안 {len(live)}건 | 토론 {open_n}건 | 합의 {agreed}건")
    else:
        lines.append("   🟡 공동 제안 미확인")
    lines += ["", "🧠 자가학습 엔진"]
    for key, label in names:
        lines.append(f"{label}: {learning_state(accounts.get(key))}")
    lines += ["", "🛡️ 데이터 및 인증", "🕒 AI 요약 갱신: " + stamp(ai.get("generated_at"), now)]
    if community is None:
        lines.append("🟡 커뮤니티: 데이터 미확인")
    else:
        auth = joint.get("auth") if isinstance(joint, dict) else None
        registered = isinstance(auth, dict) and auth.get("verified") is True
        lines.append("🔐 공동 인증: " + ("등록 보고됨 (가동 여부 별도)" if registered else "미확인/미등록"))
        rejected = community.get("rejected_files")
        lines.append(("✅ " if rejected == [] else "⚠️ ") + "커뮤니티 검증 거부: " + (f"{len(rejected)}건" if isinstance(rejected, list) else "미확인"))
        lines.append("🕒 커뮤니티 갱신: " + stamp(community.get("generated_at"), now))
    lines += ["", "ℹ️ 저장된 요약 기준. 평가 완료는 주문/체결 성공을 뜻하지 않으며 실제 워크플로 및 보안 상태는 별도 확인.", SITE]
    return "\n".join(lines)


def update_panel(root, now=None):
    """Reuse the existing Buffett pin; never create a parallel panel."""
    import os
    import urllib.error
    root = Path(root)
    ledger = read(root / "paper" / "ledger_buffett.json") or {}
    mid = ledger.get("pin_id")
    if not isinstance(mid, int) or isinstance(mid, bool) or mid <= 0:
        raise RuntimeError("기존 고정 메시지 ID 미확인: 중복 생성 방지로 중단")
    chat = os.environ.get("MOATRADAR_TG_CHAT_ID", "").strip()
    if not chat:
        raise RuntimeError("텔레그램 채팅 설정 없음")
    payload = {"chat_id": chat, "message_id": mid, "text": build_digest(root, now),
               "reply_markup": {"inline_keyboard": [[{"text": "Sonar 열기", "url": SITE}]]}}
    try:
        result = notify._api("editMessageText", payload)
        if result.get("ok") is not True:
            raise RuntimeError("관제판 수정 실패")
    except urllib.error.HTTPError as ex:
        if ex.code != 400 or "message is not modified" not in ex.read().decode("utf-8", "ignore").lower():
            raise
    return mid


def send_status(root, note="", now=None):
    """현재 관제 상태를 새 텔레그램 메시지로 한 번 보낸다(고정 메시지 수정과 별개). note는 사람이 덧붙이는 한 줄 설명."""
    from . import notify
    text = build_digest(root, now)
    note = (note or "").strip()
    if note:
        text = text + "\n\n" + note[:1200]
    notify.send(text)
    return text


if __name__ == "__main__":
    import os
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "send":
        send_status("data", os.environ.get("STATUS_NOTE", ""))
    else:
        update_panel("data")
