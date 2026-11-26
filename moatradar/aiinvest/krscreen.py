"""한국 전체(코스피, 코스닥) 재무 스크리닝. 1단계는 DART 재무만으로 후보를 거르고, 2단계는 후보에 한해 시총(주식수 x 종가)을 붙여 가격 반영 여부를 본다.
이 결과는 매수 신호가 아니라 검증 대상 후보 목록이다. 네트워크 호출은 주입식이라 계산은 오프라인으로 시험한다.
한계: 단일 시점 재무(최근 사업보고서 3개 연도), 생존 편향, 금융업은 부채비율 정의가 달라 거른다, 일회성 이익과 회계 기준 차이를 걸러내지 못한다."""
import json
import os
import time

from . import krfin

MIN_REV = 50e9                 # 매출 500억원 미만은 제외
MAX_DE = 2.0
MIN_CAGR = 0.10
SUSPECT_FCF_YIELD = 0.25
FIN_WORDS = ("은행", "금융", "증권", "보험", "카드", "캐피탈", "지주", "리츠", "스팩", "기업인수목적")


def stage1_metrics(years, name=""):
    """krfin.extract/merge 결과(연도별 rev, op, equity, debt, cash, cfo, capex)에서 1단계 지표. 못 계산하면 None과 사유."""
    if any(w in (name or "") for w in FIN_WORDS):
        return None, "금융업 등 제외"
    ys = sorted(years)
    if len(ys) < 3:
        return None, "연도 부족"
    a, b = years[ys[-3]], years[ys[-1]]
    need = ("rev", "op", "equity", "debt", "cfo", "capex")
    if any(b.get(k) is None for k in need) or any(a.get(k) is None for k in ("rev", "op")):
        return None, "필수 항목 없음"
    if not (a["rev"] > 0 and b["rev"] >= MIN_REV and b["equity"] > 0):
        return None, "규모나 자본 기준 미달"
    cagr = (b["rev"] / a["rev"]) ** 0.5 - 1
    opm_b, opm_a = b["op"] / b["rev"], a["op"] / a["rev"]
    fcf = b["cfo"] - abs(b["capex"])
    m = {"year": ys[-1], "rev": b["rev"], "rev_cagr2": cagr, "opm": opm_b, "opm_chg2": opm_b - opm_a, "fcf": fcf, "fcf_margin": fcf / b["rev"],
         "de": b["debt"] / b["equity"], "cash": b.get("cash")}
    return m, None


def passes(m):
    return bool(m and m["rev_cagr2"] >= MIN_CAGR and m["opm"] > 0 and m["opm_chg2"] > 0 and m["fcf"] > 0 and m["de"] <= MAX_DE)


def rank_candidates(rows, top=40):
    """통과한 종목을 성장, 이익률 개선, FCF 마진의 순위 평균으로 정렬(정밀한 점수처럼 보이지 않게 순위만 쓴다)."""
    ok = [r for r in rows if passes(r["m"])]
    for key in ("rev_cagr2", "opm_chg2", "fcf_margin"):
        for n, r in enumerate(sorted(ok, key=lambda r: -r["m"][key])):
            r.setdefault("ranks", {})[key] = n + 1
    for r in ok:
        r["rank_avg"] = sum(r["ranks"].values()) / 3
    return sorted(ok, key=lambda r: r["rank_avg"])[:top]


def stage2(cands, shares_fn, price_fn, min_value_krw=5e8):
    """후보에 시총과 FCF 수익률, 가격 추이를 붙인다. 시총 = 보통주 발행총수에서 자기주식을 뺀 수 x 종가. 가격 반영 여부 판단은 사람이 읽을 수 있게 지표만 남긴다."""
    out = []
    for r in cands:
        e = dict(r)
        try:
            sh = shares_fn(r["code"], r["m"]["year"])
            px = price_fn(r["code"])
            e["shares_outstanding"], e["last_close"] = sh, px["last_close"]
            e["mcap"] = sh * px["last_close"]
            e["fcf_yield"] = r["m"]["fcf"] / e["mcap"]
            e["ret_12m"], e["ret_1m"], e["symbol"] = px.get("ret_12m"), px.get("ret_1m"), px.get("symbol")
            e["liquid"] = px.get("avg_dollar_vol20", 0) >= min_value_krw
            e["data_suspect"] = bool(e["fcf_yield"] > SUSPECT_FCF_YIELD)          # 시총 대비 현금흐름이 비정상적으로 크면 기회가 아니라 데이터 오류나 일회성을 먼저 의심한다
        except Exception as ex:
            e["stage2_error"] = type(ex).__name__
        out.append(e)
    return out


