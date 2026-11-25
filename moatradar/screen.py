"""버크셔식 스크리너: 13F를 따라 사지 않고 '좋은 회사를 싸게' 기준을 직접 돌려 종목을 뽑는다.
규칙은 아래 RULES에 미리 고정하고 결과를 보고 바꾸지 않는다. 시도 횟수(TRIALS)를 같이 보고한다.

한계(보고서에도 그대로 적는다)
- 유니버스는 위키의 현재 구성 종목이라 과거 시점 편입 여부를 모른다. 생존편향이 있어 결과가 실제보다 좋게 나온다.
- 재무가 비는 종목(주로 금융)은 점수를 못 매겨서 빠진다. 빠진 수를 센다.
- 분기마다 전량 교체한다고 보고 왕복 비용 0.2%를 뺀다.
"""
import html.parser
import json
import math
import os
import re
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import edgar, fundamentals
from .backtest import UA

SPLIT = "2023-01-01"
MIN_PERIODS = 6
COST = 0.002
START = "2008-06-01"
FIRST = "2011-01-01"  # SEC 재무가 사실상 전 종목에 갖춰지는 시점
HOLDOUT_END = "2014-01-01"  # 규칙을 고르기 전에 보지 않았던 구간(2011~2013)
WIKI = {
    "sp500": ["https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"],
    "sp1000": ["https://en.wikipedia.org/wiki/List_of_S%26P_400_companies",
               "https://en.wikipedia.org/wiki/List_of_S%26P_600_companies"],
}
MIN_UNIVERSE = {"sp500": 400, "sp1000": 500}

# 점수는 전부 공시일 이전 재무 + 직전 종가 시총만 쓴다.
RULES = {
    "S1 품질(ROIC 12%+, FCF 흑자, 부채비율 1배 이하) 중 FCF 수익률 상위 20": {
        "filter": lambda m: m["roic"] is not None and m["fcf"] is not None and m["de"] is not None
        and m["roic"] >= 0.12 and m["fcf"] > 0 and m["de"] <= 1.0 and m["fcfy"] is not None,
        "rank": lambda m: m["fcfy"], "n": 20},
    "S2 품질(ROIC 12%+, FCF 흑자) 중 ROIC 상위 20": {
        "filter": lambda m: m["roic"] is not None and m["fcf"] is not None and m["roic"] >= 0.12 and m["fcf"] > 0,
        "rank": lambda m: m["roic"], "n": 20},
    "S3 품질(ROIC 12%+, FCF 흑자, 부채비율 1배 이하) 중 FCF 수익률 5% 이상 전부": {
        "filter": lambda m: m["roic"] is not None and m["fcf"] is not None and m["de"] is not None
        and m["roic"] >= 0.12 and m["fcf"] > 0 and m["de"] <= 1.0 and m["fcfy"] is not None and m["fcfy"] >= 0.05,
        "rank": lambda m: m["fcfy"], "n": 10**6},
    # 사전등록(2026-11-24, 결과를 보기 전): 품질과 가격을 같이 보는 규칙 2개만 추가한다. 근거: 그린블랫 마법공식(ROIC+이익수익률 합산 순위),
    # Novy-Marx(수익성은 가치의 다른 면, 품질과 가격 신호를 합치면 성과가 좋아진다), Asness 외 QMJ와 Frazzini 외 Buffett's Alpha(싸고 안전한 우량주).
    # 기준 값은 기존 규칙과 같은 12%, 1배, 10%를 그대로 쓰고 새로 튜닝하지 않는다. ROIC 100% 초과는 투하자본이 작아 부풀려진 값이라 믿지 않는다.
    "M1 품질+가격 합산순위(ROIC 12~100%, FCF 흑자, 부채비율 계산 가능 중 ROIC순위+FCF수익률순위 상위 20)": {
        "filter": lambda m: m["roic"] is not None and m["fcf"] is not None and m["de"] is not None and m["fcfy"] is not None
        and 0.12 <= m["roic"] <= 1.0 and m["fcf"] > 0,
        "combo": ("roic", "fcfy"), "n": 20},
    "M2 M1에 안전 조건 추가(부채비율 1배 이하, 5년 최저 ROIC 10%+)": {
        "filter": lambda m: m["roic"] is not None and m["fcf"] is not None and m["de"] is not None and m["fcfy"] is not None
        and m["roic5min"] is not None and 0.12 <= m["roic"] <= 1.0 and m["fcf"] > 0 and m["de"] <= 1.0 and m["roic5min"] >= 0.10,
        "combo": ("roic", "fcfy"), "n": 20},
    # 사전등록 2차(2026-11-24, M1, M2 결과를 본 뒤 추가하지만 결과로 고른 게 아니라 문헌 근거): 12-1개월 가격 모멘텀 2개만.
    # 근거: Jegadeesh-Titman 1993. 단 발표 뒤 성과가 줄어든다는 연구(McLean-Pontiff 2016, Hou-Xue-Zhang)가 있어 검증 구간으로만 판정한다.
    "M3 12-1개월 모멘텀 상위 20": {
        "filter": lambda m: m.get("mom") is not None, "rank": lambda m: m["mom"], "n": 20},
    "M4 품질 필터(ROIC 12~100%, FCF 흑자, 부채비율 계산 가능) 중 12-1개월 모멘텀 상위 20": {
        "filter": lambda m: m.get("mom") is not None and m["roic"] is not None and m["fcf"] is not None and m["de"] is not None
        and m["fcfy"] is not None and 0.12 <= m["roic"] <= 1.0 and m["fcf"] > 0,
        "rank": lambda m: m["mom"], "n": 20},
    # 사전등록 3차(2026-11-24): 할인 가격 찾기. 근거: 그레이엄, 버핏의 안전마진(좋은 회사를 평소보다 싸게). 새 기준 값을 튜닝하지 않고 품질 필터는 M1과 같다.
    "M5 품질 필터(ROIC 12~100%, FCF 흑자, 부채비율 계산 가능) 중 자기 3년 평균보다 FCF 수익률이 가장 높은 20(싸진 정도)": {
        "filter": lambda m: m.get("disc") is not None and m["roic"] is not None and m["fcf"] is not None and m["de"] is not None
        and m["fcfy"] is not None and 0.12 <= m["roic"] <= 1.0 and m["fcf"] > 0,
        "rank": lambda m: m["disc"], "n": 20},
}


def _scorecard_ok(m):
    """버핏 점수표: 5년 연속 품질, 빚 적음, 도태 아님. 하나라도 값이 없으면 탈락(추정 안 함)."""
    need = ("roic5min", "fcf5min", "de", "revcagr3", "opm_chg3", "roic", "fcfy")
    if any(m.get(k) is None for k in need):
        return False
    return (m["roic"] >= 0.12 and m["roic5min"] >= 0.10 and m["fcf5min"] > 0 and m["de"] <= 1.0
            and m["revcagr3"] >= 0 and m["opm_chg3"] >= -0.03)


DETAIL_KEYS = ("roic", "roic5min", "de", "fcfy", "revcagr3", "opm_chg3")


