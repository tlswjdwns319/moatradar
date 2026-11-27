import json
import os
from datetime import datetime, timezone
from moatradar.aiinvest import community


def _w(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f)


def test_joint_screen_items_from_evidence_and_no_invented_scores(tmp_path):
    root = str(tmp_path)
    _w(os.path.join(root, "evidence", "2026-11-26", "AAA.json"), {"ticker": "AAA", "items": []})
    _w(os.path.join(root, "evidence", "2026-11-27", "AAA.json"), {"ticker": "AAA", "items": [{"kind": "market", "data": {"last_close": 70, "high52": 100, "low52": 50}}]})
    analyses = [{"account_id": "joint", "satellite": [{"ticker": "AAA"}, {"ticker": "005930.KS"}, {"ticker": "AAA"}]},
                {"account_id": "claude", "satellite": [{"ticker": "ZZZ"}]}]
    out = community.joint_screen(root, analyses)
    by = {i["ticker"]: i for i in out["items"]}
    assert set(by) == {"005930.KS", "AAA"}                     # 중복 제거, 개별 계좌 분석 제외
    assert by["AAA"]["market"] == "US" and by["005930.KS"]["market"] == "KR"
    assert by["AAA"]["evidence_date"] == "2026-11-27" and by["AAA"]["quant"]["coverage"] == 0.15
    assert by["005930.KS"]["quant"] is None and by["005930.KS"]["reason"] == "증거 팩 없음"
    for i in out["items"]:
        assert i["authorizes_order"] is False and i["gpt_score"] is None and i["claude_score"] is None and i["combined_score"] is None


def test_joint_screen_without_evidence_dir(tmp_path):
    assert community.joint_screen(str(tmp_path), [{"account_id": "joint", "satellite": [{"ticker": "X"}]}])["items"][0]["quant"] is None


def test_build_community_has_joint_screen(tmp_path):
    out = community.build_community(str(tmp_path), datetime.now(timezone.utc))
    assert out["joint_screen"]["items"] == [] and out["joint_screen"]["mode"] == "shadow"


def test_live_workflow_triggers_on_analysis_paths():
    s = open(".github/workflows/ai-community-live.yml", encoding="utf-8").read()
    for p in ("ai/analysis/**", "ai/reviews/**", "ai/joint/**"):
        assert p in s
