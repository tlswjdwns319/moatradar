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
