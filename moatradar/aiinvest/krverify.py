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
    """공시 제목에서 위험 키워드(red)와 주의 키워드(watch)를 찾아 원본 정보(접수번호, 제목, 날짜, 정정 여부)와 함께 남긴다.
    제목만 보고는 자체 발행인지 종속회사 출자인지 가를 수 없으므로 키워드 적중은 탈락이 아니라 확인 필요(review_required)로 다룬다.
    반환: (red, watch) 각각 {키워드: [{rcept_no, report_nm, rcept_dt, corrected}]}."""
    red, watch = {}, {}
    for r in rows:
        raw = str(r.get("report_nm", ""))
        t = raw.replace(" ", "")
        corrected = "정정" in t
        t = t.replace("[기재정정]", "").replace("[첨부정정]", "").replace("[첨부추가]", "")
        hit = {"rcept_no": r.get("rcept_no"), "report_nm": raw.strip(), "rcept_dt": r.get("rcept_dt"), "corrected": corrected}
        for k in RED:
            if k in t:
                red.setdefault(k, []).append(hit)
        for k in WATCH:
            if k in t:
                watch.setdefault(k, []).append(hit)
    return red, watch


def quarter_trend(rows, report=None, fs_div=None):
    """분기 보고서 계정에서 누적 매출과 영업이익의 전년 동기 대비 증가율. 누적 값이 없어 분기 단독 값으로 대신하면 basis를 quarter_only로 표시하고 비교 불가로 다룬다(조용히 섞지 않는다).
    원자료와 기간 표기, 접수번호, 보고서 종류, 재무제표 종류를 결과에 남긴다."""
    def pick(names):
        for r in rows:
            if r.get("sj_div") in ("IS", "CIS") and (r.get("account_nm") or "").replace(" ", "") in names:
                cur, prev = _n(r.get("thstrm_add_amount")), _n(r.get("frmtrm_add_amount"))
                basis = "cumulative"
                if cur is None or prev is None:
                    cur, prev, basis = _n(r.get("thstrm_amount")), _n(r.get("frmtrm_amount")), "quarter_only"
                return cur, prev, basis, r.get("rcept_no"), r.get("thstrm_nm"), r.get("frmtrm_nm")
        return None, None, None, None, None, None
    rc, rp, rb, rno, rnm, rfm = pick(("매출액", "수익(매출액)", "영업수익", "매출"))
    oc, op, ob, ono, onm, ofm = pick(("영업이익", "영업이익(손실)"))
    out = {"report": report, "fs_div": fs_div, "rcept_no": rno or ono, "period_cur": rnm or onm, "period_prev": rfm or ofm, "rev_basis": rb, "op_basis": ob,
           "rev_cur": rc, "rev_prev": rp, "op_cur": oc, "op_prev": op, "rev_yoy": None, "op_yoy": None, "comparable": rb == "cumulative" and ob == "cumulative"}
    if rc is not None and rp and rp > 0:
        out["rev_yoy"] = rc / rp - 1
    if oc is not None and op and op > 0:
        out["op_yoy"] = oc / op - 1
    return out


def judge(c, red, watch, q):
    """후보 하나의 판정. status: pass(전부 통과), review_required(위험 키워드나 비교 불가 때문에 사람이나 상대 AI의 확인 필요), fail(수치 기준 미달).
    확인하지 못한 것은 통과가 아니다. 수치 기준 미달은 fail, 키워드 적중과 비교 불가는 review_required, 아무 문제 없을 때만 pass."""
    fails, reviews, notes = [], [], []
    if c.get("data_suspect") or c.get("fcf_yield") is None:
        fails.append("시총 대비 FCF 비정상 또는 시총 없음")
    elif not FCFY_MIN <= c["fcf_yield"] <= FCFY_MAX:
        fails.append(f"FCF 수익률 {c['fcf_yield']*100:.1f}% (범위 3%~25% 밖)")
    if not c.get("liquid"):
        fails.append("거래대금 부족")
    if (c.get("mcap") or 0) < MIN_MCAP:
        fails.append("시총 3천억 미만")
    if q.get("rev_yoy") is None or q.get("op_yoy") is None or q.get("comparable") is False:
        reviews.append("최신 분기 추세 확인 불가 또는 누적 비교 불가(분기 단독 값)")
    else:
        if q["rev_yoy"] <= 0:
            fails.append(f"최근 누적 매출 전년 대비 {q['rev_yoy']*100:.0f}%")
        if q["op_yoy"] <= 0:
            fails.append(f"최근 누적 영업이익 전년 대비 {q['op_yoy']*100:.0f}%")
    if red:
        reviews.append("위험 키워드 공시(제목 기준, 원문 확인 필요): " + ", ".join(f"{k} {len(v)}건" for k, v in red.items()))
    if watch:
        notes.append("주의 공시: " + ", ".join(f"{k} {len(v)}건" for k, v in watch.items()))
    if (c.get("ret_12m") or 0) > 1.0:
        notes.append("12개월 100% 초과 상승, 이미 반영 가능성")
    status = "fail" if fails else ("review_required" if reviews else "pass")
    return {"status": status, "pass": status == "pass", "why_not": fails + reviews, "fails": fails, "reviews": reviews, "notes": notes}