def _one(c, names, fin_fetch, year):
    try:
        years, used = {}, None
        for div in ("CFS", "OFS"):
            status, rows = fin_fetch(c, year, div)
            if rows:
                years, used = krfin.extract(rows, year), div
                break
        m, why = stage1_metrics(years, names.get(c, "")) if years else (None, "재무 없음")
        return {"m": m, "err": why, "div": used}
    except Exception as e:
        return {"m": None, "err": type(e).__name__}


def run_stage1(codes, names, fin_fetch, state, year, budget_s=900, now=time.time, workers=1):
    """state: {code: {"m":..., "err":...}}. 이미 처리한 종목은 건너뛰고 시간 예산 안에서 이어서 처리한다(하루 호출 한도 때문에 여러 번에 나눠 돌 수 있다).
    workers가 1보다 크면 묶음 단위로 병렬 호출하고, 묶음 사이에서만 예산을 확인한다."""
    from concurrent.futures import ThreadPoolExecutor
    t0 = now()
    todo = [c for c in codes if c not in state]
    done = 0
    step = 1 if workers <= 1 else workers * 4
    for i in range(0, len(todo), step):
        if now() - t0 > budget_s:
            break
        chunk = todo[i:i + step]
        if workers > 1:
            with ThreadPoolExecutor(max_workers=workers) as ex:
                res = list(ex.map(lambda c: _one(c, names, fin_fetch, year), chunk))
        else:
            res = [_one(c, names, fin_fetch, year) for c in chunk]
        for c, r in zip(chunk, res):
            state[c] = r
            done += 1
    return done


def save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, path)


def common_shares(rows):
    """주식 총수 현황 행에서 보통주 발행총수와 자기주식을 고른다. '보통주' 표기 변형을 허용하고, 없으면 종류 구분이 하나뿐인 합계 행만 쓴다. 못 고르면 ValueError."""
    def num(x):
        try:
            return float(str(x or 0).replace(",", ""))
        except ValueError:                                             # DART는 빈 값을 "-"로 준다
            return 0.0
    pick = [r for r in rows if "보통" in str(r.get("se", "")).replace(" ", "")]
    if not pick:
        pick = [r for r in rows if str(r.get("se", "")).replace(" ", "") in ("합계", "계")] if len(rows) <= 3 else []
    if not pick or num(pick[0].get("istc_totqy")) <= 0:
        raise ValueError("보통주 없음")
    issued, treas = num(pick[0].get("istc_totqy")), num(pick[0].get("tesstk_co"))
    if not 0 <= treas <= issued:
        raise ValueError("자기주식 이상")
    return issued - treas


def pick_price(code, fetch):
    """코스피(.KS)와 코스닥(.KQ)을 모두 시도해 주식(EQUITY) 형식만 인정한다. 같은 코드가 다른 시장에서 펀드 등 다른 상품으로 조회되는 오류를 막는다.
    둘 다 주식이면 거래대금이 큰 쪽을 쓴다. 하나도 못 고르면 ValueError."""
    got, last = [], None
    for suf in ("KS", "KQ"):
        try:
            s = dict(fetch(f"{code}.{suf}"))
            s["symbol"] = f"{code}.{suf}"
            if s.get("type") == "EQUITY":
                got.append(s)
            else:
                last = ValueError(f"{suf} 형식 {s.get('type')}")
        except Exception as e:
            last = e
    if not got:
        raise last or ValueError("시세 없음")
    return max(got, key=lambda s: s.get("avg_dollar_vol20") or 0)
