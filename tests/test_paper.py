import copy
import tempfile
import unittest
from pathlib import Path

from moatradar import paper

T0 = 1800000000
DAY = 86400


def bar(day, stamp, opening=100., closing=100.):
    return {"date": day, "open_time": stamp, "open": opening, "close": closing}


def market(days, a=None, spy=None, actions=None):
    return {"A": {"bars": a or days, "actions": actions or []},
            "SPY": {"bars": spy or days, "actions": []}}


def account():
    return paper.new_account({"fee_bps": 0., "slippage_bps": 0., "min_order_usd": .01,
                              "tranches": 1, "max_position_weight": 1.})


def order(a, weights, when):
    paper.queue(a, weights, when, {"strategy_version": paper.VERSION, "source_sha": "synthetic"})


class PaperBrokerTests(unittest.TestCase):
    def test_signal_never_fills_same_day_or_before_creation(self):
        a = account()
        first = [bar("2027-01-04", T0)]
        a, _ = paper.advance(a, market(first), T0 + 8 * 3600)
        order(a, {"A": 1.}, T0 + 8 * 3600)
        same, changed = paper.advance(a, market(first), T0 + 9 * 3600)
        self.assertFalse(changed)
        self.assertEqual(same["orders"], [])
        bars = first + [bar("2027-01-05", T0 + DAY, 110., 120.)]
        filled, _ = paper.advance(a, market(bars), T0 + DAY + 8 * 3600)
        self.assertAlmostEqual(filled["positions"]["A"]["quantity"], 10000 / 110)
        self.assertEqual(filled["orders"][0]["date"], "2027-01-05")
        self.assertGreater(filled["orders"][0]["open_time"], filled["orders"][0]["decision_at"])

    def test_missed_session_expires_instead_of_filling_old_open(self):
        a = account()
        order(a, {"A": 1.}, T0 - 1)
        bars = [bar("2027-01-04", T0), bar("2027-01-05", T0 + DAY)]
        a, _ = paper.advance(a, market(bars), T0 + DAY + 8 * 3600)
        self.assertEqual(a["orders"], [])
        self.assertEqual(a["notes"][-1]["status"], "EXPIRED_MISSED_SESSION")

    def test_missing_fill_price_is_atomic(self):
        a = account(); order(a, {"A": 1.}, T0 - 1)
        before = copy.deepcopy(a)
        with self.assertRaises(ValueError):
            paper.advance(a, {"SPY": {"bars": [bar("2027-01-04", T0)], "actions": []}}, T0 + 8 * 3600)
        self.assertEqual(a, before)

    def test_fees_slippage_fractional_shares_and_no_leverage(self):
        a = paper.new_account({"tranches": 1, "max_position_weight": 1.})
        order(a, {"A": 1.}, T0 - 1)
        a, _ = paper.advance(a, market([bar("2027-01-04", T0)]), T0 + 8 * 3600)
        self.assertGreaterEqual(a["cash"], -1e-7)
        self.assertLess(a["positions"]["A"]["quantity"], 100.)
        self.assertGreater(a["orders"][0]["fee"], 0)
        self.assertAlmostEqual(paper.summary(a)["excess"], 0.)
        self.assertLess(paper.summary(a)["return"], 0.)

    def test_sell_win_rate_is_after_costs_and_only_realized(self):
        a = account(); order(a, {"A": 1.}, T0 - 1)
        one = [bar("2027-01-04", T0)]
        a, _ = paper.advance(a, market(one), T0 + 8 * 3600)
        self.assertIsNone(paper.summary(a)["win_rate"])
        order(a, {}, T0 + 8 * 3600)
        two = one + [bar("2027-01-05", T0 + DAY, 110., 110.)]
        a, _ = paper.advance(a, market(two), T0 + DAY + 8 * 3600)
        s = paper.summary(a)
        self.assertAlmostEqual(s["realized_pnl"], 1000.)
        self.assertEqual(s["win_rate"], 1.)
        self.assertEqual(a["positions"], {})

    def test_split_preserves_basis_and_dividend_is_cash(self):
        a = account(); order(a, {"A": 1.}, T0 - 1)
        first = [bar("2027-01-04", T0)]
        a, _ = paper.advance(a, market(first), T0 + 8 * 3600)
        two = first + [bar("2027-01-05", T0 + DAY, 50., 50.)]
        actions = [{"date": "2027-01-05", "kind": "splits", "value": 2.}]
        a, _ = paper.advance(a, market(two, actions=actions), T0 + DAY + 8 * 3600)
        self.assertAlmostEqual(a["positions"]["A"]["quantity"], 200.)
        self.assertAlmostEqual(a["positions"]["A"]["cost"], 10000.)
        three = two + [bar("2027-01-06", T0 + 2 * DAY, 50., 50.)]
        actions += [{"date": "2027-01-06", "kind": "dividends", "value": 1.}]
        a, _ = paper.advance(a, market(three, actions=actions), T0 + 2 * DAY + 8 * 3600)
        self.assertAlmostEqual(a["cash"], 200.)
        self.assertAlmostEqual(paper.summary(a)["dividend_income"], 200.)
        repeat, changed = paper.advance(a, market(three, actions=actions), T0 + 2 * DAY + 9 * 3600)
        self.assertFalse(changed)
        self.assertEqual(repeat, a)

    def test_drawdown_uses_total_account_value(self):
        a = account(); order(a, {"A": 1.}, T0 - 1)
        one = [bar("2027-01-04", T0)]
        a, _ = paper.advance(a, market(one), T0 + 8 * 3600)
        two = one + [bar("2027-01-05", T0 + DAY, 80., 80.)]
        a, _ = paper.advance(a, market(two), T0 + DAY + 8 * 3600)
        self.assertAlmostEqual(paper.summary(a)["max_drawdown"], -.2)

    def test_invalid_targets_and_strategy_version_are_rejected(self):
        for weights in ({"A": 1.1}, {"A": -1.}, {"A": float("nan")}):
            with self.assertRaises(ValueError):
                order(account(), weights, T0)
        with self.assertRaises(ValueError):
            paper.queue(account(), {}, T0, {"strategy_version": "different"})

    def test_production_limits_and_four_step_entry(self):
        with self.assertRaises(ValueError):
            order(paper.new_account(), {"A": .2}, T0)
        a = paper.new_account({"fee_bps": 0., "slippage_bps": 0.})
        bars = []
        for i in range(4):
            order(a, {"A": .125}, T0 + i * DAY - 1)
            bars.append(bar(f"2027-01-0{i + 4}", T0 + i * DAY))
            a, _ = paper.advance(a, market(bars), T0 + i * DAY + 8 * 3600)
            self.assertAlmostEqual(a["positions"]["A"]["quantity"], (i + 1) * 3.125)
            self.assertEqual(a["orders"][-1]["buy_step"], i + 1)
        self.assertAlmostEqual(a["cash"], 8750.)

    def test_unfinished_bars_cannot_be_filled(self):
        a = account(); order(a, {"A": 1.}, T0 - 1)
        with self.assertRaises(ValueError):
            paper.advance(a, market([bar("2027-01-04", T0)]), T0 + 3600)

    def test_empty_report_does_not_invent_performance_or_win_rate(self):
        a = account()
        with tempfile.TemporaryDirectory() as temp:
            paper.write_report(Path(temp), a)
            text = (Path(temp) / "dashboard.html").read_text(encoding="utf-8")
            self.assertIn("표본 없음", text)
            self.assertIn("시작 전", text)
        self.assertEqual(paper.summary(a)["sessions"], 0)

    def test_dashboard_profit_red_loss_blue_and_position_details(self):
        a = account()
        a["cash"] = 9000.
        a["positions"] = {"A": {"quantity": 10., "cost": 1000., "buy_steps": 1}}
        with tempfile.TemporaryDirectory() as temp:
            for price, equity, css in ((110., 10100., "up"), (90., 9900., "down")):
                a["last_prices"] = {"A": price}
                a["curve"] = [{"date": "2027-01-04", "equity": equity, "benchmark": 10000., "cash": 9000.}]
                paper.write_report(Path(temp), a)
                text = (Path(temp) / "dashboard.html").read_text(encoding="utf-8")
                self.assertIn(f'class="{css} small"', text)
                self.assertIn("10.000000주", text)
                self.assertIn("투자 원금", text)
                self.assertNotIn("@@", text)


if __name__ == "__main__":
    unittest.main()
