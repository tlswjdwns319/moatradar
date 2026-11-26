from pathlib import Path

import re


def _paper():
    return Path(".github/workflows/paper.yml").read_text(encoding="utf-8")


def _names(text):
    return re.findall(r"^      - name: (.+)$", text, flags=re.M)


def test_ledger_is_committed_before_evaluate_and_chart_steps():
    names = _names(_paper())
    first_commit = next(i for i, n in enumerate(names) if n.startswith("Commit trades first"))
    paper = next(i for i, n in enumerate(names) if n.startswith("Paper trade"))
    ev = next(i for i, n in enumerate(names) if n.startswith("Evaluate"))
    chart = next(i for i, n in enumerate(names) if n.startswith("Refresh chart"))
    assert paper < first_commit < ev < chart      # 평가나 차트가 실패해도 거래 장부는 이미 게시된 뒤다


def test_evaluate_and_chart_failures_do_not_skip_commit_but_still_notify():
    t = _paper()
    for step_id in ("evaluate", "chart"):
        block = t.split(f"id: {step_id}", 1)[1].split("- name:", 1)[0]
        assert "continue-on-error: true" in block
    notify = t.split("Notify failure", 1)[1]
    assert "steps.evaluate.outcome == 'failure'" in notify and "steps.chart.outcome == 'failure'" in notify
    assert t.count("git commit -m \"data: paper trading\"") == 2      # 거래 직후와 마지막(평가, 차트, 프로필 결과) 두 번


def test_notify_text_depends_on_first_save_outcome():
    t = _paper()
    assert "id: save_ledger" in t
    notify = t.split("Notify failure", 1)[1]
    assert "steps.save_ledger.outcome" in notify
    assert "거래 장부는 이미 저장됨" not in notify      # 저장 성공이 확인될 때만 이 취지로 알린다
    assert "저장됨. 평가나 차트 단계만 실패" in notify


def test_final_commit_skipped_unless_first_save_succeeded_and_discards_partials():
    t = _paper()
    final = t.split("Commit paper ledger", 1)[1].split("Notify failure", 1)[0]
    assert "steps.save_ledger.outcome == 'success'" in final
    assert "git checkout -- data/paper" in final and "git clean -fdq data/paper" in final
    assert final.index("git checkout -- data/paper") < final.index("git add data/paper")


def test_discard_snippet_removes_partial_outputs(tmp_path):
    import subprocess
    run = lambda *a: subprocess.run(a, cwd=tmp_path, check=True, capture_output=True, text=True)
    run("git", "init", "-q")
    run("git", "config", "user.email", "a@b.c"); run("git", "config", "user.name", "t")
    (tmp_path / "data/paper").mkdir(parents=True)
    (tmp_path / "data/paper/ledger.json").write_text("ok")
    run("git", "add", "."); run("git", "commit", "-qm", "saved")
    (tmp_path / "data/paper/ledger.json").write_text("partial")      # 평가 실패 중 반쯤 쓰인 파일
    (tmp_path / "data/paper/new.json").write_text("junk")
    run("git", "checkout", "--", "data/paper"); run("git", "clean", "-fdq", "data/paper")
    run("git", "add", "data/paper")
    assert run("git", "status", "--porcelain").stdout.strip() == ""
    assert (tmp_path / "data/paper/ledger.json").read_text() == "ok"
