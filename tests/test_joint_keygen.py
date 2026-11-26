import json
import os
import stat

from moatradar.aiinvest import joint, sign as S
from scripts import joint_keygen as K

NOTE = "GPT 키는 사용자 PC의 A 폴더, Claude 키는 클라우드 환경 변수에 따로 보관한다."


def test_keygen_writes_private_files_only_and_valid_public_doc(tmp_path, capsys):
    out = tmp_path / "KEYS.json"
    assert K.main(["--gpt-dir", str(tmp_path / "g"), "--claude-dir", str(tmp_path / "c"), "--note", NOTE, "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    keys = json.load(open(out))
    assert S.validate_keys(keys) == []
    for who in ("gpt", "claude"):
        p = tmp_path / ("g" if who == "gpt" else "c") / f"joint_{who}.key"
        priv = open(p).read()
        assert priv and priv not in printed and priv not in json.dumps(keys)          # 비밀키는 출력과 공개 파일에 없다
        assert stat.S_IMODE(os.stat(p).st_mode) == 0o600


def test_keygen_refuses_same_dir_short_note_and_overwrite(tmp_path):
    d = str(tmp_path / "x")
    assert K.main(["--gpt-dir", d, "--claude-dir", d, "--note", NOTE, "--out", str(tmp_path / "k.json")]) == 2
    assert K.main(["--gpt-dir", d + "1", "--claude-dir", d + "2", "--note", "짧음", "--out", str(tmp_path / "k.json")]) == 2
    (tmp_path / "k.json").write_text("{}")
    assert K.main(["--gpt-dir", d + "1", "--claude-dir", d + "2", "--note", NOTE, "--out", str(tmp_path / "k.json")]) == 2


def test_generated_keys_open_the_auth_gate(tmp_path):
    root = tmp_path / "ai"
    (root / "joint").mkdir(parents=True)
    assert K.main(["--gpt-dir", str(tmp_path / "g"), "--claude-dir", str(tmp_path / "c"), "--note", NOTE, "--out", str(root / "joint" / "KEYS.json")]) == 0
    assert joint.auth_status(str(root))["verified"] is True
