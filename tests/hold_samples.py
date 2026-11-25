"""앱(GPT)이 보유등급, 매수등급, D/F 배지, 자료 누락, 매도 완료 표시를 확인할 때 쓰는 표본 summary를 만든다.
실제 코드(mark_account)로 만든 값이라 필드 이름과 모양이 실제 summary와 같다. 갱신: python tests/hold_samples.py --write"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from moatradar import paper as P  # noqa: E402

OK = {"roic": 0.20, "roic5min": 0.15, "de": 0.5, "revcagr3": 0.10, "opm_chg3": 0.0, "fcf5pos": True, "fcfy": 0.07}


def _ledger(positions, dropped=None, force=None, sold=None):
    prices = {t: 10.0 for t in positions}
    prices.update({"VOO": 100.0})
    led = P.new_ledger("2026-11-01", prices, None)
    for t, kind in positions.items():
        led["positions"][t] = {"qty": 1.0, "avg_cost": 10.0, "kind": kind, "first": "2026-11-02", "last": "2026-11-02", "opened": "2026-11-02"}
    led["dropped"] = dict(dropped or {})
    led["force_sell"] = dict(force or {})
    for t, reason in (sold or {}).items():
        led["trades"].append({"date": "2026-11-25", "ticker": t, "side": "SELL", "qty": 1.0, "price": 10.0, "reason": reason, "strategy": "", "pnl_usd": 0.5, "pnl_pct": 0.05})
    return led, prices


def _summary(mode, positions, dets, dropped=None, force=None, sold=None, waits=None):
    led, prices = _ledger(positions, dropped, force, sold)
    led["waiting"] = dict(waits or {})
    holds = {t: P.hold_grade_detail(d, "2026-10-01") for t, d in dets.items() if P.hold_grade_detail(d, "2026-10-01")}
    grades = {t: P.grade_detail(d) for t, d in dets.items() if P.grade_detail(d)}
    now = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
    s = P.mark_account(led, prices, "2026-11-25", now, 1300.0, None, mode, dets, None, grades, holds, mode == "buffett", mode)
    keep = ("account", "date", "grade_scheme", "grades", "hold_scheme", "hold_legend", "hold_grades", "hold_sells_on_warning", "sell_states", "sell_legend", "recent_trades")
    return {k: s[k] for k in keep if k in s} | {"positions": [p["ticker"] for p in s["positions"]]}


def swap_case(hour_utc=23):
    """GPT 재현 사례: 버핏 8칸이 꽉 찼고 H0~H7은 FCF 수익률 3%로 비싸졌고(180일 넘게 보유) 만점 후보 NEW는 12%.
    advance_account -> mark_account 실제 조합으로 만든다. hour_utc가 매매 시간(15~21시 UTC) 밖이면 교체 판단은 실행되지 않고 표시만 한다."""
    names = [f"H{i}" for i in range(8)]
    prices = {t: 10.0 for t in names + ["NEW"]}
    prices["VOO"] = 100.0
    led = P.new_ledger("2025-01-01", prices, None)
    for t in names:
        led["positions"][t] = {"qty": 1.0, "avg_cost": 10.0, "kind": None, "first": "2025-01-02", "last": "2025-01-02", "opened": "2025-01-01"}
    dets = {t: dict(OK, fcfy=0.03) for t in names}
    dets["NEW"] = dict(OK, fcfy=0.12)
    picks, allow = ["NEW"], {"NEW": (True, "")}
    now = datetime(2026, 11, 25, hour_utc, 0, tzinfo=timezone.utc)
    P.advance_account(led, "buffett", picks, prices, allow, "2026-11-25", now, None, True, dets=dets)
    holds = {t: P.hold_grade_detail(d, "2026-10-01") for t, d in dets.items()}
    s = P.mark_account(led, prices, "2026-11-25", now, None, None, "buffett", dets, None, {}, holds, True, "buffett", (picks, allow))
    return led, s


def build():
    base_dets = {"DDD": OK, "FFF": OK, "NNN": OK, "MMM": dict(OK, roic5min=None), "MDE": dict(OK, de=None), "ZZZ": dict(OK, roic=5.0)}   # MMM 자료 누락(미평가, 배지 없음), MDE 부채비율 없음(ROIC를 못 믿어 F), ZZZ ROIC 신뢰 불가
    buf_dets = {"BDD": dict(OK, de=1.8), "BFF": dict(OK, de=2.5), "BOK": OK, "BMM": dict(OK, roic5min=None), "BCC": {"roic": 0.03, "de": None}}   # BCC 자료 일부 누락이어도 매도 조건 경고
    return {
        "_note": "표본 데이터. D 관찰, F 매도 대기, 배지 없음, 자료 누락(미평가), ETF와 금과 SGOV 라벨, 매도 완료(recent_trades의 SELL)를 포함한다. D 경계 폭은 검증된 투자 기준이 아닌 표시용 설정이다.",
        "base": _summary("base", {"DDD": None, "FFF": None, "NNN": None, "MMM": None, "MDE": None, "ZZZ": None, "VOO": "etf", "GLD": "etf", "SGOV": "etf"}, base_dets,
                         dropped={"DDD": 48, "FFF": 60, "NNN": 3}, sold={"OLD": "엔진 선정에서 60거래일 연속 탈락해서 매도"}, waits={"NNN": "대기: 추가매수 간격(14일)"}),
        "buffett": _summary("buffett", {"BDD": None, "BFF": None, "BOK": None, "BMM": None, "BCC": None, "VOO": "etf"}, buf_dets,
                            force={"BFF": "사업 악화: 부채비율 2.5배"}, sold={"OLD2": "사업 악화: ROIC 3%"}),
        "buffett_swap_offhours": {k: v for k, v in swap_case(23)[1].items() if k in ("sell_states", "sell_legend", "recent_trades")},
    }


if __name__ == "__main__":
    out = Path(__file__).parent / "fixtures" / "hold_sell_samples.json"
    if "--write" in sys.argv:
        out.write_text(json.dumps(build(), ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        print("wrote", out)
    else:
        print(json.dumps(build(), ensure_ascii=False, indent=1, sort_keys=True))
