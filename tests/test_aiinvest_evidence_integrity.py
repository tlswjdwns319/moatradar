import copy
import json
import tempfile
import unittest
from datetime import datetime, timezone

from moatradar.aiinvest import evidence as E, signals as S

AT = "2026-11-26T01:00:00+00:00"


def fact(val, start="2025-01-01", end="2025-12-31", form="10-K", filed="2026-02-20"):
    return dict(val=val, start=start, end=end, form=form, fp="FY", filed=filed, accn="0001-26-000001")


def facts(**tags):
    return {"cik": 1, "facts": {"us-gaap": {tag: {"units": {"USD": rows}} for tag, rows in tags.items()}}}


class EvidenceRegressionTests(unittest.TestCase):
    def test_aliases_choose_current_period_not_first_old_tag(self):
        j = facts(Revenues=[fact(10, "2023-01-01", "2023-12-31")],
                  RevenueFromContractWithCustomerExcludingAssessedTax=[fact(200)],
                  OperatingIncomeLoss=[fact(40)])
        p = E.parse_sec_facts(j, "MU", AT)[0]
        self.assertEqual(p["data"]["revenue"], 200)
        self.assertEqual(p["data"]["operating_income"] / p["data"]["revenue"], .2)
        self.assertEqual(p["published_at"], "2026-02-20")
        self.assertEqual(p["data"]["provenance"]["revenue"]["tag"], "RevenueFromContractWithCustomerExcludingAssessedTax")
        self.assertIn("000126000001", p["url"])

    def test_annual_rejects_quarter_and_unknown_duration(self):
        j = facts(Revenues=[fact(200), fact(999, "2025-10-01")],
                  OperatingIncomeLoss=[fact(30, "2024-01-01", "2024-12-31")])
        p = E.parse_sec_facts(j, "X", AT)[0]["data"]
        self.assertEqual(p["revenue"], 200)
        self.assertIsNone(p["operating_income"])
        self.assertIn("operating_income", p["missing_fields"])
        broken = fact(999)
        del broken["start"]
        self.assertEqual(E.parse_sec_facts(facts(Revenues=[broken]), "X", AT), [])

    def test_restated_same_period_uses_latest_filing(self):
        j = facts(Revenues=[fact(200), fact(210, filed="2026-03-20")])
        p = E.parse_sec_facts(j, "X", AT)[0]
        self.assertEqual(p["data"]["revenue"], 210)
        self.assertEqual(p["published_at"], "2026-03-20")

    def test_quarter_selects_ytd_not_latest_start(self):
        j = facts(Revenues=[fact(300, "2026-01-01", "2026-09-30", "10-Q"),
                            fact(100, "2026-07-01", "2026-09-30", "10-Q")],
                  NetCashProvidedByUsedInOperatingActivities=[fact(90, "2026-01-01", "2026-09-30", "10-Q")],
                  OperatingIncomeLoss=[fact(25, "2026-07-01", "2026-09-30", "10-Q")])
        p = E.parse_sec_extra(j, "X", AT)[0]["data"]["ytd"]
        self.assertEqual(p["revenue"]["val"], 300)
        self.assertEqual(p["cfo"]["start"], p["revenue"]["start"])
        self.assertNotIn("operating_income", p)

    def test_dart_missing_treasury_and_publication_not_invented(self):
        j = {"year": 2025, "fin_rows": [], "shares_rows": [
            {"se": "보통주", "istc_totqy": "1,000", "tesstk_co": "-", "stlm_dt": "2025-12-31"}]}
        p = E.parse_dart_facts(j, "X.KS", AT)[0]
        self.assertIsNone(p["data"]["treasury_shares"])
        self.assertIsNone(p["data"]["shares_outstanding"])
        self.assertIsNone(p["published_at"])
        j["shares_rows"][0].update(tesstk_co="0", rcept_no="20260320000123", rcept_dt="20260320")
        p = E.parse_dart_facts(j, "X.KS", AT)[0]
        self.assertEqual(p["data"]["shares_outstanding"], 1000)
        self.assertEqual(p["published_at"], "2026-03-20")
        self.assertTrue(p["url"].endswith("20260320000123"))

    def test_content_revisions_have_new_ids_but_retries_do_not(self):
        a = E.market_item("X", {"last_date": "2026-11-25", "last_close": 100}, AT)
        b = E.market_item("X", {"last_date": "2026-11-25", "last_close": 101}, AT)
        c = E.market_item("X", a["data"], "2026-11-26T02:00:00+00:00")
        self.assertNotEqual(a["source_id"], b["source_id"])
        self.assertEqual(a["source_id"], c["source_id"])

    def test_partial_retry_and_older_market_do_not_erase_sources(self):
        with tempfile.TemporaryDirectory() as root:
            now = datetime(2026, 11, 26, tzinfo=timezone.utc)
            a = E.market_item("X", {"last_date": "2026-11-25", "last_close": 100}, AT)
            b = E.market_item("X", {"last_date": "2026-11-24", "last_close": 99}, AT)
            for rows in ([a], [b], []):
                E.save_pack(root, "2026-11-26", E.build_pack("X", rows, now))
            self.assertEqual(set(E.known_ids(root)), {a["source_id"], b["source_id"]})
            self.assertEqual(E.known_ids(root)[a["source_id"]], a)

    def test_existing_source_cannot_be_mutated(self):
        with tempfile.TemporaryDirectory() as root:
            now = datetime(2026, 11, 26, tzinfo=timezone.utc)
            a = E.market_item("X", {"last_date": "2026-11-25", "last_close": 100}, AT)
            E.save_pack(root, "2026-11-26", E.build_pack("X", [a], now))
            changed = copy.deepcopy(a)
            changed["data"]["last_close"] = 999
            with self.assertRaises(ValueError):
                E.save_pack(root, "2026-11-26", E.build_pack("X", [changed], now))
            self.assertEqual(E.known_ids(root)[a["source_id"]]["data"]["last_close"], 100)


