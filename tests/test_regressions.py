"""Synthetic accounting and point-in-time regressions; no network or keys."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from moatradar import fundamentals, screen

GOOD = {"roic": .2, "roic5min": .15, "fcf5min": 1., "de": .5,
        "revcagr3": .05, "opm_chg3": 0., "fcfy": .08}


class AccountingRegressions(unittest.TestCase):
    def test_unchanged_shares_round_trip_has_zero_return(self):
        with patch.object(screen, "COST", 0.):
            state, first = screen.buffett_step({}, {"A": {**GOOD, "ret": 1.}}, 0.)
            self.assertAlmostEqual(state["A"], 2 / 9)
            state, second = screen.buffett_step(state, {"A": {**GOOD, "ret": -.5}}, 0.)
        self.assertAlmostEqual((1 + first) * (1 + second) - 1, 0.)
        self.assertAlmostEqual(state["A"], 1 / 8)

    def test_charge_entry_and_exit_but_no_holding_turnover(self):
        state, buy = screen.buffett_step({}, {"A": {**GOOD, "ret": 0.}}, 0.)
        self.assertAlmostEqual(buy, -screen.COST / 2 / 8)
        same, hold = screen.buffett_step(state, {"A": {**GOOD, "ret": 0.}}, 0.)
        self.assertAlmostEqual(hold, 0.)
        state2, sell = screen.buffett_step(same, {"A": {**GOOD, "roic": 0., "ret": 0.}}, 0.)
        self.assertAlmostEqual(sell, -same["A"] * screen.COST / 2)
        self.assertEqual(set(state2), {"__SPY__"})

    def test_missing_selected_price_invalidates_portfolio(self):
        state, ret = screen.buffett_step({}, {"A": {**GOOD, "ret": None}}, 0.)
        self.assertIsNone(ret)
        self.assertEqual(screen.buffett_step(state, {"A": {**GOOD, "ret": 0.}}, 0.), (None, None))

    def test_entry_selection_does_not_depend_on_exit_price(self):
        def row(v): return {"end": "2019-12-31", "filed": "2020-02-01", "val": v}
        annual = {k: [row(v)] for k, v in {"op": 100, "equity": 400, "debt": 100,
                   "cash": 0, "cfo": 100, "capex": 10, "shares": 10}.items()}
        bench = [("2020-03-31", 100., 100.), ("2020-04-01", 100., 100.), ("2020-07-01", 100., 100.)]
        past = [("2020-03-31", 10., 10.), ("2020-04-01", 10., 10.)]
        rule = next(k for k in screen.RULES if k.startswith("S2"))
        missing = screen.run(["A"], {"A": annual}, {"A": (past, [])}, bench)[-1]
        complete = screen.run(["A"], {"A": annual}, {"A": (past + [("2020-07-01", 1., 1.)], [])}, bench)[-1]
        self.assertEqual(missing["rules"][rule]["picks"], complete["rules"][rule]["picks"])
        self.assertIsNone(missing["rules"][rule]["ret"])
        self.assertEqual(missing["rules"][rule]["status"], "MISSING_PRICE")
        self.assertAlmostEqual(complete["rules"][rule]["ret"], -.902)
        variant = next(k for k in complete["rules"] if k.startswith("V "))
        self.assertAlmostEqual(complete["rules"][variant]["ret"], -.9001)

    def test_variant_holds_drifting_weights_and_fails_on_missing_price(self):
        scored = {"A": {"roic": .3, "fcf": 1.}}
        with patch.object(screen, "COST", 0.):
            returns = screen.variant_series([("a", scored, {"A": 1.}),
                                             ("b", scored, {"A": -.5})], 1, 4)
        self.assertAlmostEqual((1 + returns[0]) * (1 + returns[1]) - 1, 0.)
        missing = screen.variant_series([("a", scored, {"A": .1}),
                                         ("b", scored, {}), ("c", scored, {"A": .1})], 1, 4)
        self.assertEqual(missing[1:], [None, None])

    def test_cagr_never_stitches_across_unknown_periods(self):
        periods = [{"date": "2020-01-01", "bench": .1, "rules": {"x": {"ret": .2}}},
                   {"date": "2020-04-01", "bench": .1, "rules": {"x": {"ret": None}}}]
        self.assertIsNone(screen.cagr(periods, "x"))
        self.assertEqual(screen.blocks(periods, "x", "bench", 2), [])

    def test_missing_period_cannot_be_hidden_by_a_pass_on_other_periods(self):
        name = next(k for k in screen.RULES if k.startswith("S2"))
        periods = [{"date": f"2024-{i + 1:02d}-01", "bench": 0., "universe": 0.,
                    "rules": {name: {"ret": .1 + i / 1000, "status": "OK"}}} for i in range(8)]
        periods.append({"date": "2025-01-01", "bench": 0., "universe": 0.,
                        "rules": {name: {"ret": None, "status": "MISSING_PRICE"}}})
        results = [r for r in screen.evaluate(periods) if r["rule"] == name and r["horizon"] == "분기"]
        self.assertTrue(all(r["verdict"] == "INCOMPLETE" for r in results))


class AnnualRegressions(unittest.TestCase):
    def test_legacy_cache_is_refetched_before_use(self):
        facts = {"facts": {"us-gaap": {"OperatingIncomeLoss": {"units": {"USD": [
            {"start": "2024-01-01", "end": "2024-12-31", "filed": "2025-02-20",
             "form": "10-K", "fp": "FY", "val": 100}]}}}}}
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp)
            (p / "out").mkdir(); (p / "cache" / "facts").mkdir(parents=True)
            (p / "out" / "backtest.csv").write_text("ticker,observable_at\nA,2025-04-01\n")
            cached = p / "cache" / "facts" / "A.json"
            cached.write_text(json.dumps({"op": [{"end": "2024-12-31", "filed": "2025-02-20", "val": 25}]}))
            with patch.object(fundamentals, "load_cik_map", return_value={"A": 1}), patch.object(
                    fundamentals.edgar, "http_get", return_value=json.dumps(facts).encode()) as fetch:
                fundamentals.main(p)
            self.assertEqual(fetch.call_count, 1)
            saved = json.loads(cached.read_text())
            self.assertEqual(saved["schema_version"], 2)
            self.assertEqual(saved["annual"]["op"][0]["val"], 100)

    def test_quarterly_facts_inside_10k_are_not_annual(self):
        base = {"end": "2024-12-31", "filed": "2025-02-20", "form": "10-K", "fp": "FY"}
        items = [{**base, "start": "2024-01-01", "val": 100},
                 {**base, "start": "2024-10-01", "val": 25}, {**base, "val": 999}]
        facts = {"facts": {"us-gaap": {"OperatingIncomeLoss": {"units": {"USD": items}},
                                       "StockholdersEquity": {"units": {"USD": [{**base, "val": 500}]}}}}}
        annual = fundamentals.extract_annual(facts)
        self.assertEqual(fundamentals.pick(annual["op"], "2025-04-01"), 100)
        self.assertEqual(fundamentals.pick(annual["equity"], "2025-04-01"), 500)

    def test_53_week_year_allowed_and_short_transition_rejected(self):
        self.assertTrue(fundamentals._annual_duration({"start": "2023-12-31", "end": "2025-01-04"}))
        self.assertFalse(fundamentals._annual_duration({"start": "2024-07-01", "end": "2024-12-31"}))


class EncodingRegressions(unittest.TestCase):
    def test_source_upload_keeps_unicode_intact(self):
        root = Path(__file__).resolve().parents[1]
        for folder in ("moatradar", "tests"):
            for file in (root / folder).glob("*.py"):
                self.assertNotIn("\ufffd", file.read_text(encoding="utf-8"), str(file))


class HoldingsRegressions(unittest.TestCase):
    def test_amendments_add_to_latest_period_without_rewinding_it(self):
        def position(ticker):
            return {"cusip": ticker, "put_call": None, "share_type": "SH", "name": ticker,
                    "title": "COM", "shares": 10, "value_usd": 100}
        def filing(acc, period, when, tickers, amendment=False):
            return {"accession": acc, "period": period, "acceptance": when,
                    "form": "13F-HR/A" if amendment else "13F-HR",
                    "amendment_type": "NEW_HOLDINGS" if amendment else None,
                    "positions": [position(t) for t in tickers]}
        fs = [filing("q4", "2023-12-31", "2024-02-14T20:00:00Z", ["A"]),
              filing("q4a", "2023-12-31", "2024-03-01T20:00:00Z", ["B"], True),
              filing("q1", "2024-03-31", "2024-05-14T20:00:00Z", ["C"]),
              filing("old", "2023-12-31", "2024-06-01T20:00:00Z", ["D"], True)]
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            (base / "cache").mkdir(); (base / "filings").mkdir()
            (base / "cache" / "figi.json").write_text(json.dumps({t: t for t in "ABCD"}))
            for f in fs:
                (base / "filings" / (f["accession"] + ".json")).write_text(json.dumps(f))
            snapshots = screen.load_berkshire(base)
        self.assertEqual(screen.held_at(snapshots, "2024-02-15"), {"A"})
        self.assertEqual(screen.held_at(snapshots, "2024-03-02"), {"A", "B"})
        self.assertEqual(screen.held_at(snapshots, "2024-06-02"), {"C"})


if __name__ == "__main__":
    unittest.main()
