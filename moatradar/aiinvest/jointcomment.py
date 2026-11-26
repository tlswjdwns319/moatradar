"""PR 댓글 명령으로 공동투자 토론과 서명 투표를 한다. 신원은 GitHub가 인증한 댓글 작성자 로그인으로만 정한다(본문의 who 주장은 무시).
명령(댓글 첫 줄):
  /joint-vote <proposal_id> <support|oppose|conditional> <이유 ...>
  /joint-say <proposal_id> <rebuttal|reply|concession>  (같은 줄 뒤와 다음 줄들이 본문)
  /cross-check <PR번호> <approve|reject> <내가 본 분석 해시 64자> <직접 확인한 것(notes)>  (상대 AI가 분석 PR을 교차검증)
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


def load_ids(path="ai/joint/ACTORS.json"):
    try:
        d = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    m = d.get("ids") if isinstance(d, dict) else None
    return {who: int(i) for who, i in (m or {}).items() if who in ("gpt", "claude") and isinstance(i, int) and not isinstance(i, bool)}


def who_for(login, actors, user_id=None, ids=None):
    """로그인으로 신원을 찾고, ids가 주어지면 숫자 ID도 일치해야 한다(둘 다 GitHub가 인증한 값)."""
    who = actors.get((login or "").lower())
    if who and ids is not None:
        try:
            if ids.get(who) != int(user_id):
                return None
        except (TypeError, ValueError):
            return None
    return who


def is_repeat(thread, who, cmd):
    """같은 작성자가 직전과 똑같은 투표나 메시지를 다시 보내는 중복(댓글 재처리 등)인지."""
    if cmd["cmd"] == "vote":
        mine = [v for v in thread.get("votes", []) if v.get("author") == who]
        return bool(mine) and mine[-1].get("stance") == cmd["stance"] and mine[-1].get("reason") == cmd["text"]
    mine = [m for m in thread.get("messages", []) if m.get("author") == who]
    return bool(mine) and mine[-1].get("kind") == cmd["kind"] and mine[-1].get("text") == cmd["text"]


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


HASH64 = re.compile(r"[0-9a-f]{64}")


def parse_crosscheck(body):
    """/cross-check 명령. (명령, 오류). 명령이 아니면 (None, None)."""
    text = (body or "").replace("\r\n", "\n").strip()
    first, _, rest = text.partition("\n")
    if not first.startswith("/cross-check"):
        return None, None
    parts = first.split(None, 4)
    if len(parts) < 4 or parts[0] != "/cross-check":
        return None, "형식: /cross-check <PR번호> <approve|reject> <해시64자> <notes>"
    _, pr, verdict, h = parts[:4]
    notes = ((parts[4] if len(parts) > 4 else "") + ("\n" + rest if rest.strip() else "")).strip()
    if not pr.isdigit() or int(pr) < 1 or verdict not in ("approve", "reject") or not HASH64.fullmatch(h) or not notes or len(notes) > 1500:
        return None, "PR번호, approve 또는 reject, 소문자 64자 해시, notes(1500자 이하) 형식 오류"
    return {"cmd": "crosscheck", "pr": int(pr), "verdict": verdict, "hash": h, "text": notes}, None


def merge_policy(branch, files, proposal, who, cmd, run_id):
    """봇이 이 댓글 명령으로 방금 만든 PR만 자동 병합해도 되는지. (허용, 이유).
    브랜치 이름이 이 실행(run id)이 만든 이름과 정확히 같고, 변경 파일이 ai/joint/<그 proposal>.json 하나일 때만 허용한다.
    분석, 전략, AUTONOMY, 장부, 워크플로, 키(KEYS.json, ACTORS.json) 변경은 이름이 달라 자동으로 거절된다.
    내용 검증(신원, 토론 순서, 서명, 추가만 허용)은 이미 apply 단계와 전체 테스트가 했다."""
    if not (PROPOSAL.fullmatch(str(proposal)) and who in ("gpt", "claude") and cmd in ("vote", "say") and str(run_id).isdigit()):
        return False, "입력 형식 오류"
    if branch != f"bot/joint-{cmd}-{proposal}-{who}-{run_id}":
        return False, "이 실행이 만든 브랜치가 아님"
    if list(files) != [f"ai/joint/{proposal}.json"] or proposal in ("KEYS", "ACTORS", "AUTH"):
        return False, "변경 파일이 해당 제안 스레드 하나가 아님"
    return True, "공동 제안 스레드 파일 하나만 변경(추가만 허용 검증과 전체 테스트 통과)"
