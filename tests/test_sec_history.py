from moatradar.aiinvest import evidence as ev


def _row(tag_end, start, val, accn, filed, form="10-K", fp="FY"):
    return {"start": start, "end": tag_end, "val": val, "accn": accn, "filed": filed, "form": form, "fp": fp}


def _facts(years, drop_capex_for=(), extra_rows=()):
    """years: [(start, end, cfo, capex, filed)] 최신이 마지막."""
    cfo, capex, rev, oi, ni = [], [], [], [], []
    for i, (s, e, c, x, filed) in enumerate(years):
        acc = f"0000000000-26-00000{i}"
        cfo.append(_row(e, s, c, acc, filed))
        if e not in drop_capex_for:
            capex.append(_row(e, s, x, acc, filed))
        rev.append(_row(e, s, 1000, acc, filed))
        oi.append(_row(e, s, 100, acc, filed))
        ni.append(_row(e, s, 80, acc, filed))
    g = {"NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": cfo + list(extra_rows)}},
         "PaymentsToAcquirePropertyPlantAndEquipment": {"units": {"USD": capex}},
         "Revenues": {"units": {"USD": rev}}, "OperatingIncomeLoss": {"units": {"USD": oi}},
         "NetIncomeLoss": {"units": {"USD": ni}}}
    return {"cik": 1234, "facts": {"us-gaap": g}}


Y = [("2022-01-01", "2022-12-31", 500, 50, "2023-02-10"), ("2023-01-01", "2023-12-31", 600, 60, "2024-02-10"),
     ("2024-01-01", "2024-12-31", 700, 70, "2025-02-10")]


def test_three_complete_years_latest_first_with_provenance():
    items = ev.parse_sec_history(_facts(Y), "T", "2026-11-27T00:00:00+00:00")
    assert [i["data"]["period_end"] for i in items] == ["2024-12-31", "2023-12-31", "2022-12-31"]
    for i in items:
        d = i["data"]
        assert d["missing_fields"] == ["equity", "assets", "liabilities"]
        for name in ("cfo", "capex"):
            p = d["provenance"][name]
            assert (p["start"], p["end"], p["form"]) == (d["period_start"], d["period_end"], "10-K")
    assert len({i["source_id"] for i in items}) == 3


def test_first_item_matches_latest_only_parser():
    f = _facts(Y)
    assert ev.parse_sec_history(f, "T", "x")[0] == ev.parse_sec_facts(f, "T", "x")[0]


def test_missing_capex_year_is_not_filled():
    items = ev.parse_sec_history(_facts(Y, drop_capex_for=("2022-12-31",)), "T", "x")
    old = items[-1]["data"]
    assert old["capex"] is None and "capex" in old["missing_fields"]
    assert "capex" not in old["provenance"]


def test_fewer_than_three_years_returns_what_exists():
    assert len(ev.parse_sec_history(_facts(Y[1:]), "T", "x")) == 2
    assert ev.parse_sec_history({"facts": {"us-gaap": {}}}, "T", "x") == []


def test_quarterly_and_partial_period_rows_are_ignored():
    q = _row("2025-03-31", "2025-01-01", 999, "0000000000-26-000099", "2025-05-01", form="10-Q", fp="Q1")
    short = _row("2025-06-30", "2025-01-01", 999, "0000000000-26-000098", "2025-08-01")  # 10-K 형식이지만 180일
    items = ev.parse_sec_history(_facts(Y, extra_rows=[q, short]), "T", "x")
    assert [i["data"]["period_end"] for i in items] == ["2024-12-31", "2023-12-31", "2022-12-31"]


def test_duplicate_restated_value_uses_latest_filing_same_period():
    dup = _row("2023-12-31", "2023-01-01", 650, "0000000000-26-000077", "2025-02-10")
    items = ev.parse_sec_history(_facts(Y, extra_rows=[dup]), "T", "x")
    mid = [i for i in items if i["data"]["period_end"] == "2023-12-31"][0]["data"]
    assert mid["cfo"] == 650 and mid["provenance"]["cfo"]["accn"] == "0000000000-26-000077"
    assert mid["mixed_periods"] is False
