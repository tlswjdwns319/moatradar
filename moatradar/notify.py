"""텔레그램 알림. 설정이 없으면 조용히 넘어가지 않고 예외를 던진다."""
import json
import os
import urllib.error
import urllib.request

from . import ai
from .names import ko_name
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
NOTIFY_WINDOW_DAYS = 10  # 이보다 오래된 공시는 백필로 보고 알림 안 보냄


def send_alert(text, silent=False):
    """체결, 공시, 아침 보고 같은 알림 전용. MOATRADAR_TG_ALERT_CHAT_ID(별도 알림방)가 있으면 거기로, 없으면 기존 채팅(관제소)으로 보낸다.
    관제판(고정 메시지), 현황 전송, 워크플로 실패와 복구는 관제소 채팅에 남는다."""
    return send(text, silent=silent, chat=os.environ.get("MOATRADAR_TG_ALERT_CHAT_ID", "").strip() or None)


def send(text, silent=False, chat=None):
    token = os.environ.get("MOATRADAR_TG_TOKEN", "").strip()
    chat = chat or os.environ.get("MOATRADAR_TG_CHAT_ID", "").strip()
    if not token or not chat:
        raise RuntimeError("MOATRADAR_TG_TOKEN / MOATRADAR_TG_CHAT_ID 가 없음")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({"chat_id": chat, "text": text, "disable_notification": bool(silent)}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        if r.status != 200:
            raise RuntimeError(f"텔레그램 전송 실패 HTTP {r.status}")


def _api(method, payload):
    token = os.environ.get("MOATRADAR_TG_TOKEN", "").strip()
    if not token:
        raise RuntimeError("MOATRADAR_TG_TOKEN 가 없음")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def upsert_pinned(text, message_id=None, url=None):
    """고정 메시지 한 개를 계속 수정한다. 없으면 새로 보내고 고정. 반환: message_id.
    url이 있으면 '앱 열기' 버튼을 단다. 고정에는 봇의 메시지 고정 권한이 필요하다."""
    chat = os.environ.get("MOATRADAR_TG_CHAT_ID", "").strip()
    if not chat:
        raise RuntimeError("MOATRADAR_TG_CHAT_ID 가 없음")
    markup = {"inline_keyboard": [[{"text": "앱 열기", "url": url}]]} if url else None
    if message_id:
        body = {"chat_id": chat, "message_id": message_id, "text": text}
        if markup:
            body["reply_markup"] = markup
        try:
            _api("editMessageText", body)
            return message_id
        except urllib.error.HTTPError as ex:
            if ex.code != 400:   # 400은 내용이 같거나 메시지가 사라진 경우: 새로 만든다
                raise
            if "not modified" in ex.read().decode("utf-8", "ignore"):
                return message_id
    body = {"chat_id": chat, "text": text, "disable_notification": True}
    if markup:
        body["reply_markup"] = markup
    mid = _api("sendMessage", body)["result"]["message_id"]
    try:
        _api("pinChatMessage", {"chat_id": chat, "message_id": mid, "disable_notification": True})
    except Exception as ex:
        print(f"[notify] 고정 실패(봇 권한 확인): {type(ex).__name__}")
    return mid


def _kst(acceptance):
    dt = datetime.strptime(acceptance, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return dt.astimezone(KST).strftime("%Y-%m-%d %H:%M")


def is_recent(rec, today):
    d = datetime.strptime(rec["filing_date"], "%Y-%m-%d").date()
    return (today - d).days <= NOTIFY_WINDOW_DAYS


def bar(pct, up_mark="\U0001F7E9", down_mark="\U0001F7E5", empty="\u2B1C", width=10):
    """v5 스타일 막대. 변화율 절대값 100퍼센트에서 가득 참. 늘면 초록, 줄면 빨강."""
    n = min(width, int(round(abs(pct) * width)))
    return (up_mark if pct >= 0 else down_mark) * n + empty * (width - n)


_ACT = {"NEW": "신규 편입", "EXITED": "전량 정리", "INCREASED": "비중 증가", "DECREASED": "비중 감소", "INCREASE": "비중 증가", "DECREASE": "비중 감소"}


def _label(e, mine):
    same = [x for x in mine if x["name"] == e["name"] and x["action"] != "UNCHANGED"]
    return ko_name(e["name"]) + (f" (코드 끝 {e['cusip'][-3:]})" if len(same) > 1 else "")


_FALLBACK = {
    "big_up": ["{n} 대놓고 쓸어담았네 게이야. 이유는 공시에 안 나오니까 지레짐작은 접어라",
               "{n} 물량 확 늘렸다. 노인네가 작정하고 담은 거 맞는데 왜 담았는지는 우리도 모른다 게이야",
               "{n} 비중 미친듯이 키웠네. 근데 공시는 한참 늦은 성적표라 그냥 참고만 해라"],
    "small_up": ["{n} 조금 더 담았다. 이 정도는 소음이니까 호들갑 떨지 마라 게이야",
                 "{n} 살짝 늘렸네. 별일 아니다"],
    "big_down": ["{n} 크게 던졌네 게이야. 왜 팔았는지는 공시에 없으니까 소설 쓰지 마라",
                 "{n} 절반 가까이 덜어냈다. 이유는 모르니까 단정은 하지 마라 게이야",
                 "{n} 대놓고 비중 줄였네. 그래도 공시는 늦은 정보라 지금 상황은 다를 수 있다"],
    "small_down": ["{n} 조금 덜어냈다. 이 정도는 정리 수준이니까 쫄지 마라 게이야",
                   "{n} 살짝 줄였네. 별 의미 없다"],
    "new": ["{n} 새로 들어왔다 게이야. 왜 샀는지는 모르니까 일단 직접 파봐라"],
    "exited": ["{n} 싹 정리했네. 이유는 공시에 없다 게이야"],
}


def fallback_comment(e, rank=0):
    """AI가 실패해도 말풍선은 항상 붙게 코드가 쓰는 기본 해설. 숫자는 안 쓴다."""
    a, p = e["action"], e["pct_change"] or 0
    key = ("new" if a == "NEW" else "exited" if a == "EXITED" else
           ("big_up" if p >= 0.5 else "small_up") if p > 0 else ("big_down" if p <= -0.5 else "small_down"))
    opts = _FALLBACK[key]
    return opts[rank % len(opts)].format(n=ko_name(e["name"]))


def _verdict(e):
    p = e["pct_change"]
    if e["action"] == "NEW":
        return "새로 담음. 이유는 공시에 안 나옴"
    if e["action"] == "EXITED":
        return "전량 정리"
    if p >= 0.5:
        return "대폭 증가"
    if p > 0:
        return "소폭 증가"
    if p <= -0.5:
        return "대폭 감소"
    return "소폭 감소"


def _usd_m(v):
    return f"${v / 1_000_000:,.0f}M"


def format_new_filing(rec, events, now=None):
    now = now or datetime.now(KST)
    mine = [e for e in events if e["observable_at"] == rec["acceptance"]]
    kind = "원공시" if rec["form"] == "13F-HR" else f"수정공시({rec['amendment_type']})"
    lines = [f"\U0001F440\U0001F514 \U0001F4C5 13F 요약 {now.strftime('%Y-%m-%d')}", ""]
    lines += ["\U0001F514 새 알림", f"- 버크셔 13F {kind} | 기준분기 {rec['period']} | 접수 {_kst(rec['acceptance'])} KST", ""]
    if not mine:
        lines.append(f"변화 이벤트 없음(보유 종목 {len(rec['positions'])}개)")
        return "\n".join(lines)
    counts = {}
    for e in mine:
        counts[e["action"]] = counts.get(e["action"], 0) + 1
    lines.append("\U0001F4CB 변화 요약")
    lines.append("\U0001F195 신규 {NEW} | \U0001F53A 증가 {INCREASED} | \U0001F53B 감소 {DECREASED} | \U0001F6AA 청산 {EXITED}".format(
        **{k: counts.get(k, 0) for k in ("NEW", "INCREASED", "DECREASED", "EXITED")}))
    lines.append("")
    clean = [e for e in mine if not e["flags"]]
    for act, icon, label in (("NEW", "\U0001F195", "신규"), ("EXITED", "\U0001F6AA", "청산")):
        for e in [x for x in clean if x["action"] == act][:8]:
            val = e["value_usd_after"] if act == "NEW" else e["value_usd_before"]
            lines.append(f"{icon} {_label(e, mine)} {label} {_usd_m(val)}")
    if any(e["action"] in ("NEW", "EXITED") for e in clean):
        lines.append("")
    moves = top_moves(mine)
    if moves:
        lines.append("\U0001F4DD 종목별 상세 (변화 큰 순)")
        for rank, e in enumerate(moves):
            icon = "\U0001F53A" if e["pct_change"] > 0 else "\U0001F53B"
            big = abs(e["pct_change"]) >= 0.5
            lines.append("-" * 22)
            lines.append(f"{icon} {_label(e, mine)} {e['pct_change'] * 100:+.1f}%")
            lines.append(f"{bar(e['pct_change'])} {abs(e['pct_change']) * 100:.0f}%")
            lines.append(f"주식 {e['shares_before']:,} -> {e['shares_after']:,}")
            lines.append(f"평가액 {_usd_m(e['value_usd_after'])}")
            lines.append(f"{'\u2705' if big else '\u274C'} 변화 50% 이상   \u2705 데이터 검증")
            lines.append("\U0001F7E1 판단: 직접 검토" if big else "\U0001F7E0 판단: 관망")
            note = rank < 3 and ai.comment(f"{ko_name(e['name'])} {_ACT.get(e['action'], '변화')} {e['pct_change'] * 100:+.1f}% "
                              f"{e['shares_before']:,}주에서 {e['shares_after']:,}주로 변함 (기준분기 {rec['period']})")
            lines.append(f"\U0001F4AC {note or fallback_comment(e, rank)}")
    flagged = len(mine) - len(clean)
    if flagged:
        lines.append("")
        lines.append(f"\U0001F6A8 주의: 분할 또는 코드 변경 의심 {flagged}건은 신호에서 제외")
    lines.append("-" * 22)
    lines.append("판단은 변화 크기만 본 거고 가치 필터는 아직 없다.")
    lines.append("13F는 최대 45일 늦은 정보라 참고용. 주문은 직접.")
    return "\n".join(lines)


def format_heartbeat(filings, events, now=None):
    """매일 무음으로 가는 점검 메시지. 이게 안 오는 날이 고장 신호."""
    now = now or datetime.now(KST)
    last = max(filings, key=lambda f: f["acceptance"])
    unclean = sum(1 for e in events if e["flags"])
    return "\n".join([
        f"\U0001F4C5 13F 점검 {now.strftime('%Y-%m-%d')} (무음)",
        "",
        "\u2705 수집 정상 | 새 공시 없음",
        f"저장 공시 {len(filings)}건 | 이벤트 {len(events)}건",
        f"마지막 접수 {_kst(last['acceptance'])} KST (기준분기 {last['period']})",
        f"\U0001F6A8 의심 이벤트 {unclean}건은 신호에서 제외(누적)",
    ])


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


# 장애 알림은 상태가 바뀔 때만 보낸다: 성공이었다가 처음 실패하면 1회, 계속 실패하는 동안은 침묵, 다시 성공하면 복구 1회.
# 상태는 GitHub Actions의 같은 워크플로 직전 완료 실행 결과로 판단하므로 별도 저장소가 필요 없다(권한 actions: read).
def previous_conclusion(opener=urllib.request.urlopen, env=None):
    """같은 워크플로의 직전 완료 실행(취소와 건너뜀은 제외)이 success인지 failure인지. 알 수 없으면 None."""
    env = os.environ if env is None else env
    repo, token, ref, run_id = env.get("GITHUB_REPOSITORY", ""), env.get("GITHUB_TOKEN", ""), env.get("GITHUB_WORKFLOW_REF", ""), str(env.get("GITHUB_RUN_ID", ""))
    if not (repo and token and ref and run_id):
        return None
    wf = ref.split("@")[0].split("/.github/workflows/")[-1]
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/actions/workflows/{wf}/runs?status=completed&per_page=10",
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    try:
        with opener(req, timeout=30) as r:
            runs = json.loads(r.read().decode("utf-8")).get("workflow_runs", [])
    except Exception:
        return None
    for w in runs:                                   # 최신순
        if str(w.get("id")) != run_id and w.get("conclusion") in ("success", "failure"):
            return w["conclusion"]
    return None


def _marker(env):
    base = env.get("RUNNER_TEMP", "")
    return os.path.join(base, "tg_failure_sent_" + str(env.get("GITHUB_RUN_ID", ""))) if base else None


def notify_failure(detail, sender=None, opener=urllib.request.urlopen, env=None):
    """반환: sent, skip_repeat, skip_same_run 중 하나."""
    env, sender = (os.environ if env is None else env), sender or send
    mk = _marker(env)
    if mk and os.path.exists(mk):
        return "skip_same_run"                        # 같은 실행에서 실패 단계가 둘이어도 한 번만
    if previous_conclusion(opener, env) == "failure":
        return "skip_repeat"                          # 이미 실패를 알렸고 아직 복구 전
    sender(format_failure(detail))
    if mk:
        open(mk, "w").close()
    return "sent"


def notify_recovery(name, sender=None, opener=urllib.request.urlopen, env=None):
    """직전 실행이 실패였다가 이번에 성공했을 때만 복구를 1회 알린다."""
    env, sender = (os.environ if env is None else env), sender or send
    if previous_conclusion(opener, env) != "failure":
        return "skip"
    url = env.get("GITHUB_RUN_URL", "")
    sender(f"[Sonar] 복구됨: {name}\n{url}".strip(), silent=True)
    return "sent"


def list_chats():
    """봇이 최근 받은 채팅의 (id, 종류, 이름) 목록. 메시지 본문은 다루지 않는다."""
    seen = {}
    for u in _api("getUpdates", {}).get("result", []):
        m = u.get("message") or u.get("channel_post") or u.get("my_chat_member") or {}
        c = m.get("chat") or {}
        if c.get("id") is not None:
            seen[c["id"]] = (c.get("type"), c.get("title") or c.get("username") or "")
    return sorted((i, t, n) for i, (t, n) in seen.items())


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "chats":
        rows = list_chats()
        for i, t, n in rows:
            print("CHAT", i, t, n)
        if not rows:
            print("최근 업데이트 없음")
