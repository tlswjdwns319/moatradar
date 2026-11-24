import importlib.util
from pathlib import Path
import unittest
spec=importlib.util.spec_from_file_location('chart_history',Path(__file__).parents[1]/'.github/scripts/update-chart-history.py')
mod=importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
class ChartHistoryTest(unittest.TestCase):
    def test_raw_close_not_dividend_adjusted_and_bad_values(self):
        data={'chart':{'result':[{'meta':{'currency':'USD'},'timestamp':[100,200,300,400,500], 'indicators':{'quote':[{'close':[10,None,-1,float('nan'),999]}], 'adjclose':[{'adjclose':[1,2,3,4,5]}]}}]}}
        got=mod.parse_chart(data,450)
        self.assertEqual([r['price'] for r in got['rows']],[10])
        self.assertEqual(got['currency'],'USD')
    def test_missing_price_fails_without_fake_history(self):
        data={'chart':{'result':[{'meta':{},'timestamp':[100], 'indicators':{'quote':[{'close':[None]}]}}]}}
        with self.assertRaises(ValueError):mod.parse_chart(data,200)
if __name__=='__main__':unittest.main()