def health_of(scored):
    """분기마다 전 종목의 사업 상태 수치. 보유 종목이 선정에서 빠져도 사업이 나빠졌는지 보려고 남긴다(값 없으면 None, 추정 안 함)."""
    out = {}
    for t, m in scored.items():
        h = {k: (round(m[k], 4) if isinstance(m.get(k), (int, float)) else None) for k in DETAIL_KEYS}
        f5 = m.get("fcf5min")
        h["fcf5pos"] = None if f5 is None else bool(f5 > 0)
        if any(v is not None for v in h.values()):
            if m.get("fin"):
                h["fin"] = m["fin"]   # 금융주: roic는 ROE, fcfy는 순이익 수익률, "float"이면 매출 성장 칸이 플로트 성장
            out[t] = h
    return out


FIN_WATCH = ("PGR", "CB", "AIG", "TRV", "ALL", "MET")


def fin_report(health):
    """금융주(보험, 은행) 점검 로그: 값과 못 채운 칸, 점수표 통과 여부. 백테스트 로그로 종목별 결과를 확인하려고 찍는다."""
    fin = {t: h for t, h in (health or {}).items() if h.get("fin")}
    rows = [t for t in FIN_WATCH if t in (health or {})] + sorted(t for t in fin if t not in FIN_WATCH)[:0]
    ok = [t for t, h in fin.items() if all(h.get(k) is not None for k in ("roic", "roic5min", "de", "revcagr3", "opm_chg3", "fcfy"))
          and h["roic"] >= 0.12 and h["roic5min"] >= 0.10 and h["de"] <= 1.0 and h["revcagr3"] >= 0 and h["opm_chg3"] >= -0.03
          and h.get("fcf5pos") is not False and h["fcfy"] >= 0.06]
    out = [f"금융주 점검: 금융 방식으로 점수 매긴 종목 {len(fin)}개, 버핏 점수표와 6% 수익률 문까지 통과 {len(ok)}개 {sorted(ok)}"]
    for t in rows:
        h = health[t]
        miss = [k for k in ("roic", "roic5min", "de", "revcagr3", "opm_chg3", "fcfy") if h.get(k) is None]
        out.append(f"  {t}: 금융방식={h.get('fin')} ROE={h.get('roic')} 5년최저={h.get('roic5min')} 순이익수익률={h.get('fcfy')} 부채={h.get('de')} "
                   f"성장={h.get('revcagr3')} 이익률변화={h.get('opm_chg3')} 빈칸={miss}")
    return out


def attach_detail(period, scored, only=None):
    """선정 종목의 근거 수치를 규칙별 detail로 남긴다(매수 이유에 실제 값을 쓰려고). 값이 없으면 None 그대로(추정 안 함).
    티커가 아닌 항목(워크포워드 이름 등)과 빈 규칙은 건너뛴다."""
    for name, rr in period["rules"].items():
        if only is not None and not name.startswith(only):
            continue
        det = {t: {k: scored[t].get(k) for k in DETAIL_KEYS} for t in rr.get("picks", []) if t in scored}
        for t in det:
            if scored[t].get("fin"):
                det[t]["fin"] = scored[t]["fin"]
        if det:
            rr["detail"] = det


RULES["S4 버핏 점수표 통과 중 FCF 수익률 상위 20"] = {"filter": _scorecard_ok, "rank": lambda m: m["fcfy"], "n": 20}
RULES["S5 버핏 점수표 통과 + 버크셔 보유 종목"] = {"filter": lambda m: _scorecard_ok(m) and m.get("held") is True,
                                          "rank": lambda m: m["fcfy"], "n": 10**6}
SLOTS = 8
BUFFETT = "S6 버핏식 집중 8종목, 점수표 통과 + FCF 수익률 6% 이상, 탈락 때만 매도, 빈칸은 SPY"
MIN_FCFY = 0.06
RULES["S6 버핏식 집중 8종목, 점수표 통과 + FCF 수익률 6% 이상, 탈락 때만 매도, 빈칸은 SPY"] = {"special": True}
RULES["S10 기본/타이밍 선정 조건 근사(S2에 ROIC 신뢰 필터, 확신 3/5 이상, FCF 수익률 6% 이상; 계좌 재생 아님)"] = {
    "filter": lambda m: m["roic"] is not None and m["fcf"] is not None and m["roic"] >= 0.12 and m["fcf"] > 0
    and m["roic"] <= 1.0 and m["de"] is not None and m["fcfy"] is not None and m["fcfy"] >= MIN_FCFY and _conv(m) >= 3,
    "rank": lambda m: m["roic"], "n": 20}   # 사전등록 11차(2026-11-24): 새 기준값 없음, 세 계좌에 버핏 필터를 넣은 사용자 결정을 근사 백테스트(타이밍 계좌의 가격 추세와 분할 매수는 반영 안 됨)
RULES["S9 버핏 선정 조건 근사(S6에 확신 3/5 이상, 만점 후보 12종목, 빈칸 SPY; 계좌 재생 아님)"] = {"special": True}   # 사전등록 10차(2026-11-24): 새 기준값 없음, 계좌 규칙을 그대로 백테스트
# 사전등록 4차(2026-11-24, 결과를 보기 전): 버핏, 멍거, 학술 팩터를 한 규칙으로 합친 종합 규칙 2개만 추가한다. 새 기준 값은 없고 기존 값을 그대로 쓴다.
# 근거: Buffett's Alpha와 QMJ(싸고 안전하고 우량, Frazzini 외, Asness 외), Novy-Marx(수익성), Greenblatt(수익률과 가격 순위 합산), 멍거(좋은 회사를 적당한 값에, 오래 버티는 수익성),
# Faber 추세 필터(12개월 추세가 꺾인 종목은 피한다). S7은 점수표(5년 최저 ROIC, 빚, 도태 아님)를 통과한 종목 중 ROIC, 5년 최저 ROIC, FCF 수익률 3개 합산순위 상위 20.
RULES["S7 종합: 점수표 통과 중 ROIC, 5년 최저 ROIC, FCF 수익률 합산순위 상위 20"] = {"filter": _scorecard_ok, "combo": ("roic", "roic5min", "fcfy"), "n": 20}
RULES["S8 종합+추세: S7에 12-1개월 모멘텀 0 초과 조건 추가"] = {"filter": lambda m: _scorecard_ok(m) and m.get("mom") is not None and m["mom"] > 0,
                                                   "combo": ("roic", "roic5min", "fcfy"), "n": 20}
# 사전등록 5차(2026-11-24, 사용자가 애플처럼 지수를 이긴 우량 대형주를 규칙이 못 잡는지 물은 뒤, S2, S4, S6 결과를 본 상태에서 추가. 아래 기준은 기존 값 그대로이고 새로 튜닝하지 않는다):
# 문제: S4, S6, S7은 부채비율 1배 이하와 FCF 수익률 순위 때문에 대형 우량주(애플 등)를 거의 못 뽑는다. 싸다의 기준을 이익 쪽으로 넓힌 규칙 2개를 시험한다.
# 근거: Greenblatt 마법공식(ROIC순위+이익수익률순위), Novy-Marx(수익성+가치), 버핏(굴린 돈 대비 이익이 꾸준한 회사를 이익 기준으로 적당한 값에).
RULES["M6 마법공식식: ROIC 12~100%와 5년 최저 ROIC 10%+ 중 ROIC순위+세후영업이익 수익률순위 상위 20"] = {
    "filter": lambda m: m["roic"] is not None and m["roic5min"] is not None and m["noy"] is not None and m["fcf5min"] is not None
    and 0.12 <= m["roic"] <= 1.0 and m["roic5min"] >= 0.10 and m["fcf5min"] > 0 and m["noy"] > 0,
    "combo": ("roic", "noy"), "n": 20}
