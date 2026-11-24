"""자동 병합 정책. 규칙 변경과 오류 수정을 구분해서, 사용자가 정한 범위 안의 PR만 병합한다.
반환: (병합 여부, 이유 한 줄)"""
import json
import sys

PROTECTED_EXACT = {"tests/test_frozen.py", "docs/FREEZE.md"}


def decide(branch, files, body=""):
    files = list(files)
    if not files:
        return False, "변경 파일이 없다"
    bad = [f for f in files if f.startswith(".github/") or f.startswith("data/") or f in PROTECTED_EXACT]
    if bad:
        return False, f"워크플로, data, 동결 문서나 동결 테스트가 바뀌어 사용자 승인이 필요하다: {bad[:3]}"
    if branch.startswith("codex/"):
        if all(f.startswith("docs/") for f in files):
            return True, "GPT의 UI(docs/)만 변경"
        return False, "GPT PR에 엔진이나 테스트 파일이 섞여 있어 Claude나 사용자 검토가 필요하다"
    if branch.startswith("claude/"):
        if "[BUGFIX]" in (body or "") and any(f.startswith("tests/") for f in files):
            return True, "오류 수정 표시와 재현 테스트가 있고 동결값과 워크플로는 그대로"
        return False, "[BUGFIX] 표시와 재현 테스트가 없으면 규칙 변경으로 보고 사용자 승인을 받는다"
    return False, "codex/ 또는 claude/ 브랜치가 아니다"


if __name__ == "__main__":
    d = json.load(sys.stdin)
    ok, why = decide(d["branch"], d["files"], d.get("body", ""))
    print(json.dumps({"merge": ok, "reason": why}, ensure_ascii=False))
