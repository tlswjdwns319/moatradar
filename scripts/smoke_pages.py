#!/usr/bin/env python3
"""배포 후 점검(smoke test). 표준 라이브러리만 쓴다.
- gate 모드(로그인 정보 없이): 보호가 켜져 있는지만 본다. 인증 없는 요청이 데이터와 앱에서 모두 Access 로그인으로 넘어가야 한다. 200이 오면 보호가 꺼진 것이므로 실패.
- auth 모드(Access 서비스 토큰을 환경변수 CF_ACCESS_CLIENT_ID, CF_ACCESS_CLIENT_SECRET로 줄 때만): 허용 목록 파일이 JSON 계약대로 오는지, 금지 파일이 배포에 없는지, 앱이 열리는지, build.json의 커밋이 기대한 커밋인지 본다.
토큰 값은 출력하지 않는다. 사용: python3 scripts/smoke_pages.py --base https://moatradar.pages.dev [--mode auto|gate|auth] [--commit SHA]"""
import argparse
import importlib.util
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("build_pages", HERE / "build_pages.py")
BP = importlib.util.module_from_spec(spec)
spec.loader.exec_module(BP)

GATE_PATHS = ("/data/ai/summary.json", "/data/paper/summary.json", "/app")
MUST_NOT_EXIST = ("/data/paper/ledger.json", "/data/paper/ledger_buffett.json", "/data/ai/ledgers/claude.json", "/data/ai/ledgers/gpt.json", "/data/ai/evidence/", "/data/ai/screen/kr_candidates.json", "/ai/AUTONOMY.json")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def http_get(url, headers=None, timeout=20):
    """리다이렉트를 따라가지 않고 (상태, 헤더, 본문)을 돌려준다. 네트워크 오류는 (0, {}, b"")."""
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read() if e.fp else b""
    except (urllib.error.URLError, OSError):
        return 0, {}, b""


def check_gate(base, fetch=http_get):
    errs = []
    for p in GATE_PATHS:
        st, h, _ = fetch(base + p)
        loc = h.get("location", "")
        if st in (301, 302, 303, 307, 308):
            if "cloudflareaccess.com" not in loc:
                errs.append(f"{p}: 로그인이 아닌 곳으로 리다이렉트({st})")
        elif st in (401, 403):
            pass
        elif st == 0:
            errs.append(f"{p}: 연결 실패")
        else:
            errs.append(f"{p}: 인증 없이 {st} 응답(Access 보호가 꺼졌을 수 있음)")
    return errs


def check_auth(base, headers, expect_commit=None, fetch=http_get):
    errs = []
    for rel in BP.ALLOWLIST:
        st, h, body = fetch(f"{base}/{rel}", headers)
        if st != 200 or "json" not in h.get("content-type", ""):
            errs.append(f"{rel}: 상태 {st} 형식 {h.get('content-type', '-')}")
            continue
        why = BP.validate_bytes(rel, body)
        if why:
            errs.append(f"{rel}: {why}")
    for p in MUST_NOT_EXIST:
        st, h, body = fetch(base + p, headers)
        if st == 200 and "json" in h.get("content-type", ""):
            errs.append(f"{p}: 배포에 있으면 안 되는 파일이 JSON으로 서빙됨")
    st, h, body = fetch(base + "/app", headers)
    if st != 200 or b"Sonar" not in body:
        errs.append(f"/app: 상태 {st}, 앱 화면이 아님")
    st, h, body = fetch(f"{base}/data/build.json", headers)
    if st != 200:
        errs.append(f"build.json: 상태 {st}")
    else:
        try:
            info = json.loads(body)
            if expect_commit and info.get("commit") != expect_commit:
                errs.append(f"배포 커밋 불일치: 배포 {str(info.get('commit'))[:7]} 기대 {expect_commit[:7]}")
        except ValueError:
            errs.append("build.json이 JSON이 아님")
    return errs


def run(base, mode, commit, env, fetch=http_get, attempts=3, wait=8):
    cid, sec = env.get("CF_ACCESS_CLIENT_ID"), env.get("CF_ACCESS_CLIENT_SECRET")
    use_auth = mode == "auth" or (mode == "auto" and cid and sec)
    if mode == "auth" and not (cid and sec):
        return ["auth 모드인데 CF_ACCESS_CLIENT_ID, CF_ACCESS_CLIENT_SECRET이 없음"], "auth"
    errs = []
    for n in range(attempts):                                    # 배포 직후 전파 지연을 고려해 몇 번 다시 본다
        errs = check_gate(base, fetch)
        if use_auth:
            errs += check_auth(base, {"CF-Access-Client-Id": cid, "CF-Access-Client-Secret": sec}, commit, fetch)
        if not errs:
            break
        if n < attempts - 1:
            time.sleep(wait)
    return errs, "auth" if use_auth else "gate"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="https://moatradar.pages.dev")
    ap.add_argument("--mode", choices=("auto", "gate", "auth"), default="auto")
    ap.add_argument("--commit", default=None)
    a = ap.parse_args(argv)
    errs, used = run(a.base.rstrip("/"), a.mode, a.commit, os.environ)
    if errs:
        print(f"smoke 실패({used} 모드):\n" + "\n".join("  " + e for e in errs), file=sys.stderr)
        return 1
    print(f"smoke 통과({used} 모드)" + ("" if used == "auth" else ": 보호 상태만 확인함. 로그인 후 데이터 검증은 서비스 토큰이 있어야 가능"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
