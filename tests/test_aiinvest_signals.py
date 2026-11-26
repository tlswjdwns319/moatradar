

def test_ai_chosen_watchlist_feeds_evidence_collection_but_bad_files_never_break_it(tmp_path):
    import json
    import os
    from moatradar.aiinvest import run as RUN
    ai = tmp_path / "ai" / "research"
    (ai / "claude").mkdir(parents=True)
    (ai / "gpt").mkdir(parents=True)
    json.dump({"tickers": ["MU", "VRT", "bad ticker!", "x" * 20, 5], "why": "공급 병목 가설을 공식 재무로 검증하려는 조사 대상"}, open(ai / "claude" / "watchlist.json", "w"))
    json.dump({"tickers": ["WMT"], "why": "짧음"}, open(ai / "gpt" / "watchlist.json", "w"))          # 이유가 없으면 무시
    out = RUN._watch_tickers(str(tmp_path / "data"), str(tmp_path / "ai"))
    assert out == ["MU", "VRT"]
    open(ai / "claude" / "watchlist.json", "w").write("{깨짐")
    assert RUN._watch_tickers(str(tmp_path / "data"), str(tmp_path / "ai")) == []
    json.dump({"tickers": [f"T{i}" for i in range(80)], "why": "상한 확인을 위한 아주 긴 목록 시험입니다"}, open(ai / "claude" / "watchlist.json", "w"))
    assert len(RUN._watch_tickers(str(tmp_path / "data"), str(tmp_path / "ai"))) == RUN.WATCH_MAX
