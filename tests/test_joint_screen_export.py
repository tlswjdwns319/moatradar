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


def _score(au, t, sc, sid):
    return {"score_id": f"{au}-{t}-1", "author": au, "ticker": t, "score": sc, "source_ids": [sid], "disconfirming": ["반증 하나"],
            "rationale": "증거 팩의 영업이익률과 현금흐름을 직접 보고 독립적으로 매긴 점수다. 상대 점수는 보지 않았다.", "created_at": "2026-11-27T05:00:00+00:00"}


def test_scores_combine_only_when_all_three_exist_and_invalid_rejected(tmp_path):
    root = str(tmp_path)
    pk = {"ticker": "KRX", "items": [{"kind": "financial", "data": {"years": {"2023": {"rev": 100, "op": 20, "cfo": 18, "capex": 2},
          "2024": {"rev": 100, "op": 20, "cfo": 18, "capex": 2}, "2025": {"rev": 100, "op": 20, "cfo": 18, "capex": 2, "equity": 100, "debt": 10, "cash": 20}}}},
          {"kind": "market", "data": {"last_close": 70, "high52": 100, "low52": 50}}]}
    _w(os.path.join(root, "evidence", "2026-11-27", "KRX.json"), pk)
    A = os.path.join(root, "auth")
    _w(os.path.join(A, "scores", "claude", "a.json"), _score("claude", "KRX", 80, "S1"))
    _w(os.path.join(A, "scores", "gpt", "b.json"), _score("gpt", "KRX", 120, "S1"))          # 범위 밖 거부
    _w(os.path.join(A, "scores", "gpt", "c.json"), dict(_score("gpt", "KRX", 75, "NOPE")))   # 없는 근거 거부
    out = community.build_community(root, datetime.now(timezone.utc), {"S1"}, None, A)
    it = {i["ticker"]: i for i in out["joint_screen"]["items"]}
    assert out["joint_screen"]["items"] == [] and len(out["rejected_files"]) == 2
    out2 = community.joint_screen(root, [{"account_id": "joint", "satellite": [{"ticker": "KRX"}]}], {("claude", "KRX"): _score("claude", "KRX", 80, "S1")})
    i = out2["items"][0]
    assert i["claude_score"] == 80.0 and i["combined_score"] is None and "GPT 점수" in i["reason"]
    both = {("claude", "KRX"): _score("claude", "KRX", 80, "S1"), ("gpt", "KRX"): _score("gpt", "KRX", 75, "S1")}
    i = community.joint_screen(root, [{"account_id": "joint", "satellite": [{"ticker": "KRX"}]}], both)["items"][0]
    assert i["combined_score"] is not None and i["sizing"]["authorizes_order"] is False and i["sizing"]["status"] == "blocked"

def test_decision_quality_export_requires_two_complete_records(tmp_path):
    from moatradar.aiinvest import decision_quality as dq
    root = str(tmp_path)
    stamp = "2026-11-27T04:00:00+00:00"
    _w(os.path.join(root, "evidence", "2026-11-27", "AAA.json"), {"ticker":"AAA","items":[{"kind":"market","source_id":"S1","fetched_at":stamp,"data":{"last_close":70,"high52":100,"low52":50}}]})
    analyses = [{"account_id":"joint","satellite":[{"ticker":"AAA"}]}]
    def record(au):
        o = _score(au, "AAA", 80, "S1")
        o["decision_quality"] = {"author":au,"action":"pass","observed_at":stamp,"checks":{k:{"status":"pass","rationale":"Synthetic fixture for provenance and fixed-weight aggregation only.","source_ids":["S1"]} for k in dq.WEIGHTS}}
        return o
    g, c = record("gpt"), record("claude")
    def result(scores):
        return community.joint_screen(root, analyses, scores)["items"][0]["decision_quality"]
    assert result({("gpt","AAA"):g})["score"] is None
    both = {("gpt","AAA"):g,("claude","AAA"):c}
    assert result(both)["score"] == 100
    assert result(both)["authorizes_order"] is False
    c["decision_quality"]["checks"]["horizon"]["source_ids"] = ["missing"]
    assert result(both)["score"] is None
    assert result(both)["by_author"]["claude"]["coverage"] == 96