RULES["M7 M6에 도태 아님 조건 추가(3년 매출 연평균 0 이상, 영업이익률 3%p 넘게 안 떨어짐)"] = {
    "filter": lambda m: m["roic"] is not None and m["roic5min"] is not None and m["noy"] is not None and m["fcf5min"] is not None
    and m["revcagr3"] is not None and m["opm_chg3"] is not None
    and 0.12 <= m["roic"] <= 1.0 and m["roic5min"] >= 0.10 and m["fcf5min"] > 0 and m["noy"] > 0 and m["revcagr3"] >= 0 and m["opm_chg3"] >= -0.03,
    "combo": ("roic", "noy"), "n": 20}
# 사전등록 6차(2026-11-24): 뽑기 대신 빼기. 시총 가중 지수에서 확실히 나쁜 회사만 빼는 규칙(큰 승자는 그대로 들고 간다). 기준 값은 0과 기존 10%뿐이다.
# 근거: QMJ(Asness 외)와 수익성 연구에서 가장 큰 효과는 낮은 품질 회사를 피하는 쪽에 있고, 지수 대비 추적 오차가 작아 시총 가중 지수와 같은 모양이다.
# X0은 필터 없는 시총 가중 대조군이다. X1, X2의 진짜 효과는 X0 대비로 읽는다(둘 다 같은 비용을 뺀다).
RULES["X0 대조군: 점수 가능한 종목 전체 시총 가중(필터 없음)"] = {"capw": True, "filter": lambda m: True}
RULES["X1 시총 가중에서 적자 기업(ROIC 0 미만)과 현금 마이너스 기업(FCF 0 미만) 제외"] = {"capw": True,
    "filter": lambda m: not (m["roic"] is not None and m["roic"] < 0) and not (m["fcf"] is not None and m["fcf"] < 0)}
RULES["X2 X1에 5년 최저 ROIC 10% 미만 기업 제외(값이 있고 미달일 때만)"] = {"capw": True,
    "filter": lambda m: not (m["roic"] is not None and m["roic"] < 0) and not (m["fcf"] is not None and m["fcf"] < 0)
    and not (m["roic5min"] is not None and m["roic5min"] < 0.10)}
# 사전등록 8차(2026-11-24): 쇠퇴 기업 빼기. 시총 가중 지수에서 12-1개월 모멘텀이 0 미만인 종목(1년 넘게 내리막)만 뺀다. 기준값은 0 하나뿐이다.
# 근거: Faber 2007의 추세 필터와 Jegadeesh-Titman 1993(약세 종목은 이후에도 약한 경향). 업종 분류 데이터가 없어 개별 종목 추세로 쇠퇴 기업을 근사한다. X0 대비로 읽는다.
RULES["X3 시총 가중에서 12-1개월 모멘텀 0 미만(쇠퇴 중인 종목) 제외"] = {"capw": True,
    "filter": lambda m: not (m.get("mom") is not None and m["mom"] < 0)}
RULES["X4 X1(적자, 현금 마이너스 제외)에 X3(모멘텀 0 미만 제외)을 함께"] = {"capw": True,
    "filter": lambda m: not (m["roic"] is not None and m["roic"] < 0) and not (m["fcf"] is not None and m["fcf"] < 0)
    and not (m.get("mom") is not None and m["mom"] < 0)}
# 사전등록 9차(2026-11-24): 품질 + 고성장. 가치 규칙이 놓치는 쪽(싸지 않지만 질 좋고 빠르게 크는 회사)을 연도와 종목 전체에 같은 기준으로 돌린다.
# 특정 종목을 정답으로 두고 짠 규칙이 아니다. 기준값은 ROIC 20%, 3년 매출 연평균 20%, FCF 흑자 세 개뿐이고 순위는 3년 매출 성장률이다. G2는 G1에 12-1개월 모멘텀 0 초과를 더했다.
# 근거: Novy-Marx 2013(수익성 프리미엄), Asness 외 QMJ(성장과 품질을 함께 본 우량주). 성장주는 최근 구간 결과가 한쪽으로 기울기 쉬워 해석은 보수적으로 한다(M3처럼).
RULES["G1 품질 + 고성장(ROIC 20%+, 3년 매출 연평균 20%+, FCF 흑자) 중 매출 성장률 상위 20"] = {
    "filter": lambda m: m["roic"] is not None and 0.20 <= m["roic"] <= 1.0 and m["fcf"] is not None and m["fcf"] > 0
    and m["revcagr3"] is not None and m["revcagr3"] >= 0.20, "rank": lambda m: m["revcagr3"], "n": 20}
RULES["G2 G1에 12-1개월 모멘텀 0 초과 추가"] = {
    "filter": lambda m: m["roic"] is not None and 0.20 <= m["roic"] <= 1.0 and m["fcf"] is not None and m["fcf"] > 0
    and m["revcagr3"] is not None and m["revcagr3"] >= 0.20 and m.get("mom") is not None and m["mom"] > 0,
    "rank": lambda m: m["revcagr3"], "n": 20}
# 사전등록 7차(2026-11-24): 새 정보 후보 1, 주식수 변화(자사주 매입 대 신주 발행). 공개 재무에 이미 있는 값이지만 가격 지표와 다른 정보다.
# 근거: Pontiff-Woodgate 2008(순 주식 발행이 많은 회사는 이후 수익률이 낮고 줄이는 회사는 높다), Ikenberry 외 1995(자사주 매입 공시 뒤 초과수익).
# 새 기준 값은 없고 품질 필터는 M1과 같다. bby는 주식수 변화율에 마이너스를 붙인 값(클수록 많이 줄였다).
RULES["N1 품질 필터(ROIC 12~100%, FCF 흑자, 부채비율 계산 가능) 중 주식수를 가장 많이 줄인 20"] = {
    "filter": lambda m: m["roic"] is not None and m["fcf"] is not None and m["de"] is not None and m.get("nsi") is not None
    and 0.12 <= m["roic"] <= 1.0 and m["fcf"] > 0,
    "rank": lambda m: -m["nsi"], "n": 20}
RULES["N2 N1에 FCF 수익률 있는 종목 중 ROIC순위+FCF수익률순위+주식수감소순위 합산 상위 20"] = {
    "filter": lambda m: m["roic"] is not None and m["fcf"] is not None and m["de"] is not None and m.get("nsi") is not None and m["fcfy"] is not None
    and 0.12 <= m["roic"] <= 1.0 and m["fcf"] > 0,
    "combo": ("roic", "fcfy", "bby"), "n": 20}
RULES["N3 품질 필터 없이 주식수를 가장 많이 줄인 20"] = {"filter": lambda m: m.get("nsi") is not None, "rank": lambda m: -m["nsi"], "n": 20}
# 사전등록 8차(2026-11-24): 새 정보 후보 2, 내부자 매수(SEC Form 4 공개시장 매수). 가격과 재무에 없는 정보다(회사 사정을 가장 잘 아는 사람이 자기 돈을 쓴다).
# 근거: Lakonishok-Lee 2001, Jeng-Metrick-Zeckhauser 2003(내부자 매수 뒤 초과수익), Cohen-Malloy-Pomorski 2012. 기준 값: 최근 90일, 서로 다른 임원 또는 이사 2명 이상(군집 매수), 후보가 3개 미만인 분기는 쓰지 않는다.
# 순위는 매수 금액을 시총으로 나눈 값(클수록 회사 크기에 비해 큰 베팅). 품질 필터는 M1과 같다.
RULES["I1 품질 필터(ROIC 12~100%, FCF 흑자, 부채비율 계산 가능) 중 최근 90일 임원, 이사 2명 이상 공개시장 매수, 매수금액 시총 대비 상위 20"] = {
    "filter": lambda m: m.get("ins_n") is not None and m["ins_n"] >= 2 and m.get("ins_ratio") is not None
    and m["roic"] is not None and m["fcf"] is not None and m["de"] is not None and 0.12 <= m["roic"] <= 1.0 and m["fcf"] > 0,
    "rank": lambda m: m["ins_ratio"], "n": 20, "min_n": 3}
