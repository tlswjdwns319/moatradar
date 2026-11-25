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
