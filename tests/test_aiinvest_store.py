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
