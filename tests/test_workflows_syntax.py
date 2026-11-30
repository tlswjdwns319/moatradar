"""모든 워크플로가 YAML로 파싱되고, 각 run 블록이 bash -n을 통과하는지 정적으로 본다.
ai-trigger.yml이 잘린 shell 블록 때문에 jobs=[]로 깨졌던 회귀(2026-11-27)를 막는다."""
import pathlib
import subprocess
import tempfile

import pytest
import yaml

WF = sorted((pathlib.Path(__file__).resolve().parents[1] / ".github" / "workflows").glob("*.yml"))


@pytest.mark.parametrize("path", WF, ids=lambda p: p.name)
def test_workflow_parses_and_runs_are_valid_bash(path):
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    jobs = doc.get("jobs")
    assert isinstance(jobs, dict) and jobs, f"{path.name}: jobs가 비어 있다"
    for jname, job in jobs.items():
        for step in job.get("steps", []) or []:
            run = step.get("run")
            if not run:
                continue
            with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
                f.write(run)
                tmp = f.name
            r = subprocess.run(["bash", "-n", tmp], capture_output=True, text=True)
            assert r.returncode == 0, f"{path.name}:{jname}:{step.get('name')}: {r.stderr}"


def test_automerge_refuses_forks_and_unknown_authors():
    """저장소 공개 대비(2026-11-30): 포크 PR이나 허용 목록 밖 작성자는 브랜치 이름이 codex/여도 자동 병합하지 않는다."""
    t = open(".github/workflows/automerge.yml", encoding="utf-8").read()
    assert '.head.repo.full_name' in t and '"$head_repo" = "$R"' in t
    assert "tlswjdwns319|wjdwnsl319|moatradar-bot" in t and "허용되지 않은 작성자" in t
