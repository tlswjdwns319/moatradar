"""공동투자 서명키 생성. 비밀키는 화면에 찍지 않고 파일로만 쓴다(0600, 덮어쓰기 금지).
사용: python scripts/joint_keygen.py --gpt-dir <GPT 키를 둘 폴더> --claude-dir <Claude 키를 둘 폴더> --note "보관 분리 설명 30자 이상"
- 두 폴더는 서로 다른 곳이어야 한다(다른 기기, 다른 저장소, 다른 계정 등). 같은 폴더는 거부한다.
- 출력은 공개키와 지문뿐이다. ai/joint/KEYS.json 초안을 --out에 쓴다(기본 KEYS.json). 이 초안을 PR로 올려 사용자가 병합한다.
- --note가 사용자의 보관 분리 확인이다. 이 스크립트를 사용자가 직접 실행했다는 사실이 확인의 근거다."""
import argparse
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from moatradar.aiinvest import sign as S


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--gpt-dir", required=True)
    ap.add_argument("--claude-dir", required=True)
    ap.add_argument("--note", required=True)
    ap.add_argument("--out", default="KEYS.json")
    a = ap.parse_args(argv)
    if os.path.realpath(a.gpt_dir) == os.path.realpath(a.claude_dir):
        print("두 비밀키는 서로 다른 폴더에 둬야 한다. 중단."); return 2
    if len(a.note.strip()) < 30:
        print("--note는 30자 이상(누가 어디에 각각 보관하는지)."); return 2
    if os.path.exists(a.out):
        print(a.out, "이미 있음. 덮어쓰지 않는다."); return 2
    for d in (a.gpt_dir, a.claude_dir):
        os.makedirs(d, exist_ok=True)
    keys = {}
    for who, d in (("gpt", a.gpt_dir), ("claude", a.claude_dir)):
        priv, pub = S.generate()
        S.write_private_key(os.path.join(d, f"joint_{who}.key"), priv)
        keys[who] = {"public": pub, "fingerprint": S.fingerprint(pub)}
    doc = {"keys": keys, "custody_attested_by": "user", "custody_attested_at": datetime.now(timezone.utc).isoformat(), "custody_note": a.note.strip()}
    if S.validate_keys(doc):
        print("검증 실패:", S.validate_keys(doc)); return 2
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1, sort_keys=True)
    print("공개키 초안:", a.out)
    for who in keys:
        print(who, "지문", keys[who]["fingerprint"])
    print("비밀키는 각 폴더의 joint_<이름>.key 파일에만 있다. 저장소에 절대 올리지 말 것.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
