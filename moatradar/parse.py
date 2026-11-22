"""13F XML 파싱. 필수 필드가 없거나 숫자가 아니면 예외. 빈 값으로 때우지 않는다."""
import xml.etree.ElementTree as ET


class ParseError(RuntimeError):
    pass


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _first(el, name):
    for e in el.iter():
        if _local(e.tag) == name:
            return (e.text or "").strip()
    return None


def _root(xml_text):
    try:
        return ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise ParseError(f"XML 파싱 실패: {e}") from e


def _int(s, what):
    if s is None or s == "":
        raise ParseError(f"{what} 없음")
    try:
        return int(s.replace(",", ""))
    except ValueError as e:
        raise ParseError(f"{what} 숫자 아님: {s!r}") from e


def _iso_date(s):
    if not s:
        raise ParseError("periodOfReport 없음")
    parts = s.split("-")
    if len(parts) == 3 and len(parts[0]) == 4:
        return s
    if len(parts) == 3 and len(parts[2]) == 4:  # MM-DD-YYYY
        return f"{parts[2]}-{parts[0]}-{parts[1]}"
    raise ParseError(f"날짜 형식 이상: {s!r}")


def parse_cover(xml_text):
    root = _root(xml_text)
    amend = _first(root, "amendmentType")
    amend_type = None
    if amend:
        up = amend.upper()
        if "RESTATE" in up:
            amend_type = "RESTATEMENT"
        elif "NEW" in up:
            amend_type = "NEW_HOLDINGS"
    entry_total = _first(root, "tableEntryTotal")
    value_total = _first(root, "tableValueTotal")
    return {
        "period": _iso_date(_first(root, "periodOfReport")),
        "amendment_type": amend_type,
        "report_type": _first(root, "reportType"),
        "is_confidential_omitted": _first(root, "isConfidentialOmitted"),
        "table_entry_total": _int(entry_total, "tableEntryTotal") if entry_total else None,
        "table_value_total": _int(value_total, "tableValueTotal") if value_total else None,
    }


def parse_infotable(xml_text):
    root = _root(xml_text)
    rows = []
    for el in root.iter():
        if _local(el.tag) != "infoTable":
            continue
        name = _first(el, "nameOfIssuer")
        cusip = _first(el, "cusip")
        if not name or not cusip:
            raise ParseError("nameOfIssuer 또는 cusip 없음")
        share_type = _first(el, "sshPrnamtType")
        if not share_type:
            raise ParseError(f"{name}: sshPrnamtType 없음")
        rows.append(
            {
                "name": name,
                "title": _first(el, "titleOfClass") or "",
                "cusip": cusip.upper(),
                "value": _int(_first(el, "value"), f"{name} value"),
                "shares": _int(_first(el, "sshPrnamt"), f"{name} sshPrnamt"),
                "share_type": share_type.upper(),
                "put_call": (_first(el, "putCall") or "").capitalize() or None,
                "discretion": _first(el, "investmentDiscretion"),
                "other_manager": _first(el, "otherManager"),
            }
        )
    return rows
