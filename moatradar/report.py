"""오프라인 빌드: data/filings/*.json -> data/out/*.csv. 네트워크 안 씀, 결과는 결정적."""
import csv
import json
from pathlib import Path

from .collect import load_filings
from .holdings import MAX_TIME, build_events, group_by_period, visible_holdings

EVENT_COLS = [
    "period", "prev_period", "observable_at", "cusip", "put_call", "share_type", "name", "action",
    "shares_before", "shares_after", "pct_change", "value_usd_before", "value_usd_after",
    "flags", "clean", "revised_later",
]
POSITION_COLS = ["period", "cusip", "put_call", "share_type", "name", "shares", "value_usd", "first_public_at"]


def _write_csv(path, cols, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def build(data_dir):
    filings = load_filings(data_dir)
    if not filings:
        raise RuntimeError("data/filings 가 비어 있음. 먼저 collect 해야 함. 신호 없음.")
    events, warnings = build_events(filings)
    out = Path(data_dir, "out")
    out.mkdir(parents=True, exist_ok=True)

    ev_rows = [{**e, "flags": ";".join(e["flags"])} for e in events]
    ev_rows.sort(key=lambda e: (e["observable_at"], e["period"], e["cusip"]))
    _write_csv(out / "events.csv", EVENT_COLS, ev_rows)

    pos_rows = []
    for period, fs in sorted(group_by_period(filings).items()):
        if not any(f["form"] == "13F-HR" for f in fs):
            continue
        for p in visible_holdings(fs, MAX_TIME).values():
            pos_rows.append({**p, "period": period})
    _write_csv(out / "positions.csv", POSITION_COLS, pos_rows)

    (out / "warnings.json").write_text(json.dumps(warnings, ensure_ascii=False, indent=1), encoding="utf-8")
    return events, warnings
