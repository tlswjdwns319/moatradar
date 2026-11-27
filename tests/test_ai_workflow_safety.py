import pathlib
import re

W = (pathlib.Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ai-exec.yml").read_text(encoding="utf-8")


def test_ai_exec_is_isolated_from_the_existing_engine():
    assert "group: moatradar-ai-exec" in W and "group: moatradar-collect" not in W      # 기존 엔진 실행 대기열을 막지 않는다
    adds = re.findall(r"git add (\S+)", W)
    assert adds == ["data/ai", "data/ai", "data/ai"]                                                           # data/paper는 절대 안 건드린다
    assert "data/paper" not in W.replace("data/paper는", "")
    assert "python -m pytest -q" in W and W.index("pytest") < W.index("moatradar aiexec")   # 테스트가 먼저
    assert "failure()" in W and "push-data.sh" in W


E = (pathlib.Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ai-evidence.yml").read_text(encoding="utf-8")


def test_evidence_workflow_is_manual_only_isolated_and_writes_only_data_ai():
    assert E.count("cron:") == 1 and 'cron: "30 7 * * 1-5"' in E and "workflow_dispatch" in E and "사용자 승인" in E     # 2026-11-26 사용자 승인된 평일 1회 정기 실행만 허용
    assert "group: moatradar-ai-evidence" in E and "moatradar-collect" not in E
    assert re.findall(r"git add (\S+)", E) == ["data/ai"]
    assert E.index("pytest") < E.index("moatradar aievidence")
    assert "SEC_USER_AGENT: ${{ secrets.SEC_USER_AGENT }}" in E and "DART_API_KEY: ${{ secrets.DART_API_KEY }}" in E and "echo" not in E.split("env:")[1].split("run:")[0]   # 키는 Secrets에서만


def test_export_runs_after_ledger_commit_and_cannot_block_it():
    commit_ledgers = W.index('git commit -m "data: ai accounts"')
    export = W.index("moatradar aiexport")
    assert W.index("moatradar aiexec") < commit_ledgers < export                       # 장부 커밋과 푸시가 먼저
    block = W[W.index("name: Export community"):W.index("name: Notify export failure")]
    assert "continue-on-error: true" in block and "id: export" in block                 # 내보내기 실패가 장부 단계를 막지 않는다
    assert "steps.export.outcome == 'failure'" in W                                      # 실패는 조용히 넘기지 않고 알린다


def test_decide_step_runs_before_exec_cannot_block_it_and_costs_nothing():
    w = open(".github/workflows/ai-exec.yml", encoding="utf-8").read()
    i, j = w.index("python -m moatradar aidecide"), w.index("python -m moatradar aiexec")
    assert i < j
    step = w[w.rindex("- name:", 0, i):i]
    assert "continue-on-error: true" in step                                            # 결정 생성이 실패해도 기존 체결은 돈다
    assert "secrets." not in w[w.rindex("- name:", 0, i):j] and "API_KEY" not in w      # 유료 키를 쓰지 않는다


def test_krscreen_workflow_is_manual_only_and_writes_only_screen():
    k = (pathlib.Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ai-krscreen.yml").read_text(encoding="utf-8")
    assert "schedule:" not in k and "cron:" not in k and "workflow_dispatch" in k
    assert "group: moatradar-ai-krscreen" in k and "moatradar-collect" not in k
    assert "git add data/ai/screen" in k and "git add data/paper" not in k and "ledgers" not in k
    assert "AUTONOMY" not in k and "aiexec" not in k and "aidecide" not in k            # 거래 경로와 완전히 분리


def test_krverify_workflow_is_manual_only_and_writes_only_screen():
    k = (pathlib.Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ai-krverify.yml").read_text(encoding="utf-8")
    assert "schedule:" not in k and "cron:" not in k and "workflow_dispatch" in k and "aikrverify" in k
    assert "group: moatradar-ai-krverify" in k and "git add data/ai/screen" in k and "ledgers" not in k
    assert "AUTONOMY" not in k and "aiexec" not in k and "aidecide" not in k


def test_intraday_trigger_workflow_is_scoped():
    t = open(".github/workflows/ai-trigger.yml", encoding="utf-8").read()
    assert t.count("cron:") == 2 and 'cron: "*/15 0-6 * * 1-5"' in t and 'cron: "*/15 13-21 * * 1-5"' in t
    assert "python -m moatradar aitrigger" in t and "git add data/ai" in t and "git add ." not in t and "git add -A" not in t
    assert "moatradar-ai-exec" in t and "cancel-in-progress: false" in t
    import re as _re
    # 시세만 읽으므로 거래, 서명 관련 비밀은 없어야 한다. 텔레그램 알림용 두 개만 허용
    assert set(_re.findall(r"secrets\.([A-Z0-9_]+)", t)) <= {"MOATRADAR_TG_TOKEN", "MOATRADAR_TG_CHAT_ID", "MOATRADAR_TG_ALERT_CHAT_ID"}


def test_every_pip_cache_workflow_names_an_existing_dependency_file():
    # ai-trigger가 cache: pip만 쓰고 requirements.txt가 없어 setup-python 단계에서 연속 실패했다(2026-11-27)
    root = pathlib.Path(__file__).resolve().parents[1]
    for wf in (root / ".github" / "workflows").glob("*.y*ml"):
        text = wf.read_text(encoding="utf-8")
        if re.search(r"^\s*cache:\s*pip\s*$", text, re.M):
            m = re.search(r"cache-dependency-path:\s*(\S+)", text)
            assert m, f"{wf.name}: cache: pip 인데 cache-dependency-path 없음"
            assert (root / m.group(1)).is_file(), f"{wf.name}: {m.group(1)} 없음"
