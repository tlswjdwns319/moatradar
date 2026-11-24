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