class RankRegressionTests(unittest.TestCase):
    def test_constant_is_undefined_and_ties_are_averaged(self):
        self.assertIsNone(S.spearman([1]*4, [1,2,3,4]))
        self.assertIsNone(S.spearman([1,2,3,4], [1]*4))
        self.assertEqual(S._rank([1,1,3,3]), [.5,.5,2.5,2.5])
        self.assertAlmostEqual(S.spearman([1,1,2,3], [1,2,3,4]), .9486832980505138)

    def test_tied_portfolio_boundary_is_not_ticker_selection(self):
        names = ["A", "B", "C", "D"]
        feats = {tk: {"s": 1} for tk in names}
        fw = dict(zip(names, [0, .1, .2, .3]))
        self.assertAlmostEqual(S._tail_mean(names, feats, fw, "s", 1, True), .15)
        self.assertAlmostEqual(S._tail_mean(names, feats, fw, "s", 1, False), .15)

    def test_pair_permutation_does_not_change_correlation(self):
        a, b = [1,1,2,3], [4,1,2,3]
        self.assertAlmostEqual(S.spearman(a,b), S.spearman(a[::-1],b[::-1]))
        with self.assertRaises(ValueError):
            S.spearman([1,2,3], [1,2])


if __name__ == "__main__":
    unittest.main()


def test_save_pack_keeps_first_news_and_still_rejects_changed_financial(tmp_path):
    import pytest
    from datetime import datetime, timezone
    from moatradar.aiinvest import evidence as E
    now = datetime(2026, 11, 26, 1, 0, tzinfo=timezone.utc)
    news1 = E.make_item("news", "NVDA", "https://x.example/a", "제목 하나", "https://x.example/a", None, now.isoformat())
    fin = E.make_item("financial", "NVDA", "k", "재무", None, "2026-01-25", now.isoformat(), {"revenue": 1})
    E.save_pack(str(tmp_path), "2026-11-26", E.build_pack("NVDA", [news1, fin], now))
    news2 = dict(news1, title="고쳐진 제목")
    E.save_pack(str(tmp_path), "2026-11-26", E.build_pack("NVDA", [news2], now))        # 거부하지 않고 처음 내용 유지
    kept = E.known_ids(str(tmp_path))[news1["source_id"]]
    assert kept["title"] == "제목 하나"
    bad = dict(fin, data={"revenue": 2})
    with pytest.raises(ValueError, match="financial NVDA"):
        E.save_pack(str(tmp_path), "2026-11-26", E.build_pack("NVDA", [bad], now))


def test_sec_tag_aliases_cover_known_gaps_and_prefer_primary_tag():
    from moatradar.aiinvest import evidence as E
    def row(val, filed="2026-03-01"):
        return {"form": "10-K", "fp": "FY", "start": "2025-01-27", "end": "2026-01-25", "val": val, "filed": filed, "accn": "0001-26-000001"}
    facts = {"cik": 1, "facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [row(100)]}},
        "PaymentsToAcquireProductiveAssets": {"units": {"USD": [row(6)]}},                    # NVDA형: 설비투자가 이 별칭에만 있다
        "ProfitLoss": {"units": {"USD": [row(23)]}}, "NetIncomeLoss": {"units": {"USD": [row(20)]}},   # 둘 다 있으면 NetIncomeLoss가 우선
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": {"units": {"USD": [row(80)]}}}}}
    d = E.parse_sec_facts(facts, "X", "2026-11-26T00:00:00+00:00")[0]["data"]
    assert d["capex"] == 6 and d["net_income"] == 20 and d["equity"] == 80 and "capex" not in d["missing_fields"]
    assert d["provenance"]["capex"]["tag"] == "PaymentsToAcquireProductiveAssets" and d["provenance"]["net_income"]["tag"] == "NetIncomeLoss"
    only = {"cik": 1, "facts": {"us-gaap": {"Revenues": {"units": {"USD": [row(100)]}}, "ProfitLoss": {"units": {"USD": [row(23)]}}}}}
    assert E.parse_sec_facts(only, "X", "2026-11-26T00:00:00+00:00")[0]["data"]["net_income"] == 23       # AVGO형: NetIncomeLoss가 오래됐거나 없을 때 대체


def test_stale_cover_share_count_is_not_published():
    """CMCSA처럼 dei 주식수가 2009년에서 멈춘 경우, 옛 값을 현재 주식수로 싣지 않는다."""
    def facts(end):
        return {"facts": {"dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
            {"val": 2063073161, "end": end, "filed": end, "form": "10-K", "accn": "0-0-0"}]}}}}}

    assert E.parse_sec_extra(facts("2009-12-31"), "X", AT) == []
    fresh = E.parse_sec_extra(facts(AT[:10]), "X", AT)[0]["data"]
    assert fresh["shares_outstanding"] == 2063073161
