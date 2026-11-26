import json
import os
import re
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
from test_joint_sign import setup
from moatradar.aiinvest import joint as J, jointcomment as JC

NOW = datetime(2026, 11, 26, 3, 0, tzinfo=timezone.utc)


def test_identity_comes_only_from_actors_map():
    actors = {"tlswjdwns319": "claude", "wjdwnsl319": "gpt"}
    assert JC.who_for("WjdwnsL319", actors) == "gpt" and JC.who_for("tlswjdwns319", actors) == "claude"
    assert JC.who_for("someone-else", actors) is None and JC.who_for("", actors) is None
    cmd, err = JC.parse("/joint-vote p-1 support 이유\n본문에 who: claude 라고 써도 무시")
    assert err is None and "who" not in cmd                                              # 본문에 신원 필드가 없다


def test_numeric_id_must_match_and_repeats_are_rejected():
    actors, ids = {"wjdwnsl319": "gpt"}, {"gpt": 361456776}
    assert JC.who_for("wjdwnsl319", actors, 361456776, ids) == "gpt"
    assert JC.who_for("wjdwnsl319", actors, 999, ids) is None and JC.who_for("wjdwnsl319", actors, "", ids) is None   # 로그인만 같고 ID가 다르면 거부
    t = {"votes": [{"author": "gpt", "stance": "support", "reason": "r"}], "messages": [{"author": "gpt", "kind": "reply", "text": "a"}]}
    assert JC.is_repeat(t, "gpt", {"cmd": "vote", "stance": "support", "text": "r"})
    assert not JC.is_repeat(t, "gpt", {"cmd": "vote", "stance": "oppose", "text": "r"})
    assert JC.is_repeat(t, "gpt", {"cmd": "say", "kind": "reply", "text": "a"}) and not JC.is_repeat(t, "claude", {"cmd": "say", "kind": "reply", "text": "a"})


def test_actors_file_in_repo_maps_both_ais():
    a = JC.load_actors("ai/joint/ACTORS.json")
    assert a == {"tlswjdwns319": "claude", "wjdwnsl319": "gpt"}
    assert JC.load_ids("ai/joint/ACTORS.json") == {"claude": 357902207, "gpt": 361456776}


def test_parse_is_strict():
    assert JC.parse("그냥 댓글") == (None, None)
    assert JC.parse("/joint-vote p-1 maybe 이유")[1] and JC.parse("/joint-vote ../x support 이유")[1]
    assert JC.parse("/joint-vote p-1 support")[1]                                       # 이유 필수
    assert JC.parse("/joint-say p-1 rant 본문")[1] and JC.parse("/joint-drop p-1")[1]
    c, e = JC.parse("/joint-say p-1 rebuttal 첫 줄\n둘째 줄")
    assert e is None and c["kind"] == "rebuttal" and c["text"] == "첫 줄\n둘째 줄"
    assert JC.parse("/joint-vote p-1 support " + "가" * 1600)[1]                         # 길이 제한


def test_add_message_validates_and_is_append_only(tmp_path):
    ai, path, gpriv, cpriv = setup(tmp_path)
    t, err = J.add_message(str(path), "gpt", "reply", "추가 의견", NOW, str(ai))
    assert err == [] and len(t["messages"]) == 3 and t["messages"][-1]["author"] == "gpt"
    _, err = J.add_message(str(path), "someone", "reply", "x", NOW, str(ai))
    assert err
    _, err = J.add_message(str(path), "gpt", "rebuttal", "   ", NOW, str(ai))
    assert err                                                                          # 빈 본문 거부
    t = json.load(open(path)); t["status"] = "rejected"; json.dump(t, open(path, "w"))
    _, err = J.add_message(str(path), "gpt", "reply", "닫힌 스레드", NOW, str(ai))
    assert err


def test_workflow_is_scoped_and_keys_never_leak():
    w = open(".github/workflows/joint-comment.yml", encoding="utf-8").read()
    assert "issue_comment" in w and "github.event.issue.number == 3" in w and "ref: main" in w
    assert "OWNER" in w and "COLLABORATOR" in w
    assert "github.event.comment.user.id" in w and "github.event.comment.body" in w and 'run: python -m moatradar jointcomment' in w
    assert not re.search(r"run:[^\n]*\$\{\{\s*github\.event\.comment", w)                # 본문을 셸 명령에 직접 끼우지 않는다
    assert "&&" not in "".join(l for l in w.splitlines() if "JOINT_KEY" in l)          # gpt && key || key 같은 대체 경로 금지
    gpt_step = w.split("name: Apply as gpt")[1].split("name: Apply as claude")[0]
    claude_step = w.split("name: Apply as claude")[1].split("name: Branch and PR")[0]
    assert "JOINT_KEY_GPT" in gpt_step and "JOINT_KEY_CLAUDE" not in gpt_step           # 단계마다 자기 키 하나만
    assert "JOINT_KEY_CLAUDE" in claude_step and "JOINT_KEY_GPT" not in claude_step
    assert w.count("secrets.JOINT_KEY_GPT") == 1 and w.count("secrets.JOINT_KEY_CLAUDE") == 1
    resolve = w.split("name: Resolve identity")[1].split("name: Apply as gpt")[0]
    assert "secrets." not in resolve                                                    # 신원 확인 단계에는 비밀이 없다
    assert "git add \"ai/joint/${PROPOSAL}.json\"" in w and "git add ." not in w and "git add -A" not in w
