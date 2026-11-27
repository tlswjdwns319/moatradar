import json
from moatradar.aiinvest import joint_queue as Q


def test_write_status_idempotent(tmp_path):
    sk = [{"ticker": "B", "reason": "x"}, {"ticker": "A", "reason": "y"}]
    assert Q.write_status(sk, str(tmp_path)) is True
    assert Q.write_status(list(reversed(sk)), str(tmp_path)) is False
    d = json.load(open(tmp_path / "joint_queue_status.json", encoding="utf-8"))
    assert [w["ticker"] for w in d["waiting"]] == ["A", "B"]
    assert Q.write_status([], str(tmp_path)) is True
