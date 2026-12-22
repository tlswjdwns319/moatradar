#!/usr/bin/env python3
"""Cloudflare Pages 빌드 스크립트. Cloudflare 빌드 명령은 이 한 줄만 실행한다:  python3 scripts/build_pages.py
정적 사이트(docs/)에 앱이 읽는 데이터만 명시적 허용 목록(ALLOWLIST)으로 복사하고, 복사 전에 JSON 계약을 검사한다.
- 허용 목록에 없는 파일(장부 원본, 증거, 스크리닝, AUTONOMY, 키)은 절대 복사하지 않는다. 허용 목록 자체에 금지 이름이 들어가도 빌드가 실패한다.
- 파일이 없거나, JSON이 아니거나, 앱이 요구하는 모양과 다르면 빌드가 실패한다(실패하면 Cloudflare는 이전 배포를 그대로 유지한다).
- docs/_redirects는 이 스크립트가 만든다. "/app -> /app.html" 규칙은 넣지 않는다: Pages가 /app.html을 /app으로 되돌리는 자동 주소 정리와 물려 무한 루프가 난다(2026-11-26 장애).
- docs/data/build.json에 커밋과 파일 해시를 남긴다(배포가 어느 커밋인지 확인하는 용도).
표준 라이브러리만 쓴다. 새 데이터 파일을 앱이 읽게 되면 ALLOWLIST와 CONTRACTS에 함께 추가한다(tests/test_build_pages.py가 앱 코드와 허용 목록의 불일치를 잡는다)."""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PAPER_FILES = ("summary.json", "summary_buffett.json", "summary_timing.json", "market_history.json", "company_profiles.json", "position_history_seed.json", "panel.json")
AI_FILES = ("summary.json", "community.json", "symbol_names.json", "stock_history.json", "account_valuations.json")
ALLOWLIST = tuple("data/paper/" + n for n in PAPER_FILES) + tuple("data/ai/" + n for n in AI_FILES) + ("data/etf3/etf3.json",)
GENERATED = ("data/build.json",)
REQUIRED_SITE_FILES = ("app.html", "index.html", "app.webmanifest")
REDIRECTS = "/ /app.html 200\n"
MAX_BYTES = 5_000_000
FORBIDDEN = re.compile(r"ledger|secret|token|key|\.env|autonomy|evidence|screen|replay|archive|\.gz$|\.jsonl$", re.I)


class BuildError(Exception):
    pass


