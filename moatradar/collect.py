"""수집: EDGAR에서 받아 파싱, 검증, 저장. 검증에 실패하면 저장하지 않고 예외."""
import json
from pathlib import Path

from . import edgar
from .holdings import aggregate, unit_for_filing_date
from .parse import ParseError, parse_cover, parse_infotable


def load_filings(data_dir):
    out = []
    for p in sorted(Path(data_dir, "filings").glob("*.json")):
        out.append(json.loads(p.read_text(encoding="utf-8")))
    return out


def save_filing(data_dir, rec):
    d = Path(data_dir, "filings")
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{rec['accession']}.json").write_text(
        json.dumps(rec, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8"
    )


def parse_filing(meta, primary_xml, tables):
    cover = parse_cover(primary_xml)
    if meta["report_date"] and meta["report_date"] != cover["period"]:
        raise ParseError(f"{meta['accession']}: 기준분기 불일치 {meta['report_date']} vs {cover['period']}")
    if meta["form"] == "13F-HR/A" and cover["amendment_type"] is None:
        raise ParseError(f"{meta['accession']}: 수정공시인데 유형(전면수정/신규추가) 판별 불가")

    candidates = {}
    for name, text in tables.items():
        rows = parse_infotable(text)
        if rows:
            candidates[name] = rows
    if len(candidates) != 1:
        raise ParseError(f"{meta['accession']}: 정보표 후보 {len(candidates)}개 (정확히 1개여야 함)")
    rows = next(iter(candidates.values()))

    entry_ok = value_ok = None
    if cover["table_entry_total"] is not None:
        entry_ok = cover["table_entry_total"] == len(rows)
    if cover["table_value_total"] is not None:
        value_ok = cover["table_value_total"] == sum(r["value"] for r in rows)
    if entry_ok is False or value_ok is False:
        raise ParseError(
            f"{meta['accession']}: 합계 불일치 줄수 {cover['table_entry_total']} vs {len(rows)}, "
            f"평가액 {cover['table_value_total']} vs {sum(r['value'] for r in rows)}"
        )
    return {
        "accession": meta["accession"],
        "form": meta["form"],
        "filing_date": meta["filing_date"],
        "acceptance": meta["acceptance"],
        "period": cover["period"],
        "amendment_type": cover["amendment_type"],
        "unit_as_filed": unit_for_filing_date(meta["filing_date"]),
        "cover": cover,
        "checks": {"entry_total_ok": entry_ok, "value_total_ok": value_ok},
        "positions": aggregate(rows, meta["filing_date"]),
    }


def collect(data_dir, cik=edgar.BERKSHIRE_CIK, getter=edgar.http_get):
    """새로 저장한 공시 레코드 목록 반환. 이미 있는 접수번호는 건너뜀(공시는 불변)."""
    new = []
    for meta in edgar.list_13f_filings(cik, getter):
        if Path(data_dir, "filings", f"{meta['accession']}.json").exists():
            continue
        if meta["report_date"] and meta["report_date"] < edgar.MIN_REPORT_DATE:
            continue
        primary, tables = edgar.fetch_filing_docs(cik, meta["accession"], getter)
        rec = parse_filing(meta, primary, tables)
        if rec["period"] < edgar.MIN_REPORT_DATE:
            continue
        save_filing(data_dir, rec)
        new.append(rec)
    return new
