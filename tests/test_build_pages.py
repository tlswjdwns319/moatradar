"""Cloudflare Pages 빌드 스크립트(scripts/build_pages.py) 계약 테스트. 네트워크 없이 임시 폴더에서만 돈다.
UI(docs/app.html)가 읽는 데이터 파일과 허용 목록이 어긋나면 여기서 실패한다: UI를 고치면서 새 데이터 파일을 읽게 했다면 같은 PR에서 ALLOWLIST와 CONTRACTS에 추가해야 한다."""
import importlib.util
import json
import re
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("build_pages", ROOT / "scripts" / "build_pages.py")
BP = importlib.util.module_from_spec(spec)
spec.loader.exec_module(BP)


def site(tmp_path):
    """저장소의 docs 정적 파일을 임시 산출물 폴더로 복사(데이터 폴더는 제외)."""
    out = tmp_path / "site"
    shutil.copytree(ROOT / "docs", out, ignore=shutil.ignore_patterns("data", "_redirects"))
    return out


def fake_src(tmp_path):
    """허용 목록 파일만 들어 있는 가짜 저장소 루트."""
    src = tmp_path / "src"
    for rel in BP.ALLOWLIST:
        dst = src / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, dst)
    return src


def test_real_repo_data_builds_exactly_the_allowlist_plus_build_info(tmp_path):
    out = site(tmp_path)
    info = BP.build(out, ROOT)
    files = {p.relative_to(out).as_posix() for p in (out / "data").rglob("*") if p.is_file()}
    assert files == set(BP.ALLOWLIST) | set(BP.GENERATED)
    assert set(info["files"]) == set(BP.ALLOWLIST)
    assert (out / "_redirects").read_text(encoding="utf-8") == "/ /app.html 200\n"
    for rel in BP.ALLOWLIST:
        json.loads((out / rel).read_text(encoding="utf-8"))
        assert info["files"][rel]["bytes"] == (ROOT / rel).stat().st_size
    assert BP.audit(out) == []


def test_redirects_never_rewrite_app_to_html_because_pages_clean_urls_make_it_loop(tmp_path):
    out = site(tmp_path)
    BP.build(out, ROOT)
    for line in (out / "_redirects").read_text(encoding="utf-8").splitlines():
        parts = line.split()
        assert not (parts[0].rstrip("/") == "/app" and parts[1].endswith(".html")), "2026-11-26 무한 루프 장애 재발 방지"
    (out / "_redirects").write_text("/app /app.html 200\n", encoding="utf-8")
    assert any("무한 루프" in e for e in BP.audit(out))


def test_missing_or_broken_data_fails_the_build_and_lists_every_problem(tmp_path):
    src = fake_src(tmp_path)
    (src / "data/ai/summary.json").unlink()
    (src / "data/paper/summary.json").write_text("<html>not json</html>", encoding="utf-8")
    bad = json.loads((ROOT / "data/paper/summary_buffett.json").read_text(encoding="utf-8"))
    bad["equity"] = "많음"
    (src / "data/paper/summary_buffett.json").write_text(json.dumps(bad), encoding="utf-8")
    out = site(tmp_path)
    with pytest.raises(BP.BuildError) as e:
        BP.build(out, src)
    msg = str(e.value)
    assert "파일 없음: data/ai/summary.json" in msg and "data/paper/summary.json: JSON 아님" in msg and "summary_buffett.json" in msg
    assert not (out / "data").exists()                                                       # 실패하면 아무것도 쓰지 않는다


def test_ai_contract_matches_what_the_app_requires():
    ok = {"accounts": {"gpt": {"equity_krw": 1, "cash_krw": 1, "return_pct": 0, "positions": []}}}
    assert BP._ai_summary(ok) is None
    assert BP._ai_summary({"accounts": []})                                                  # 목록이면 거부
    assert BP._ai_summary({"accounts": {"gpt": {"equity_krw": 1, "cash_krw": 1, "return_pct": 0, "positions": [{"ticker": "VOO", "market": "XX", "currency": "USD", "shares": 1, "avg_cost_krw": 1, "value_krw": 1}]}}})
    assert BP._community({"opinions": [], "analyses": [], "ratings": {}}) is None
    assert BP._community({"opinions": {}, "analyses": [], "ratings": {}})
    assert BP._versioned("symbols")({"version": 1, "symbols": {}}) is None and BP._versioned("symbols")({"version": 2, "symbols": {}})


def test_stale_files_in_the_output_data_folder_are_removed_and_audit_catches_strays(tmp_path):
    out = site(tmp_path)
    (out / "data" / "paper").mkdir(parents=True)
    (out / "data" / "paper" / "ledger.json").write_text("{}", encoding="utf-8")
    BP.build(out, ROOT)
    assert not (out / "data" / "paper" / "ledger.json").exists()
    (out / "data" / "ai").joinpath("AUTONOMY.json").write_text("{}", encoding="utf-8")
    assert any("AUTONOMY.json" in e for e in BP.audit(out))


def test_allowlist_can_never_contain_ledgers_evidence_keys_or_autonomy(monkeypatch):
    assert BP.check_policy() == []
    for bad in ("data/paper/ledger.json", "data/ai/ledgers/claude.json", "data/ai/evidence/x.json", "data/ai/AUTONOMY.json", "data/paper/replay_inputs/a.jsonl.gz", "data/paper/archive/x.json", "data/ai/screen/kr.json", "data/paper/api_key.json"):
        monkeypatch.setattr(BP, "ALLOWLIST", BP.ALLOWLIST + (bad,))
        assert any("금지 이름" in e for e in BP.check_policy()), bad
        monkeypatch.undo()


def test_every_data_file_the_ui_reads_is_in_the_allowlist():
    """UI가 문자열로 적어 둔 데이터 파일 이름(따옴표 안의 *.json)은 모두 허용 목록에 있어야 한다. 없으면 운영에서 JSON 대신 HTML이 와서 화면이 깨진다."""
    allowed = {Path(p).name for p in BP.ALLOWLIST}
    seen = {}
    for page in ("app.html", "index.html"):
        text = (ROOT / "docs" / page).read_text(encoding="utf-8")
        for m in re.finditer(r"""['"`]([A-Za-z0-9_\-./]*?([A-Za-z0-9_\-]+\.json))['"`]""", text):
            seen.setdefault(m.group(2), set()).add(page)
    assert seen, "UI에서 데이터 파일 참조를 하나도 못 찾음(정규식 점검 필요)"
    missing = {n: sorted(p) for n, p in seen.items() if n not in allowed}
    assert not missing, f"UI가 읽는 데이터 파일이 scripts/build_pages.py의 ALLOWLIST에 없음: {missing}. 새 파일이면 ALLOWLIST와 CONTRACTS에 추가하라."


def test_deploy_doc_states_the_single_cloudflare_command():
    doc = (ROOT / "docs" / "DEPLOY.md").read_text(encoding="utf-8")
    assert "python3 scripts/build_pages.py" in doc and "docs" in doc and "ALLOWLIST" in doc
