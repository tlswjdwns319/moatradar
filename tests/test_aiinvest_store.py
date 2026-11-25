import json
import os

from moatradar.aiinvest import ledger as L, store as S


def test_ledger_roundtrip_and_summary_fields(tmp_path):
    led = L.new_ledger("gpt")
    led["positions"]["NVDA"] = {"shares": 2.0, "avg_cost_krw": 100000.0, "market": "US", "currency": "USD"}
    led["cash_krw"] = 9_800_000.0
    S.save_ledger(str(tmp_path), led)
    assert S.load_ledger(str(tmp_path), "gpt") == led
    assert S.load_ledger(str(tmp_path), "claude")["cash_krw"] == L.SEED_KRW        # 없으면 새 장부
    s = S.summary({"gpt": led}, {"NVDA": 110000.0})
    a = s["accounts"]["gpt"]
    assert a["equity_krw"] == 10_020_000 and a["return_pct"] == 0.2 and a["positions"][0]["market"] == "US" and a["marks_missing"] == []
    os.makedirs(tmp_path / "decisions" / "gpt")
    (tmp_path / "decisions" / "gpt" / "a.json").write_text(json.dumps({"decision_id": "x"}), encoding="utf-8")
    assert S.load_decisions(str(tmp_path), "gpt") == [{"decision_id": "x"}]


def test_saved_fill_cannot_be_edited_in_amount_or_price_and_history_dedupes_by_date(tmp_path):
    import copy
    led = L.new_ledger("gpt")
    led["fills"].append({"fill_id": "fill-1", "amount_krw": 100.0, "price_krw": 10.0, "shares": 10.0, "ticker": "X", "date": "2026-11-27", "side": "buy"})
    S.save_ledger(str(tmp_path), led)
    forged = copy.deepcopy(led)
    forged["fills"][0]["amount_krw"] = 999999.0                      # fill_id는 그대로, 금액만 변조
    try:
        S.save_ledger(str(tmp_path), forged)
        assert False
    except ValueError as e:
        assert "변경 거부" in str(e)
    summ = {"accounts": {"gpt": {"equity_krw": 1, "return_pct": 0.1}}, "benchmarks": {"VOO": {"return_pct": 0.2}}}
    S.append_history(str(tmp_path), "2026-11-27", summ)
    pts = S.append_history(str(tmp_path), "2026-11-27", {"accounts": {"gpt": {"equity_krw": 2, "return_pct": 0.3}}})
    assert len(pts) == 1 and pts[0]["accounts"]["gpt"]["equity_krw"] == 2
