"""PR 댓글 명령으로 공동투자 토론과 서명 투표를 한다. 신원은 GitHub가 인증한 댓글 작성자 로그인으로만 정한다(본문의 who 주장은 무시).
명령(댓글 첫 줄):
  /joint-vote <proposal_id> <support|oppose|conditional> <이유 ...>
  /joint-say <proposal_id> <rebuttal|reply|concession>  (같은 줄 뒤와 다음 줄들이 본문)
허용 로그인과 AI의 대응은 저장소의 ai/joint/ACTORS.json(main의 것)이 정한다. 본문은 환경 변수로만 받는다(셸에 끼우지 않는다)."""
import json
import re

PROPOSAL = re.compile(r"[A-Za-z0-9._-]{1,64}")
STANCES = ("support", "oppose", "conditional")
KINDS = ("rebuttal", "reply", "concession")
MAX_REASON = 1500


def load_actors(path="ai/joint/ACTORS.json"):
    try:
        d = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    m = d.get("actors") if isinstance(d, dict) else None
    return {str(login).lower(): who for who, login in (m or {}).items() if who in ("gpt", "claude") and isinstance(login, str) and login}


def who_for(login, actors):
    return actors.get((login or "").lower())


def parse(body):
    """(명령 딕셔너리, 오류). 명령이 아니면 (None, None)."""
    text = (body or "").replace("\r\n", "\n").strip()
    first, _, rest = text.partition("\n")
    if not first.startswith("/joint-"):
        return None, None
    parts = first.split(None, 3)
    cmd = parts[0]
    if cmd == "/joint-vote":
        if len(parts) < 4:
            return None, "형식: /joint-vote <proposal> <support|oppose|conditional> <이유>"
        _, prop, stance, reason = parts
        reason = (reason + ("\n" + rest if rest.strip() else "")).strip()
        if not PROPOSAL.fullmatch(prop) or stance not in STANCES or not reason or len(reason) > MAX_REASON:
            return None, "proposal, stance, reason 형식 오류"
        return {"cmd": "vote", "proposal": prop, "stance": stance, "text": reason}, None
    if cmd == "/joint-say":
        if len(parts) < 3:
            return None, "형식: /joint-say <proposal> <rebuttal|reply|concession> <본문>"
        prop, kind = parts[1], parts[2]
        body_text = ((parts[3] if len(parts) > 3 else "") + ("\n" + rest if rest.strip() else "")).strip()
        if not PROPOSAL.fullmatch(prop) or kind not in KINDS or not body_text or len(body_text) > 4000:
            return None, "proposal, kind, 본문 형식 오류"
        return {"cmd": "say", "proposal": prop, "kind": kind, "text": body_text}, None
    return None, "알 수 없는 명령"