RULES["I2 품질 필터 없이 최근 90일 임원, 이사 2명 이상 공개시장 매수, 매수금액 시총 대비 상위 20"] = {
    "filter": lambda m: m.get("ins_n") is not None and m["ins_n"] >= 2 and m.get("ins_ratio") is not None,
    "rank": lambda m: m["ins_ratio"], "n": 20, "min_n": 3}
VARIANTS = [(n, k) for k in (1, 4) for n in (10, 20, 30, 50)]
LOOKBACK = 12  # 워크포워드가 성적을 보는 직전 분기 수(3년)
WF = "W1 워크포워드(변형 8개 중 직전 3년 최고를 매년 선택)"
for _n, _k in VARIANTS:
    RULES[f"V ROIC 상위 {_n}, {_k}분기마다 교체"] = {"special": True}
RULES[WF] = {"special": True}
TRIALS = len(RULES)


class _Table(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables, self._t, self._row, self._cell, self._in = [], None, None, None, False

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._t = []
        elif tag == "tr" and self._t is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell, self._in = [], True

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._in:
            self._row.append("".join(self._cell).strip())
            self._in = False
        elif tag == "tr" and self._row is not None and self._t is not None:
            self._t.append(self._row)
            self._row = None
        elif tag == "table" and self._t is not None:
            self.tables.append(self._t)
            self._t = None

    def handle_data(self, data):
        if self._in:
            self._cell.append(data)


def parse_constituents(page):
    """위키 구성 종목 표에서 티커만 뽑는다. 첫 칸 제목이 Symbol/Ticker인 첫 표를 쓴다."""
    p = _Table()
    p.feed(page)
    for t in p.tables:
        if t and t[0] and any(k in t[0][0] for k in ("Symbol", "Ticker")):
            return sorted({r[0].strip().upper().replace(".", "-") for r in t[1:] if r and r[0].strip()})
    raise RuntimeError("위키에서 구성 종목 표를 못 찾음")


def parse_added_dates(page):
    """위키 현재 구성 종목 표의 'Date added' 열. 반환 {티커: 'YYYY-MM-DD'}(날짜를 못 읽은 종목은 빈 문자열 = 항상 구성원으로 취급)."""
    p = _Table()
    p.feed(page)
    for t in p.tables:
        if t and t[0] and any(k in t[0][0] for k in ("Symbol", "Ticker")):
            head = t[0]
            idx = next((i for i, h in enumerate(head) if "Date added" in h), None)
            if idx is None:
                raise RuntimeError("위키 구성 종목 표에 'Date added' 열이 없음")
            out = {}
            for r in t[1:]:
                if r and r[0].strip() and len(r) > idx:
                    m = re.search(r"\d{4}-\d{2}-\d{2}", r[idx])
                    out[_norm_tk(r[0])] = m.group(0) if m else ""
            return out
    raise RuntimeError("위키에서 구성 종목 표를 못 찾음")


def members_pit(current, added, changes, date):
    """date 시점 구성 종목 추정. 현재 구성원 중 편입일이 date 이후인 종목은 뺀다(미래 편입 배제).
    변경 이력을 읽었으면 date 이후 제외된 종목도 되살린다."""
    m = {t for t in current if (added.get(t) or "") <= date}
    if changes:
        m |= members_at(current, changes, date) - set(current)
    return m


def _norm_tk(x):
    return re.sub(r"\[.*?\]", "", x or "").strip().upper().replace(".", "-")


def parse_changes(page):
    """위키 'Selected changes' 표에서 (날짜, 편입 티커, 제외 티커) 목록을 뽑는다. 날짜 칸이 병합돼 빠진 행은 앞 행 날짜를 쓴다."""
    p = _Table()
    p.feed(page)
    for t in p.tables:
        head = " ".join(" ".join(r) for r in t[:2])
        if "Added" in head and "Removed" in head:
            out, prev = [], None
            for r in t:
                d = None
                if r:
                    try:
                        d = datetime.strptime(re.sub(r"\[.*?\]", "", r[0]).strip(), "%B %d, %Y").date().isoformat()
                    except ValueError:
                        d = None
                if d is not None and len(r) >= 5:
                    prev, cells = d, r[1:]
                elif d is None and len(r) == 5 and prev is not None and r[0] and r[0] not in ("Ticker", "Date"):
                    cells = r   # 날짜 칸이 앞 행과 병합된 행
                else:
                    continue
                add, rem = _norm_tk(cells[0]), _norm_tk(cells[2]) if len(cells) > 2 else ""
                if add or rem:
                    out.append((prev, add, rem))
            return out
    heads = [" | ".join(c[:6] for c in (t[0] if t else []))[:90] for t in p.tables[:6]]
    raise RuntimeError(f"위키에서 구성 종목 변경 표를 못 찾음(읽은 표 {len(p.tables)}개, 머리글 {heads})")


def members_at(current, changes, date):
    """현재 명단에서 date 이후의 변경을 거꾸로 되돌려 date 시점 구성 종목을 만든다."""
    m = set(current)
    for d, add, rem in sorted(changes, reverse=True):
        if d <= date:
            break
        if add:
            m.discard(add)
        if rem:
            m.add(rem)
    return m


def load_changes(opener=urllib.request.urlopen):
    url = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
    with opener(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return parse_changes(r.read().decode("utf-8"))


def load_universe(name, opener=urllib.request.urlopen):
    out = set()
    for url in WIKI[name]:
        with opener(urllib.request.Request(url, headers=UA), timeout=30) as r:
            out |= set(parse_constituents(r.read().decode("utf-8")))
    if len(out) < MIN_UNIVERSE[name]:
        raise RuntimeError(f"유니버스가 너무 작음({len(out)}개). 위키 표 구조가 바뀐 듯")
    return sorted(out)


def parse_prices(payload):
    """Yahoo 일봉. 반환: (rows[(date, adj, close_splitadj)], splits[(date, ratio)])."""
    res = payload["chart"]["result"][0]
    off = res["meta"].get("gmtoffset", 0)
    ind = res["indicators"]
    adj, cl = ind["adjclose"][0]["adjclose"], ind["quote"][0]["close"]
    rows = []
    for t, a, c in zip(res["timestamp"], adj, cl):
        if a is None or c is None:
            continue
        rows.append((datetime.fromtimestamp(t + off, tz=timezone.utc).date().isoformat(), float(a), float(c)))
    rows.sort()
    splits = []
    for s in (res.get("events", {}).get("splits", {}) or {}).values():
        d = datetime.fromtimestamp(s["date"] + off, tz=timezone.utc).date().isoformat()
        splits.append((d, s["numerator"] / s["denominator"]))
    return rows, sorted(splits)


def parse_dividends(payload):
    """Yahoo 배당 이벤트. 반환: [(배당락일, 주당 금액)]. 이벤트에 있는 값만 쓰고 없으면 빈 목록."""
    res = payload["chart"]["result"][0]
    off = res["meta"].get("gmtoffset", 0)
    out = []
    for d in (res.get("events", {}).get("dividends", {}) or {}).values():
        if d.get("amount") is None or d.get("date") is None:
            continue
        out.append((datetime.fromtimestamp(d["date"] + off, tz=timezone.utc).date().isoformat(), float(d["amount"])))
    return sorted(out)


def fetch_full(ticker, opener=urllib.request.urlopen):
    """시세와 같은 응답에서 가격, 분할, 배당을 함께 읽는다(요청은 한 번)."""
    p1 = int(datetime.strptime(START, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?period1={p1}"
           f"&period2={int(time.time()) + 86400}&interval=1d&events=div%7Csplit")
    with opener(urllib.request.Request(url, headers=UA), timeout=30) as r:
        payload = json.loads(r.read().decode("utf-8"))
    rows, splits = parse_prices(payload)
    return rows, splits, parse_dividends(payload)


def fetch(ticker, opener=urllib.request.urlopen):
    p1 = int(datetime.strptime(START, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?period1={p1}"
           f"&period2={int(time.time()) + 86400}&interval=1d&events=div%7Csplit")
    with opener(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return parse_prices(json.loads(r.read().decode("utf-8")))


def rebalance_dates(first, last):
    """매 분기 첫날(1, 4, 7, 10월 1일). first~last 사이."""
    out = []
    for y in range(int(first[:4]), int(last[:4]) + 1):
        for m in (1, 4, 7, 10):
            d = f"{y}-{m:02d}-01"
            if first <= d <= last:
                out.append(d)
    return out


def price_before(rows, d):
    """d 이전(엄격히) 마지막 행. 없으면 None."""
    last = None
    for r in rows:
        if r[0] >= d:
            break
        last = r
    return last


def fcfy_at(annual, rows, splits, d):
    """d 시점 FCF 수익률(그 시점에 알 수 있는 재무와 직전 종가만). 못 구하면 None."""
    sh = fundamentals.pick(annual.get("shares"), d)
    pb = price_before(rows, d)
    f = fundamentals.features(annual, d)
    if not (sh and sh > 0 and pb and f["fcf"] is not None):
        return None
    factor = 1.0
    for sd, ratio in splits:
        if sd >= d:
            factor *= ratio
    mcap = pb[2] * sh * factor
    return f["fcf"] / mcap if mcap > 0 else None


def discount_vs_own(annual, rows, splits, d):
    """지금 FCF 수익률 / 최근 3년(1, 2, 3년 전 같은 날) FCF 수익률의 중앙값. 클수록 자기 역사 대비 싸다. 세 시점 중 하나라도 없거나 0 이하면 None."""
    now = fcfy_at(annual, rows, splits, d)
    past = [fcfy_at(annual, rows, splits, _plus(d, -365 * k)) for k in (1, 2, 3)]
    if now is None or now <= 0 or any(x is None or x <= 0 for x in past):
        return None
    return now / sorted(past)[1]


def share_change(annual, splits, d):
    """최근 1년 희석 주식수 변화율(음수면 자사주 매입으로 줄었다). d 시점에 알 수 있는 값만 쓰고, 그사이 분할은 비율로 맞춘다. 없으면 None."""
    now, prev = fundamentals.pick(annual.get("shares"), d), fundamentals.pick(annual.get("shares"), _plus(d, -365))
    if not (now and prev and now > 0 and prev > 0):
        return None
    for sd, ratio in splits:
        if _plus(d, -365) <= sd < d:
            prev *= ratio
    return now / prev - 1


def momentum(rows, d):
    """12-1개월 모멘텀: d 기준 1년 전 종가 대비 한 달 전 종가 수익률(최근 한 달은 뺀다). 두 시점 가격이 1주 안에 없으면 None."""
    a, b = price_before(rows, _plus(d, -365)), price_before(rows, _plus(d, -30))
    if not a or not b or a[2] <= 0:
        return None
    if a[0] < _plus(d, -375) or b[0] < _plus(d, -40):
        return None   # 그 시점에 거래 기록이 없던 종목
    return b[2] / a[2] - 1


def entry(rows, d):
    """d 당일 또는 이후 첫 거래일 행. 5거래일 넘게 비면 None."""
    for i, r in enumerate(rows):
        if r[0] >= d:
            return r if r[0] <= _plus(d, 7) else None
    return None


def _plus(d, days):
    return (datetime.strptime(d, "%Y-%m-%d") + timedelta(days=days)).date().isoformat()


def _shift(d, years):
    return f"{int(d[:4]) - years}{d[4:]}"


def history(annual, d, fin=False):
    """d 시점에 알 수 있던 5년치 품질 지표. 각 시점마다 그때 공시된 값만 쓴다.
    fin=True(금융주: ROIC가 안 나오는 종목)는 ROIC 대신 ROE, FCF 대신 순이익, 영업이익률 대신 순이익률로 같은 문턱을 적용한다."""
    fs = [fundamentals.features(annual, _shift(d, k)) for k in range(5)]
    if fin:
        roics = [fundamentals.roe_of(annual, _shift(d, k)) for k in range(5)]
        fcfs = [fundamentals.pick(annual.get("ni"), _shift(d, k)) for k in range(5)]
    else:
        roics = [f["roic"] for f in fs]
        fcfs = [f["fcf"] for f in fs]
    out = {"roic5min": min(roics) if all(r is not None for r in roics) else None,
           "fcf5min": min(fcfs) if all(x is not None for x in fcfs) else None,
           "revcagr3": None, "opm_chg3": None}
    r0, r3 = fundamentals.pick(annual.get("rev"), d), fundamentals.pick(annual.get("rev"), _shift(d, 3))
    if r0 and r3 and r0 > 0 and r3 > 0:
        out["revcagr3"] = (r0 / r3) ** (1 / 3) - 1
    o0, o3 = fundamentals.pick(annual.get("op"), d), fundamentals.pick(annual.get("op"), _shift(d, 3))
    if fin:
        o0, o3 = fundamentals.pick(annual.get("ni"), d), fundamentals.pick(annual.get("ni"), _shift(d, 3))
        f0, f3 = fundamentals.float_of(annual, d), fundamentals.float_of(annual, _shift(d, 3))
        if f0 and f3 and f0 > 0 and f3 > 0:   # 보험사: 매출 대신 플로트(보험금 준비금 + 미경과 보험료) 성장으로 같은 문턱을 본다
            out["revcagr3"] = (f0 / f3) ** (1 / 3) - 1
            out["ffloat"] = True
    if r0 and r3 and o0 is not None and o3 is not None and r0 > 0 and r3 > 0:
        out["opm_chg3"] = o0 / r0 - o3 / r3
    return out


def metrics(annual, rows, splits, d):
    """d 시점에 알 수 있는 값으로 품질, 가치 지표를 만든다. 못 구하면 None(추정 안 함)."""
    f = fundamentals.features(annual, d)
    fin = False
    if f["roic"] is None:   # 금융주(보험, 은행)는 영업이익, 투하자본이 없어 ROIC가 안 나온다. ROE가 있으면 같은 문턱으로 ROE를 쓴다(2026-11-25 사용자 결정)
        roe = fundamentals.roe_of(annual, d)
        ni = fundamentals.pick(annual.get("ni"), d)
        if roe is not None and ni is not None:
            fin = True
            fd, fe = fundamentals.pick(annual.get("fdebt"), d), fundamentals.pick(annual.get("equity"), d)
            de = f["de"] if f["de"] is not None else (fd / fe if fd is not None and fe and fe > 0 else 0.0)   # 부채를 찾으면 그 값, 어느 태그에도 없으면 0(없는지 안 적은 건지 구분 불가)
            f = {"roic": roe, "fcf": ni, "de": de}
    sh = fundamentals.pick(annual.get("shares"), d)
    pb = price_before(rows, d)
    fcfy = noy = None
    mcap = 0
    if sh and sh > 0 and pb:
        factor = 1.0
        for sd, ratio in splits:
            if sd >= d:  # d 이후 분할은 공시 당시 주식수에 곱해 지금 기준으로 맞춘다
                factor *= ratio
        # pb[2]는 오늘 기준 분할 반영 종가. 공시 주식수는 당시 기준이라 factor를 곱한다.
        mcap = pb[2] * sh * factor
        if mcap > 0:
            if f["fcf"] is not None:
                fcfy = f["fcf"] / mcap
            op = fundamentals.pick(annual.get("ni" if fin else "op"), d)
            if op is not None and fin:
                noy = op / mcap
            elif op is not None:   # 세후 영업이익 수익률(NOPAT 수익률). 이익 기준으로 싼 정도(PER의 역수와 비슷하지만 빚 영향을 덜 받는다)
                noy = op * (1 - fundamentals.TAX) / mcap
    return {**f, "fcfy": fcfy, "noy": noy, "mcap": mcap if (sh and sh > 0 and pb and mcap > 0) else None, **(lambda h: {"fin": (("float" if h.get("ffloat") else True) if fin else False), **h})(history(annual, d, fin))}


def load_berkshire(data_dir):
    """분기별 버크셔 보유 티커. 공시가 공개된 뒤(first_public_at)부터만 알 수 있는 정보로 취급한다.
    반환: [(공개일, {티커})] 오름차순. CUSIP-티커 매핑은 백테스트 때 만든 figi.json을 쓴다."""
    import csv
    base = Path(data_dir)
    figi_path = base / "cache" / "figi.json"
    if not figi_path.exists():
        return []
    figi = json.loads(figi_path.read_text())
    by = {}
    with open(base / "out" / "positions.csv", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["put_call"]:
                continue
            tk = figi.get(r["cusip"])
            if tk:
                by.setdefault((r["period"], r["first_public_at"][:10]), set()).add(tk.replace("/", "-").replace(".", "-").upper())
    return sorted((pub, s) for (_, pub), s in by.items())


def held_at(berk, d):
    last = None
    for pub, tks in berk:
        if pub < d:
            last = tks
    return last


def hold_return(rows, d0, d1):
    a, b = entry(rows, d0), entry(rows, d1)
    if not a or not b or a[0] == b[0] or a[1] <= 0:
        return None
    return b[1] / a[1] - 1


def buffett_step(hold, scored, br):
    """S6 한 분기. 점수표를 계속 통과하는 보유 종목은 들고 가고, 빈 자리만 싼 우량주로 채운다. 못 채우면 SPY."""
    keep = [t for t in hold if t in scored and _scorecard_ok(scored[t])]
    cands = sorted((t for t, m in scored.items() if t not in keep and _scorecard_ok(m) and m["fcfy"] >= MIN_FCFY),
                   key=lambda t: -scored[t]["fcfy"])
    new = keep + cands[:max(0, SLOTS - len(keep))]
    buys = len(new) - len(keep)
    ret = (sum(scored[t]["ret"] for t in new) + (SLOTS - len(new)) * br) / SLOTS - COST * buys / SLOTS
    return new, ret


BUFFETT2 = "S9 버핏 선정 조건 근사(S6에 확신 3/5 이상, 만점 후보 12종목, 빈칸 SPY; 계좌 재생 아님)"
EXTRA_MAX = 12


def _conv(m):
    """모의투자 확신 점수(paper.CONV_CHECKS)와 같은 5개 항목. 값이 없으면 못 채운 것으로 센다."""
    return sum((m.get("fcfy") is not None and m["fcfy"] >= 0.05, m.get("de") is not None and m["de"] <= 1.0,
                m.get("revcagr3") is not None and m["revcagr3"] >= 0.05, m.get("opm_chg3") is not None and m["opm_chg3"] >= 0,
                m.get("roic5min") is not None and m["roic5min"] >= 0.10))


def buffett_step2(hold, scored, br):
    """분기 선정 조건 근사. 실제 계좌 재생은 replay를 사용한다. 점수표를 계속 통과하는 보유는 유지, 기본 8자리는 확신 3/5 이상 후보로, 8자리가 차도 확신 5/5 후보는 12종목까지 더한다."""
    keep = [t for t in hold if t in scored and _scorecard_ok(scored[t])]
    ok = sorted((t for t, m in scored.items() if t not in keep and _scorecard_ok(m) and m["fcfy"] >= MIN_FCFY and _conv(m) >= 3),
                key=lambda t: -scored[t]["fcfy"])
    new = keep + ok[:max(0, SLOTS - len(keep))]
    for t in ok:
        if len(new) >= EXTRA_MAX:
            break
        if t not in new and _conv(scored[t]) == 5:
            new.append(t)
    buys = len(set(new) - set(keep))
    slots = max(SLOTS, len(new))
    ret = (sum(scored[t]["ret"] for t in new) + (slots - len(new)) * br) / slots - COST * buys / slots
    return new, ret


def variant_series(snaps, n, k):
    """ROIC 12% 이상, FCF 흑자 중 ROIC 상위 n개. k분기마다만 교체하고 새로 산 종목에만 비용을 뺀다."""
    picks, out = [], []
    for i, (_, scored, rets) in enumerate(snaps):
        buys = 0
        if i % k == 0:
            ok = sorted(((t, m["roic"]) for t, m in scored.items()
                         if m["roic"] is not None and m["fcf"] is not None and m["roic"] >= 0.12 and m["fcf"] > 0),
                        key=lambda x: -x[1])
            new = [t for t, _ in ok[:n]]
            buys = len(set(new) - set(picks))
            picks = new
        rs = [rets[t] for t in picks if t in rets]
        out.append(sum(rs) / len(rs) - COST * buys / len(picks) if rs else None)
    return out


def walk_forward(series, bench):
    """매년(4분기마다) 직전 LOOKBACK분기 복리 초과수익이 가장 큰 변형을 골라 그 해에 쓴다. 미래 값은 안 본다."""
    out, chosen = [], None
    for i in range(len(bench)):
        if i < LOOKBACK:
            out.append((None, None))
            continue
        if (i - LOOKBACK) % 4 == 0:
            best, bv = None, None
            for name, ser in series.items():
                win = ser[i - LOOKBACK:i]
                bw = bench[i - LOOKBACK:i]
                if any(x is None for x in win) or any(b is None for b in bw):
                    continue
                a = b = 1.0
                for x, y in zip(win, bw):
                    a *= 1 + x
                    b *= 1 + y
                if bv is None or a - b > bv:
                    best, bv = name, a - b
            chosen = best
        out.append((series[chosen][i], chosen) if chosen else (None, None))
    return out


def capw_return(rule, scored):
    """시총 가중 규칙의 한 분기 수익률과 편입 종목. 시총을 못 구한 종목은 뺀다. 비용은 다른 규칙과 같게 뺀다."""
    ok = [(t, m) for t, m in scored.items() if m.get("mcap") and rule["filter"](m)]
    tot = sum(m["mcap"] for _, m in ok)
    if not ok or tot <= 0:
        return None, []
    ret = sum(m["mcap"] * m["ret"] for _, m in ok) / tot - COST
    return ret, [t for t, _ in sorted(ok, key=lambda x: -x[1]["mcap"])]


def select(rule, scored):
    ok = [(t, m) for t, m in scored.items() if rule["filter"](m)]
    if rule.get("combo"):   # 합산 순위: 항목별로 큰 순서대로 등수를 매겨 더하고, 합이 작은 순서로 뽑는다
        score = {t: 0 for t, _ in ok}
        for k in rule["combo"]:
            for i, (t, _) in enumerate(sorted(ok, key=lambda x: -x[1][k])):
                score[t] += i
        ok.sort(key=lambda x: score[x[0]])
        return [t for t, _ in ok[:rule["n"]]]
    ok.sort(key=lambda x: -rule["rank"](x[1]))
    return [t for t, _ in ok[:rule["n"]]]


def run(universe, annuals, prices, bench, berk=(), open_out=None, insider=None, members=None, all_detail=False):
    """annuals: {티커: 연간 재무}, prices: {티커: (rows, splits)}, bench: SPY rows."""
    dates = rebalance_dates(FIRST, bench[-1][0])
    extended = bool(dates) and dates[-1] < bench[-1][0]
    if extended:
        dates = dates + [bench[-1][0]]   # 마지막 분기 첫날 이후 아직 안 끝난 구간. 통계엔 안 넣고 현재 후보 뽑는 데만 쓴다
    periods, hold, hold2, snaps = [], [], [], []
    for d0, d1 in zip(dates, dates[1:]):
        br = hold_return(bench, d0, d1)
        if br is None:
            continue
        scored, allr, rets = {}, [], {}
        mem = members(d0) if members is not None else None   # 그 시점 실제 구성 종목만(미래 편입 종목 배제)
        for t in universe:
            if t not in prices or (mem is not None and t not in mem):
                continue
            rows, spl = prices[t]
            r = hold_return(rows, d0, d1)
            if r is not None:
                allr.append(r)
                rets[t] = r
            if t in annuals and r is not None:
                held = held_at(berk, d0)
                scored[t] = {**metrics(annuals[t], rows, spl, d0), "mom": momentum(rows, d0), "nsi": share_change(annuals[t], spl, d0), "disc": discount_vs_own(annuals[t], rows, spl, d0), "ret": r, "held": (t in held) if held is not None else None}
                scored[t]["bby"] = -scored[t]["nsi"] if scored[t]["nsi"] is not None else None
                if insider is not None:   # 공시 제출일 이전 90일의 임원, 이사 공개시장 매수. 데이터를 못 받았으면 None(추정 안 함)
                    from . import insider as _ins
                    n_ins, v_ins = _ins.window_stats(insider.get(t), d0)
                    scored[t]["ins_n"] = n_ins
                    scored[t]["ins_ratio"] = (v_ins / scored[t]["mcap"]) if scored[t].get("mcap") else None
        row = {"date": d0, "bench": br, "universe": sum(allr) / len(allr) if allr else None,
               "scored": len(scored), "rules": {}}
        hold, bret = buffett_step(hold, scored, br)
        row["rules"][BUFFETT] = {"n": len(hold), "ret": bret, "picks": list(hold)}
        hold2, bret2 = buffett_step2(hold2, scored, br)
        row["rules"][BUFFETT2] = {"n": len(hold2), "ret": bret2, "picks": list(hold2)}
        for name, rule in RULES.items():
            if rule.get("special"):
                continue
            if rule.get("capw"):
                cr, cp = capw_return(rule, scored)
                if cr is not None:
                    row["rules"][name] = {"n": len(cp), "ret": cr, "picks": cp[:30]}
                continue
            picks = select(rule, scored)
            if picks and len(picks) >= rule.get("min_n", 1):
                pr = [scored[t]["ret"] for t in picks]
                row["rules"][name] = {"n": len(picks), "ret": sum(pr) / len(pr) - COST, "picks": picks[:30]}
        periods.append(row)
        snaps.append((d0, scored, rets))
    if extended and periods and periods[-1]["date"] == dates[-2]:
        open_row, open_snap = periods.pop(), snaps.pop()
        attach_detail(open_row, open_snap[1])
        open_row["health"] = health_of(open_snap[1])   # 지금 분기 기준 전 종목 사업 상태(보유 종목이 후보에서 빠져도 사업 악화를 보려고)
        if open_out is not None:
            open_out.append(open_row)
    if all_detail:   # 엔진 재생 백테스트용: 엔진이 쓰는 S2, S5, S6 후보의 근거 수치를 모든 분기에 남긴다(파일이 커지지 않게 이 3개 규칙만)
        for p, sn in zip(periods, snaps):
            attach_detail(p, sn[1], only=("S2", "S5", "S6"))
            p["health"] = health_of(sn[1])
    if periods:
        attach_detail(periods[-1], snaps[-1][1])
        periods[-1]["health"] = health_of(snaps[-1][1])   # 마지막 분기만(파일 크기 때문)
    series = {f"V ROIC 상위 {n}, {k}분기마다 교체": variant_series(snaps, n, k) for n, k in VARIANTS}
    for name, ser in series.items():
        for p, x in zip(periods, ser):
            if x is not None:
                p["rules"][name] = {"n": 0, "ret": x, "picks": []}
    for p, (x, who) in zip(periods, walk_forward(series, [p["bench"] for p in periods])):
        if x is not None:
            p["rules"][WF] = {"n": 0, "ret": x, "picks": [who]}
    return periods


def stats(xs):
    n = len(xs)
    if n < MIN_PERIODS:
        return {"periods": n, "mean": None, "t": None, "hit": None}
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return {"periods": n, "mean": m, "t": (m / (sd / math.sqrt(n))) if sd > 0 else None,
            "hit": sum(1 for x in xs if x > 0) / n}


def blocks(periods, name, key, n):
    """n분기씩 겹치지 않게 묶어 복리 초과수익을 낸다. 중간에 비는 분기가 있으면 그 묶음은 버린다."""
    out = []
    for i in range(0, len(periods) - n + 1, n):
        grp = periods[i:i + n]
        if any(p["rules"].get(name) is None or p[key] is None for p in grp):
            continue
        a = b = 1.0
        for p in grp:
            a *= 1 + p["rules"][name]["ret"]
            b *= 1 + p[key]
        out.append((grp[0]["date"], a - b))
    return out


def evaluate(periods):
    out = []
    for name in RULES:
        for label, key in (("SPY 대비", "bench"), ("유니버스 평균 대비", "universe")):
            for hz, n in (("분기", 1), ("1년", 4), ("3년", 12)):
                bl = blocks(periods, name, key, n)
                a, b = stats([x for d, x in bl if d < SPLIT]), stats([x for d, x in bl if d >= SPLIT])
                ok = b["mean"] is not None and b["t"] is not None and b["mean"] > 0 and b["t"] >= 2
                out.append({"rule": name, "vs": label, "horizon": hz, "train": a, "test": b,
                            "verdict": "PASS" if ok else ("판정불가" if b["mean"] is None else "FAIL")})
    for name in RULES:
        for label, key in (("SPY 대비", "bench"), ("유니버스 평균 대비", "universe")):
            xs = [p["rules"][name]["ret"] - p[key] for p in periods
                  if p["date"] < HOLDOUT_END and p["rules"].get(name) and p[key] is not None]
            st = stats(xs)
            ok = st["mean"] is not None and st["t"] is not None and st["mean"] > 0 and st["t"] >= 2
            out.append({"rule": name, "vs": label, "horizon": "홀드아웃2011-13", "train": {"periods": 0, "mean": None, "t": None, "hit": None},
                        "test": st, "verdict": "PASS" if ok else ("판정불가" if st["mean"] is None else "FAIL")})
    return out


def cagr(periods, name, key=None):
    """전체 기간 연복리. key가 없으면 규칙 자체, 있으면 그 기준(bench, universe)."""
    v, n = 1.0, 0
    for p in periods:
        r = p["rules"].get(name, {}).get("ret") if key is None else p[key]
        if r is None:
            continue
        v *= 1 + r
        n += 1
    return (v ** (4 / n) - 1) if n else None


def fmt(x, pct=True):
    return "-" if x is None else (f"{x * 100:+.1f}%" if pct else f"{x:.2f}")


def _cache_path(kind, t):
    import os
    base = os.environ.get("MOATRADAR_CACHE")
    if not base:
        return None
    Path(base).mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d" if kind == "p" else "%Y%m")
    return Path(base) / f"{kind}_{t}_{stamp}.json.gz"


def _cached(kind, t, fn):
    """가격은 하루, 재무는 한 달 안이면 저장본을 쓴다. 저장본이 없거나 깨졌으면 새로 받는다."""
    import gzip
    p = _cache_path(kind, t)
    if p and p.exists():
        try:
            return json.loads(gzip.decompress(p.read_bytes()).decode("utf-8"))
        except Exception:
            pass
    v = fn()
    if p:
        p.write_bytes(gzip.compress(json.dumps(v).encode("utf-8")))
    return v


def main(data_dir, universe_name="sp500", pit=False):
    uni = load_universe(universe_name)
    members = None
    if pit:
        if universe_name != "sp500":
            raise RuntimeError("시점 보정은 sp500만 지원")
        with urllib.request.urlopen(urllib.request.Request(WIKI["sp500"][0], headers=UA), timeout=30) as r:
            page = r.read().decode("utf-8")
        added = parse_added_dates(page)
        cur_set = set(uni)
        try:
            changes = parse_changes(page)
            if len(changes) < 100:
                raise RuntimeError(f"변경 이력이 너무 적음({len(changes)}건)")
        except Exception as ex:   # 변경 표를 못 읽어도 편입일만으로 '미래 편입 배제'는 된다. 제외 종목 복원은 못 한다
            print(f"[screen] 변경 이력 못 읽음, 편입일만 사용: {ex}")
            changes = []
        removed = {r for d, a_, r in changes if r and d >= "2010-01-01"} - cur_set
        uni = sorted(cur_set | removed)
        members = lambda d0, _c=cur_set, _a=added, _ch=changes: members_pit(_c, _a, _ch, d0)
        lo, hi = (470, 530) if changes else (250, 530)
        for chk in ("2011-01-01", "2016-01-01", "2021-01-01"):   # 표를 잘못 읽었으면 복원 명단 크기가 이상해진다
            n_chk = len(members(chk))
            print(f"[screen] {chk} 시점 복원 명단 {n_chk}개")
            if not lo <= n_chk <= hi:
                raise RuntimeError(f"{chk} 시점 복원 명단이 {n_chk}개. 표를 잘못 읽은 듯")
        print(f"[screen] 시점 보정: 편입일 {sum(1 for v in added.values() if v)}개, 변경 {len(changes)}건, 중간 제외 {len(removed)}개 추가")
    ciks = fundamentals.load_cik_map()
    annuals, prices, miss_f, miss_p = {}, {}, [], []
    from concurrent.futures import ThreadPoolExecutor

    def _get_price(t):
        try:
            v = _cached("p", t, lambda: fetch(t))
            time.sleep(0.1)
            return t, v
        except Exception:
            return t, None
    with ThreadPoolExecutor(max_workers=4) as ex:   # 가격 수집만 4개씩 동시에(SEC 재무는 요청 간격 제한이 있어 그대로 한 줄로)
        for t, v in ex.map(_get_price, uni + ["SPY"]):
            if v is None:
                miss_p.append(t)
            else:
                prices[t] = v
    if "SPY" not in prices:
        raise RuntimeError("SPY 가격을 못 받음")
    for t in uni:
        cik = ciks.get(t)
        if cik is None:
            miss_f.append(t)
            continue
        try:
            annuals[t] = _cached("f2", t, lambda cik=cik: fundamentals.extract_annual(json.loads(
                edgar.http_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json").decode("utf-8"))))
        except Exception:
            miss_f.append(t)
    cur = []
    try:
        from . import insider as _insm
        ins, ins_miss = _insm.load(os.environ.get("MOATRADAR_CACHE") or str(Path(data_dir) / "cache"), first_year=2010)
        print(f"[screen] 내부자 매수 {len(ins)}개 티커, 못 받은 분기 {ins_miss}")
        if len(ins_miss) > 8:   # 너무 많이 빠지면 규칙 결과가 왜곡되므로 내부자 규칙은 계산하지 않는다
            ins = None
    except Exception as ex:
        print(f"[screen] 내부자 데이터 실패 {type(ex).__name__}: {ex}")
        ins = None
    periods = run(uni, annuals, prices, prices["SPY"][0], load_berkshire(data_dir), open_out=cur, insider=ins, members=members, all_detail=pit)
    res = evaluate(periods)
    lines = [f"유니버스 {universe_name} {len(uni)}개, 가격 못 받음 {len(miss_p)}개, 재무 못 받음 {len(miss_f)}개",
             f"시도한 규칙 {TRIALS}개, 접수 {SPLIT} 이전은 탐색, 이후는 검증, 분기 교체, 왕복비용 {COST * 100:.1f}%. "
             + ("시점 보정판: 각 분기 시작일에 실제로 S&P 500에 있던 종목만 후보. 상장폐지로 가격이 없는 종목은 빠져 생존편향이 일부 남는다."
              if pit else "유니버스는 현재 구성 종목이라 생존편향이 있어 결과가 부풀려진다.")]
    lines += fin_report(cur[0].get("health") if cur else None)
    for r in res:
        a, b = r["train"], r["test"]
        lines.append(f"{r['verdict']:6} {r['rule']} | {r['vs']} | {r['horizon']} | 탐색 {fmt(a['mean'])}(표본 {a['periods']}) | 검증 {fmt(b['mean'])} t={fmt(b['t'], False)}(표본 {b['periods']})")
    lines.append(f"전체기간 연복리: SPY {fmt(cagr(periods, '', 'bench'))}, 유니버스 평균 {fmt(cagr(periods, '', 'universe'))}")
    for name in RULES:
        lines.append(f"전체기간 연복리: {name[:30]} {fmt(cagr(periods, name))}")
    out = Path(data_dir) / "out"
    out.mkdir(parents=True, exist_ok=True)
    (out / (f"screen_{universe_name}_pit.json" if pit else f"screen_{universe_name}.json")).write_text(json.dumps(
        {"summary": res, "periods": periods, "current": cur[0] if cur else None, "miss_price": miss_p, "miss_fund": miss_f}, ensure_ascii=False, indent=1), encoding="utf-8")
    return lines