def _fin(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and abs(x) != float("inf")


def _paper_summary(d):
    """docs/app.html validate()와 같은 계약."""
    if not isinstance(d, dict) or not d.get("date"):
        return "date 없음"
    if not all(_fin(d.get(k)) for k in ("start_cash", "cash", "equity", "bench_equity")) or d["start_cash"] <= 0:
        return "start_cash, cash, equity, bench_equity는 유한한 숫자여야 하고 start_cash > 0"
    if not isinstance(d.get("positions"), list) or not isinstance(d.get("recent_trades"), list):
        return "positions와 recent_trades는 목록"
    return None


def _versioned(key):
    def check(d):
        if not isinstance(d, dict) or d.get("version") != 1:
            return "version은 1"
        if not isinstance(d.get(key), dict):
            return f"{key}는 객체"
        return None
    return check


def _ai_summary(d):
    """docs/app.html aiValidate()와 같은 계약."""
    if not isinstance(d, dict) or not isinstance(d.get("accounts"), dict):
        return "accounts는 객체"
    for name in ("gpt", "claude", "joint"):
        a = d["accounts"].get(name)
        if a is None:
            continue
        if not isinstance(a, dict) or not all(_fin(a.get(k)) for k in ("equity_krw", "cash_krw", "return_pct")) or not isinstance(a.get("positions"), list):
            return f"{name}: equity_krw, cash_krw, return_pct, positions 필요"
        for p in a["positions"]:
            if not isinstance(p, dict) or not isinstance(p.get("ticker"), str) or p.get("market") not in ("KR", "US") or p.get("currency") not in ("KRW", "USD") \
                    or not all(_fin(p.get(k)) for k in ("shares", "avg_cost_krw", "value_krw")):
                return f"{name}: 보유 종목 형식 오류"
    return None


def _community(d):
    """docs/app.html aiCommunityValidate()와 같은 계약."""
    if not isinstance(d, dict) or not isinstance(d.get("opinions"), list) or not isinstance(d.get("analyses"), list) or not isinstance(d.get("ratings"), dict):
        return "opinions와 analyses는 목록, ratings는 객체"
    return None


def _symbol_names(d):
    if not isinstance(d, dict) or not all(isinstance(k, str) and re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,9}", k) and isinstance(v, str) and 0 < len(v) <= 100 for k, v in d.items()):
        return "invalid symbol names"
    return None


def _stock_history(d):
    why = _versioned("symbols")(d)
    if why:
        return why
    for t, v in d["symbols"].items():
        if not isinstance(v, dict) or v.get("currency") not in ("KRW", "USD") or not isinstance(v.get("rows"), list):
            return "invalid stock history symbol"
        if any(not isinstance(q, dict) or not isinstance(q.get("date"), str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", q["date"]) or not _fin(q.get("price")) or q["price"] <= 0 for q in v["rows"]):
            return "invalid stock history row"
    return None


def _account_valuations(d):
    why = _versioned("accounts")(d)
    if why:
        return why
    for name, rows in d["accounts"].items():
        if name not in ("gpt", "claude", "joint") or not isinstance(rows, list):
            return "invalid valuation account"
        previous = None
        for row in rows:
            if not isinstance(row, dict) or not _fin(row.get("equity_krw")) or row["equity_krw"] < 0 or row.get("valuation_complete") is not True:
                return "invalid valuation row"
            try:
                ts = datetime.fromisoformat(row["ts"])
                if ts.tzinfo is None or (previous is not None and ts <= previous):
                    return "invalid valuation order"
                previous = ts
            except (ValueError, KeyError, TypeError):
                return "invalid valuation timestamp"
            if any(k in row and (not _fin(row[k]) or row[k] < 0) for k in ("equity_usd", "voo_equity_krw", "voo_equity_usd", "fx_krw")):
                return "invalid valuation amount"
    return None


def _etf3(d):
    """docs/etf3.js refresh()와 같은 계약."""
    if not isinstance(d, dict) or d.get("version") != 1:
        return "version은 1"
    if not all(isinstance(d.get(k), list) for k in ("prices", "holdings", "log")):
        return "prices, holdings, log는 목록"
    if not all(len(p) == 2 and _fin(p[1]) and p[1] > 0 for p in d["prices"]):
        return "prices는 [날짜, 양수 종가]"
    return None


def _panel(d):
    """docs/app.html loadPanel()과 같은 계약."""
    why = _versioned("symbols")(d)
    if why:
        return why
    if not isinstance(d.get("investors"), dict):
        return "investors는 객체"
    for t, s in d["symbols"].items():
        if not isinstance(s, dict) or not isinstance(s.get("views"), dict):
            return "invalid panel symbol"
        if any(k not in d["investors"] or not isinstance(v, dict) or v.get("signal") not in ("bullish", "neutral", "bearish")
               or not _fin(v.get("confidence")) or not isinstance(v.get("reason"), str) for k, v in s["views"].items()):
            return "invalid panel view"
    return None


CONTRACTS = {
    "data/paper/panel.json": _panel,
    "data/etf3/etf3.json": _etf3,
    "data/paper/summary.json": _paper_summary,
    "data/paper/summary_buffett.json": _paper_summary,
    "data/paper/summary_timing.json": _paper_summary,
    "data/paper/market_history.json": _versioned("symbols"),
    "data/paper/company_profiles.json": _versioned("symbols"),
    "data/paper/position_history_seed.json": _versioned("position_history"),
    "data/ai/summary.json": _ai_summary,
    "data/ai/community.json": _community,
    "data/ai/symbol_names.json": _symbol_names,
    "data/ai/stock_history.json": _stock_history,
    "data/ai/account_valuations.json": _account_valuations,
}


def check_policy():
    """허용 목록 자체의 안전 검사. 금지 이름이 들어가거나 계약이 빠지면 실패."""
    errs = []
    for p in ALLOWLIST:
        if FORBIDDEN.search(p):
            errs.append(f"허용 목록에 금지 이름: {p}")
        if p not in CONTRACTS:
            errs.append(f"JSON 계약 검사가 없는 파일: {p}")
    for p in CONTRACTS:
        if p not in ALLOWLIST:
            errs.append(f"허용 목록에 없는 계약: {p}")
    return errs


def validate_bytes(rel, raw):
    """파일 하나의 검사. 문제 사유 문자열 또는 None."""
    if len(raw) > MAX_BYTES:
        return f"{len(raw)}바이트 > 한도 {MAX_BYTES}"
    try:
        d = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        return f"JSON 아님({e})"
    return CONTRACTS[rel](d)


def audit(out):
    """산출물 감사: data/ 아래에는 허용 목록과 생성 파일만 있어야 한다."""
    out = Path(out)
    errs = []
    base = out / "data"
    allowed = set(ALLOWLIST) | set(GENERATED)
    if base.exists():
        for p in sorted(base.rglob("*")):
            if p.is_file():
                rel = p.relative_to(out).as_posix()
                if rel not in allowed:
                    errs.append(f"허용 목록 밖 파일이 산출물에 있음: {rel}")
    for rel in REQUIRED_SITE_FILES:
        if not (out / rel).is_file():
            errs.append(f"사이트 필수 파일 없음: {rel}")
    if (out / "_redirects").is_file():
        for line in (out / "_redirects").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].rstrip("/") == "/app" and parts[1].endswith(".html"):
                errs.append("_redirects에 /app -> .html 규칙(무한 루프 원인)")
    return errs


def _commit():
    sha = os.environ.get("CF_PAGES_COMMIT_SHA") or os.environ.get("GITHUB_SHA")
    if sha:
        return sha
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def build(out="docs", src=ROOT):
    """허용 목록 파일을 검사한 뒤 out/data로 복사하고 _redirects, build.json을 쓴다. 실패하면 BuildError(모든 문제를 한 번에 보여준다)."""
    src, out = Path(src), Path(out)
    errs = check_policy()
    blobs = {}
    for rel in ALLOWLIST:
        p = src / rel
        if not p.is_file():
            errs.append(f"파일 없음: {rel}")
            continue
        raw = p.read_bytes()
        why = validate_bytes(rel, raw) if rel in CONTRACTS else "계약 없음"
        if why:
            errs.append(f"{rel}: {why}")
        else:
            blobs[rel] = raw
    for rel in REQUIRED_SITE_FILES:
        if not (out / rel).is_file():
            errs.append(f"사이트 필수 파일 없음: {out / rel}")
    if errs:
        raise BuildError("\n".join(errs))
    shutil.rmtree(out / "data", ignore_errors=True)            # 이전 산출물이 남아 허용 목록 밖 파일이 섞이는 것을 막는다
    for rel, raw in blobs.items():
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(raw)
    (out / "_redirects").write_text(REDIRECTS, encoding="utf-8")
    info = {"schema": 1, "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "commit": _commit(), "branch": os.environ.get("CF_PAGES_BRANCH"),
            "files": {rel: {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)} for rel, raw in sorted(blobs.items())}}
    (out / "data" / "build.json").write_text(json.dumps(info, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    bad = audit(out)
    if bad:
        raise BuildError("\n".join(bad))
    return info


def main(argv=None):
    ap = argparse.ArgumentParser(description="Cloudflare Pages 정적 산출물 빌드(허용 목록, JSON 계약 검사)")
    ap.add_argument("--out", default="docs", help="산출물 폴더(기본 docs)")
    ap.add_argument("--src", default=str(ROOT), help="데이터 원본이 있는 저장소 루트")
    a = ap.parse_args(argv)
    try:
        info = build(a.out if Path(a.out).is_absolute() else Path(a.src) / a.out, a.src)
    except BuildError as e:
        print("빌드 실패:\n" + str(e), file=sys.stderr)
        return 1
    print(f"Pages 빌드 완료: 데이터 {len(info['files'])}개 복사, commit={info['commit']}")
    for rel, v in info["files"].items():
        print(f"  {rel} {v['bytes']}B {v['sha256'][:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
