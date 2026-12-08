import json
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

from moatradar import edgar
from moatradar.aiinvest import dart, evidence as E, run


class DartOutageTests(unittest.TestCase):
    def _run(self, corp_codes):
        seen = {}

        def collect(ticker, market, fetchers, now):
            seen[ticker] = set(fetchers)
            return {"ticker": ticker, "items": []}, []

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, {"AIROOT": d, "DART_API_KEY": "x"}), \
                mock.patch.object(edgar, "http_get", return_value=json.dumps({"0": {"ticker": "AAPL", "cik_str": 320193}}).encode()), \
                mock.patch.object(run, "_watch_tickers", return_value=["000660.KS", "005930.KS", "AAPL"]), \
                mock.patch.object(dart, "corp_codes", side_effect=corp_codes) as cc, \
                mock.patch.object(E, "collect", side_effect=collect), \
                mock.patch.object(E, "save_pack"):
            code = run.evidence_main()
        return code, seen, cc.call_count

    def test_corp_code_timeout_does_not_abort_other_collection(self):
        code, seen, calls = self._run(urllib.error.URLError("timed out"))
        self.assertEqual(code, 0)
        self.assertEqual(set(seen), {"000660.KS", "005930.KS", "AAPL"})
        self.assertIn("facts", seen["AAPL"])
        self.assertEqual(seen["005930.KS"], {"summary", "news"})
        self.assertEqual(calls, 3)  # 3회 시도 후 종목마다 다시 부르지 않는다

    def test_corp_code_transient_timeout_recovers(self):
        code, seen, calls = self._run([urllib.error.URLError("timed out"), {"000660": "1", "005930": "2"}])
        self.assertEqual(code, 0)
        self.assertIn("kr_history", seen["000660.KS"])
        self.assertIn("kr_history", seen["005930.KS"])
        self.assertEqual(calls, 2)
