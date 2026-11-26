from datetime import datetime, timezone
import json

from moatradar.ops_digest import build_digest, stamp, paper_state, ai_state


def test_missing_data_never_reported_normal(tmp_path):
    text = build_digest(tmp_path, datetime(2026, 11, 26, tzinfo=timezone.utc))
    assert "요약 미확인" in text
    assert "장부 미게시" in text
    assert "데이터 미확인" in text
    assert "평가 완료" not in text


def test_account_states():
    assert paper_state({"valuation_complete": True, "unpriced": []}) == "평가 완료"
    assert paper_state({"valuation_complete": True, "unpriced": ["AAPL"]}) == "평가 불완전"
    assert paper_state({"valuation_complete": True, "unpriced": [], "stale_prices": ["AAPL"]}) == "이전 시세 포함"
    assert ai_state({"marks_missing": ["AAPL"]}) == "시세 누락"
    assert ai_state({"history": [{"valuation_complete": True}], "fills": 0}) == "평가 완료 (체결 누적 0건)"


def test_kst_timestamp():
    now = datetime(2026, 11, 26, 1, tzinfo=timezone.utc)
    assert stamp("2026-11-25T22:25Z", now) == "11/26 07:25"
    assert stamp("2026-11-26T10:00", now) == "갱신 시각 검증 필요"
    assert stamp("2026-11-27T10:00Z", now) == "갱신 시각 검증 필요"


def test_joint_not_assumed_active(tmp_path):
    folder = tmp_path / "ai"
    folder.mkdir()
    (folder / "community.json").write_text(json.dumps({"joint": {"auth": {"verified": True}}, "rejected_files": []}))
    text = build_digest(tmp_path, datetime(2026, 11, 26, tzinfo=timezone.utc))
    assert "공동투자: 장부 미게시" in text
    assert "등록 보고됨 (가동 여부 별도)" in text


def test_panel_reuses_existing_pin(tmp_path, monkeypatch):
    from moatradar import ops_digest
    folder = tmp_path / "paper"
    folder.mkdir()
    (folder / "ledger_buffett.json").write_text(json.dumps({"pin_id": 123}))
    monkeypatch.setenv("MOATRADAR_TG_CHAT_ID", "test-chat")
    calls = []
    monkeypatch.setattr(ops_digest.notify, "_api", lambda method, payload: calls.append((method, payload)) or {"ok": True})
    assert ops_digest.update_panel(tmp_path) == 123
    assert len(calls) == 1
    assert calls[0][0] == "editMessageText"
    assert calls[0][1]["message_id"] == 123


def test_panel_missing_id_never_sends(tmp_path, monkeypatch):
    import pytest
    from moatradar import ops_digest
    monkeypatch.setattr(ops_digest.notify, "_api", lambda *args: pytest.fail("unexpected send"))
    with pytest.raises(RuntimeError, match="ID"):
        ops_digest.update_panel(tmp_path)


def test_send_status_sends_a_new_message_with_note(tmp_path, monkeypatch):
    from moatradar import notify, ops_digest
    sent = []
    monkeypatch.setattr(notify, "send", lambda text, silent=False: sent.append(text))
    text = ops_digest.send_status(tmp_path, "공동투자는 월요일부터")
    assert sent == [text] and "공동투자는 월요일부터" in text and "SONAR" in text
    assert ops_digest.send_status(tmp_path, "") and sent[-1].endswith(ops_digest.SITE)


def test_digest_learning_and_analysis_are_separate(tmp_path):
    folder = tmp_path / "ai"
    folder.mkdir()
    state = {"history": [{"valuation_complete": True}], "fills": 0,
             "strategy_learning": {"schema_version": 1, "status": "collecting",
                                   "active_version": "v0", "samples": 0}}
    (folder / "summary.json").write_text(json.dumps({"accounts": {"gpt": state, "claude": state}}))
    (folder / "community.json").write_text(json.dumps({
        "analyses": [{"account_id": "gpt", "status": "draft_unverified"},
                     {"account_id": "claude", "status": "approved_for_decision"}],
        "joint": {"threads": [{"proposal_id": "test-demo", "status": "consensus"}]},
        "rejected_files": []}))
    text = build_digest(tmp_path)
    assert "🟢 GPT: 평가 완료" in text
    assert "🟡 분석 승인 대기" in text
    assert "✅ 승인 분석 1건 (주문 별도)" in text
    assert "정식 제안 0건 | 토론 0건 | 합의 0건" in text
    assert "GPT: 🟡 표본 수집 | v0 | 0건" in text
    assert "공동투자: 🟡 학습 데이터 미확인" in text
    assert "<b>" not in text


def test_send_alert_uses_alert_chat_when_set_else_falls_back(monkeypatch):
    import json
    import urllib.request
    from moatradar import notify
    seen = []

    class R:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0: (seen.append(json.loads(req.data)["chat_id"]), R())[1])
    monkeypatch.setenv("MOATRADAR_TG_TOKEN", "t")
    monkeypatch.setenv("MOATRADAR_TG_CHAT_ID", "111")
    monkeypatch.delenv("MOATRADAR_TG_ALERT_CHAT_ID", raising=False)
    notify.send_alert("체결")
    monkeypatch.setenv("MOATRADAR_TG_ALERT_CHAT_ID", "222")
    notify.send_alert("체결")
    notify.send("관제")
    monkeypatch.setenv("MOATRADAR_TG_ALERT_CHAT_ID", "")
    notify.send_alert("체결")
    assert seen == ["111", "222", "111", "111"]
