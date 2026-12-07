"""워치리스트가 상한을 넘으면 뒤쪽 종목은 증거가 조용히 안 모인다. 커밋된 파일이 상한 안인지 막는다."""
import glob
import json
import os

from moatradar.aiinvest import run

ROOT = os.path.join(os.path.dirname(__file__), "..")


def test_committed_watchlists_are_fully_collected():
    for path in glob.glob(os.path.join(ROOT, "ai", "research", "*", "watchlist.json")):
        acc = os.path.basename(os.path.dirname(path))
        tickers = json.load(open(path, encoding="utf-8"))["tickers"]
        assert len(tickers) <= run.WATCH_MAX, f"{acc}: {len(tickers)}개, 상한 {run.WATCH_MAX}"
        assert run.watchlist(os.path.join(ROOT, "ai"), acc) == set(tickers), acc
