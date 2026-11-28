import json

from moatradar.aiinvest import dart


def test_dart_history_joins_exact_annual_receipts_without_fabricating_dates(monkeypatch):
    latest = {"year": 2025, "fs_div": "CFS", "fin_rows": [
        {"rcept_no": "20260316000940"}, {"rcept_no": "20260318000011"},
    ], "shares_rows": [{"rcept_no": "20260316000940", "rcept_dt": "20260316"}]}
    monkeypatch.setattr(dart, "annual_facts", lambda *_: latest)
    monkeypatch.setattr(dart, "financials", lambda *_: (
        "000", "", [{"rcept_no": "20230314001160"}, {"rcept_no": "20230314000099"}]))
    looked_up = []

    def lookup(path, params):
        assert path == "list.json" and params["pblntf_detail_ty"] == "A001"
        year = params["bgn_de"][:4]
        looked_up.append(year)
        pairs = {"2026": [("20260316000940", "20260316"), ("20260318000011", "20260318"),
                          ("20260318000011", "20260319")],
                 "2023": [("20230314001160", "20230314"), ("20230314000100", "20230314")]}
        return json.dumps({"status": "000", "list": [
            {"rcept_no": receipt, "rcept_dt": day} for receipt, day in pairs[year]
        ]}).encode()

    monkeypatch.setattr(dart, "_get", lookup)
    current, older = dart.v2_history("corp", 2026)
    assert looked_up == ["2026", "2023"]
    assert current["fin_rows"][0]["rcept_dt"] == "20260316"
    assert older["fin_rows"][0]["rcept_dt"] == "20230314"
    assert "rcept_dt" not in current["fin_rows"][1]
    assert "rcept_dt" not in older["fin_rows"][1]
    assert current["shares_rows"] == latest["shares_rows"]
    assert "rcept_dt" not in latest["fin_rows"][0]

    def unavailable(*_):
        raise OSError("Unavailable")

    monkeypatch.setattr(dart, "_get", unavailable)
    assert dart.v2_history("corp", 2026)[0] == latest
