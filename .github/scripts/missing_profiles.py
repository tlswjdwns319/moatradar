"""보유, 대기 종목 중 앱(docs/app.html)에 소개가 없는 티커를 출력한다. 없으면 아무것도 출력하지 않는다."""
import json
import re
import sys
from pathlib import Path

root = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
html = (root / "docs" / "app.html").read_text(encoding="utf-8")
m = re.search(r"const STOCK_PROFILES=\{(.*?)\n\};", html, re.S) or re.search(r"const STOCK_PROFILES=\{(.*?)\};", html, re.S)
known = set(re.findall(r'^\s*"([A-Z0-9.\-]+)"\s*:\s*\[', m.group(1) if m else "", re.M))
need = set()
for f in (root / "data" / "paper").glob("summary*.json"):
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        continue
    need |= {p.get("ticker") for p in d.get("positions", []) if p.get("ticker")}
    need |= {w.get("ticker") for w in d.get("waiting", []) if w.get("ticker")}
alias = {"GOOGL": "GOOG"}
miss = sorted(t for t in need if alias.get(t, t).replace(".", "-") not in known)
if miss:
    print(" ".join(miss))
