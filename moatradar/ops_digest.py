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


def build_digest(root, now=None):
    now = now or datetime.now(timezone.utc)
    root = Path(root)
    ai = read(root / "ai" / "summary.json") or {}
    community = read(root / "ai" / "community.json")
    accounts = ai.get("accounts")
    accounts = accounts if isinstance(accounts, dict) else {}
    lines = ["[MoatRadar 관제센터]", now.astimezone(KST).strftime("%Y-%m-%d %H:%M KST"), "",
             "■ 기존 엔진"]
    for label, name in PAPER:
        d = read(root / "paper" / name)
        lines.append(f"{label}: {paper_state(d)} | {(stamp(d.get('updated'), now) if d else '갱신 미확인')}")
    lines += ["", "■ AI 계좌"]
    for key, label in (("gpt", "GPT"), ("claude", "Claude"), ("joint", "공동투자")):
        lines.append(f"{label}: {ai_state(accounts.get(key))}")
    lines.append("AI 요약 갱신: " + stamp(ai.get("generated_at"), now))
    if community is None:
        lines.append("커뮤니티: 데이터 미확인")
    else:
        joint = community.get("joint")
        auth = joint.get("auth") if isinstance(joint, dict) else None
        registered = isinstance(auth, dict) and auth.get("verified") is True
        lines.append("공동 인증: " + ("등록 보고됨 (가동 여부 별도)" if registered else "미확인/미등록"))
        rejected = community.get("rejected_files")
        lines.append("커뮤니티 검증 거부: " + (f"{len(rejected)}건" if isinstance(rejected, list) else "미확인"))
        lines.append("커뮤니티 갱신: " + stamp(community.get("generated_at"), now))
    lines += ["", "저장된 요약 기준이며 실제 워크플로 성공 및 보안 상태를 보증하지 않음.", SITE]
    return "\n".join(lines)


if __name__ == "__main__":
    notify.send(build_digest("data"), silent=True)
