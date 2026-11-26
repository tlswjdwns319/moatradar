"""배포 후 점검(scripts/smoke_pages.py)과 감시 워크플로(pages-watch) 테스트. 네트워크 없이 가짜 fetch로만 돈다."""
import importlib.util
import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("smoke_pages", ROOT / "scripts" / "smoke_pages.py")
SP = importlib.util.module_from_spec(spec)
spec.loader.exec_module(SP)
BP = SP.BP
BASE = "https://example.test"
ACCESS = "https://moatradar-pages.cloudflareaccess.com/cdn-cgi/access/login/x"


def gated(url, headers=None):
    return 302, {"location": ACCESS}, b""


def real_site(commit="abc"):
    """인증된 상태에서 보이는 배포를 흉내낸다: 허용 목록은 JSON, 나머지 경로는 앱 HTML 대체 응답(Pages 기본 동작)."""
    def fetch(url, headers=None):
        p = url[len(BASE):]
        if headers is None or "CF-Access-Client-Id" not in headers:
            return gated(url)
        rel = p.lstrip("/")
        if rel in BP.ALLOWLIST:
            return 200, {"content-type": "application/json"}, (ROOT / rel).read_bytes()
        if rel == "data/build.json":
            return 200, {"content-type": "application/json"}, json.dumps({"commit": commit}).encode()
        if p == "/app":
            return 200, {"content-type": "text/html"}, b"<title>Sonar v13</title>"
        return 200, {"content-type": "text/html"}, b"<title>Sonar v13</title>"
    return fetch


def test_gate_passes_when_everything_redirects_to_access_and_fails_when_open():
    assert SP.check_gate(BASE, gated) == []
    assert SP.check_gate(BASE, lambda u, h=None: (403, {}, b"")) == []
    open_site = lambda u, h=None: (200, {"content-type": "application/json"}, b"{}")
    errs = SP.check_gate(BASE, open_site)
    assert len(errs) == 3 and all("보호가 꺼졌을 수" in e for e in errs)
    assert SP.check_gate(BASE, lambda u, h=None: (302, {"location": "https://evil.test/"}, b""))
    assert SP.check_gate(BASE, lambda u, h=None: (0, {}, b""))


def test_auth_mode_validates_contract_forbidden_files_app_and_commit():
    h = {"CF-Access-Client-Id": "id", "CF-Access-Client-Secret": "sec"}
    assert SP.check_auth(BASE, h, "abc", real_site("abc")) == []
    assert any("커밋 불일치" in e for e in SP.check_auth(BASE, h, "abc", real_site("zzz")))

    def leaky(url, headers=None):
        if url.endswith("/data/paper/ledger.json"):
            return 200, {"content-type": "application/json"}, b"{}"
        return real_site("abc")(url, headers)
    assert any("ledger.json" in e for e in SP.check_auth(BASE, h, "abc", leaky))

    def html_instead_of_json(url, headers=None):
        if url.endswith("/data/ai/summary.json"):
            return 200, {"content-type": "text/html"}, b"<html>"
        return real_site("abc")(url, headers)
    assert any("data/ai/summary.json" in e for e in SP.check_auth(BASE, h, "abc", html_instead_of_json))   # 2026-11-26 증상(JSON 대신 HTML)을 잡는다


def test_run_chooses_modes_without_leaking_tokens(capsys):
    errs, used = SP.run(BASE, "auto", None, {}, gated, attempts=1)
    assert errs == [] and used == "gate"
    errs, used = SP.run(BASE, "auth", None, {}, gated, attempts=1)
    assert used == "auth" and errs and "CF_ACCESS_CLIENT_ID" in errs[0]
    env = {"CF_ACCESS_CLIENT_ID": "SECRET-ID-123", "CF_ACCESS_CLIENT_SECRET": "SECRET-VALUE-456"}
    seen = []

    def spy(url, headers=None):
        seen.append(headers)
        return real_site("abc")(url, headers) if headers else gated(url)
    errs, used = SP.run(BASE, "auto", "abc", env, spy, attempts=1)
    assert used == "auth" and errs == []
    assert "SECRET" not in capsys.readouterr().out and "SECRET" not in " ".join(errs)


def test_pages_watch_workflow_is_main_only_read_only_and_never_prints_secrets():
    text = (ROOT / ".github/workflows/pages-watch.yml").read_text(encoding="utf-8")
    assert re.search(r"on:\s*\n\s+check_run:\s*\n\s+types: \[completed\]", text)
    assert re.search(r"permissions:\s*\n\s+contents: read", text) and "write" not in text.split("jobs:")[0]
    cond = re.search(r"if: (.+)", text).group(1)
    assert "head_branch == 'main'" in cond and "Cloudflare Pages" in cond
    assert "pull_request_target" not in text and "workflow_dispatch" not in text
    assert set(re.findall(r"secrets\.([A-Z_]+)", text)) <= {"MOATRADAR_TG_TOKEN", "MOATRADAR_TG_CHAT_ID", "CF_ACCESS_CLIENT_ID", "CF_ACCESS_CLIENT_SECRET"}
    for line in text.splitlines():
        if re.search(r"\becho\b|\bprintenv\b|\benv\b\s*$|\bset -x\b", line):
            assert not re.search(r"TOKEN|SECRET|CLIENT_ID|CLIENT_SECRET", line.split("#")[0]), line       # 시크릿을 출력하는 줄이 없다
