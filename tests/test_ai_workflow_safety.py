import pathlib
import re

W = (pathlib.Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ai-exec.yml").read_text(encoding="utf-8")


def test_ai_exec_is_isolated_from_the_existing_engine():
    assert "group: moatradar-ai-exec" in W and "group: moatradar-collect" not in W      # 기존 엔진 실행 대기열을 막지 않는다
    adds = re.findall(r"git add (\S+)", W)
    assert adds == ["data/ai"]                                                           # data/paper는 절대 안 건드린다
    assert "data/paper" not in W.replace("data/paper는", "")
    assert "python -m pytest -q" in W and W.index("pytest") < W.index("moatradar aiexec")   # 테스트가 먼저
    assert "failure()" in W and "push-data.sh" in W


E = (pathlib.Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ai-evidence.yml").read_text(encoding="utf-8")


def test_evidence_workflow_is_manual_only_isolated_and_writes_only_data_ai():
    assert "schedule:" not in E and "cron:" not in E and "workflow_dispatch" in E                       # 정기 실행은 사용자 승인 후에만
    assert "group: moatradar-ai-evidence" in E and "moatradar-collect" not in E
    assert re.findall(r"git add (\S+)", E) == ["data/ai"]
    assert E.index("pytest") < E.index("moatradar aievidence")
    assert "DART_API_KEY: ${{ secrets.DART_API_KEY }}" in E and "echo" not in E.split("env:")[1].split("run:")[0]   # 키는 Secrets에서만


def test_exec_workflow_exports_ui_data_before_commit():
    assert W.index("moatradar aiexec") < W.index("moatradar aiexport") < W.index("git add data/ai")
