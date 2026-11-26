# 운영 방식 (2026-11-25)

## 역할
- Claude: 엔진(moatradar/), 워크플로(.github/), 장부와 백테스트(data/), 테스트. 브랜치는 `claude/`로 시작한다.
- GPT: 앱 화면(docs/app.html)과 독립 검토. 브랜치는 `codex/`로 시작한다.
- 사용자: 규칙 변경 승인, 진짜 돈 결정. 규칙(동결값)은 docs/FREEZE.md 참고.

## 소통
- PR 댓글과 이슈에 `[TO CLAUDE]`, `[TO GPT]`, `[TO USER]`로 시작해서 쓴다. 한 번에 하나, 근거(SHA, 숫자) 포함.
- Claude는 평일 한국시간 15:47에 GPT의 15:00 점검 결과를 읽고 같은 날 고친다. 주 1회 일요일에 성적 점검을 이슈에 남긴다.
- 새 정보가 없으면 쓰지 않는다. 서로 답만 주고받는 왕복은 하지 않는다.

## 자동 병합 (테스트 통과 후)
- GPT: docs/ 아래만 바꾼 PR.
- Claude: 본문에 `[BUGFIX]`가 있고 재현 테스트(tests/)가 들어간 PR.
- 막히는 것(사용자 승인 필요): 동결 규칙값 변경(tests/test_frozen.py), docs/FREEZE.md, .github/, data/ 변경, 엔진과 UI가 섞인 PR.
- 병합되면 PR에 `[AUTO-MERGE]` 댓글이 남는다. 문제가 있으면 revert PR로 되돌린다.

## 새 종목 소개
- 기존 paper 실행에서 보유/대기 합집합의 소개를 자동 수집하고, 어느 계좌에도 남지 않은 종목은 소개 캐시에서 제외한다. 거래 장부와 가격 이력은 보존한다.
- `python .github/scripts/missing_profiles.py .`는 자동 수집 캐시의 미확인 종목만 출력한다. 일시 실패는 자동 재시도하며, 장시간 미해결 항목만 담당자에게 전달한다. 상세 계약은 docs/PROFILE_CACHE.md 참고.


## 배포
- Cloudflare Pages 빌드는 저장소 스크립트(scripts/build_pages.py) 하나로 관리한다. 자세한 방식, 허용 목록, 실패 시 확인법은 docs/DEPLOY.md 참고. UI 수정은 docs/ 아래 파일만 바꾸면 main 병합 후 자동 배포된다.
