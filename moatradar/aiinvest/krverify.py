"""한국 후보 검증: 스크리닝 후보를 공시 위험 신호, 최신 분기 추세, 규모, 가치로 한 번 더 깬다. 매수 신호가 아니라 분석 초안에 올릴지 정하는 걸러내기다.
네트워크는 주입식이라 계산은 오프라인으로 시험한다. 한계: 키워드 공시 확인은 제목만 보고, 일회성 이익과 업황 원인은 사람이나 상대 AI의 확인이 필요하다."""
RED = ("유상증자", "전환사채", "신주인수권", "감자", "횡령", "배임", "거래정지", "관리종목", "상장폐지", "불성실공시", "회생", "영업정지", "감사의견", "자본잠식", "채무불이행", "부도")
WATCH = ("최대주주변경", "대표이사변경", "합병", "분할", "자기주식처분")
MIN_MCAP = 3000e8                       # 시총 3천억 원 미만은 장기 우량 후보에서 제외
FCFY_MIN, FCFY_MAX = 0.03, 0.25
MIN_VALUE_KRW = 5e8


def _n(x):
    try:
        return float(str(x).replace(",", ""))
    except (ValueError, TypeError):
        return None


def title_flags(rows):
    """공시 제목에서 위험 키워드(red)와 주의 키워드(watch)를 센다. 정정 공시는 원공시와 중복이라 한 번만 센다."""
    red, watch = {}, {}
    for r in rows:
        t = str(r.get("report_nm", "")).replace(" ", "").replace("[기재정정]", "").replace("[첨부정정]", "")
        for k in RED:
            if k in t:
                red[k] = red.get(k, 0) + 1
        for k in WATCH:
            if k in t:
                watch[k] = watch.get(k, 0) + 1
    return red, watch


def quarter_trend(rows):
    """3분기 보고서 계정에서 누적 매출과 영업이익의 전년 동기 대비 증가율. 못 찾으면 None."""
    def pick(names):
        for r in rows:
            if r.get("sj_div") in ("IS", "CIS") and (r.get("account_nm") or "").replace(" ", "") in names:
                cur, prev = _n(r.get("thstrm_add_amount")), _n(r.get("frmtrm_add_amount"))
                if cur is None or prev is None:
                    cur, prev = _n(r.get("thstrm_amount")), _n(r.get("frmtrm_amount"))
                return cur, prev
        return None, None
    rc, rp = pick(("매출액", "수익(매출액)", "영업수익", "매출"))
    oc, op = pick(("영업이익", "영업이익(손실)"))
    out = {"rev_cur": rc, "rev_prev": rp, "op_cur": oc, "op_prev": op, "rev_yoy": None, "op_yoy": None}
    if rc is not None and rp and rp > 0:
        out["rev_yoy"] = rc / rp - 1
    if oc is not None and op and op > 0:
        out["op_yoy"] = oc / op - 1
    return out


def judge(c, red, watch, q):
    """후보 하나의 통과 여부와 이유(문장 목록). 하나라도 위험이면 탈락, 못 확인한 건 확인 불가로 남기고 통과시키지 않는다."""
    why_not, notes = [], []
    if c.get("data_suspect") or c.get("fcf_yield") is None:
        why_not.append("시총 대비 FCF 비정상 또는 시총 없음")
    elif not FCFY_MIN <= c["fcf_yield"] <= FCFY_MAX:
        why_not.append(f"FCF 수익률 {c['fcf_yield']*100:.1f}% (범위 3%~25% 밖)")
    if not c.get("liquid"):
        why_not.append("거래대금 부족")
    if (c.get("mcap") or 0) < MIN_MCAP:
        why_not.append("시총 3천억 미만")
    if red:
        why_not.append("위험 공시: " + ", ".join(f"{k} {v}건" for k, v in red.items()))
    if q.get("rev_yoy") is None or q.get("op_yoy") is None:
        why_not.append("최신 분기 추세 확인 불가")
    else:
        if q["rev_yoy"] <= 0:
            why_not.append(f"최근 누적 매출 전년 대비 {q['rev_yoy']*100:.0f}%")
        if q["op_yoy"] <= 0:
            why_not.append(f"최근 누적 영업이익 전년 대비 {q['op_yoy']*100:.0f}%")
    if watch:
        notes.append("주의 공시: " + ", ".join(f"{k} {v}건" for k, v in watch.items()))
    if (c.get("ret_12m") or 0) > 1.0:
        notes.append("12개월 100% 초과 상승, 이미 반영 가능성")
    return {"pass": not why_not, "why_not": why_not, "notes": notes}
