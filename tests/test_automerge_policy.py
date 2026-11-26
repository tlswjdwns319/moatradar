import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("automerge_policy", Path(__file__).resolve().parents[1] / ".github" / "scripts" / "automerge_policy.py")
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)


def test_gpt_ui_only_merges_and_mixed_does_not():
    assert M.decide("codex/ui-x", ["docs/app.html"])[0] is True
    assert M.decide("codex/ui-x", ["docs/app.html", "moatradar/paper.py"])[0] is False


def test_claude_needs_bugfix_marker_and_test():
    assert M.decide("claude/fix", ["moatradar/paper.py", "tests/test_core.py"], "[BUGFIX] 증상")[0] is True
    assert M.decide("claude/fix", ["moatradar/paper.py", "tests/test_core.py"], "규칙 개선")[0] is False
    assert M.decide("claude/fix", ["moatradar/paper.py"], "[BUGFIX]")[0] is False


def test_frozen_workflow_and_data_changes_never_merge():
    for f in ("tests/test_frozen.py", "docs/FREEZE.md", ".github/workflows/paper.yml", "data/paper/ledger.json"):
        assert M.decide("claude/fix", [f, "tests/test_core.py"], "[BUGFIX]")[0] is False
        assert M.decide("codex/ui", [f])[0] is False
    assert M.decide("feature/x", ["docs/app.html"])[0] is False


def test_comment_only_prs_auto_merge_but_nothing_else_slips_in():
    c = "ai/community/opinions/free-claude-20261126-1.json"
    assert M.decide("claude/free-comments", [c])[0] is True
    assert M.decide("codex/comment", [c, "ai/community/opinions/x.json"])[0] is True
    assert M.decide("claude/free-comments", [c, "ai/analysis/claude/a.json"])[0] is False     # 분석이 섞이면 사용자 승인
    assert M.decide("claude/free-comments", [c, "ai/AUTONOMY.json"])[0] is False
    assert M.decide("claude/free-comments", ["ai/community/opinions/sub/dir/x.json"])[0] is False
    assert M.decide("claude/free-comments", ["ai/community/opinions/x.txt"])[0] is False
    assert M.decide("claude/free-comments", ["ai/community/opinions/../../AUTONOMY.json"])[0] is False
    assert M.decide("feature/x", [c])[0] is False                                             # 허용된 브랜치만
    assert M.decide("claude/free-comments", [c, ".github/workflows/x.yml"])[0] is False


def test_live_export_workflow_only_reads_community_and_writes_data_ai():
    t = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ai-community-live.yml").read_text(encoding="utf-8")
    assert 'paths:\n      - "ai/community/**"\n      - "ai/chat/**"' in t and "aiexec" not in t and "aidecide" not in t
    assert "git add data/ai" in t and "moatradar-ai-exec" in t
