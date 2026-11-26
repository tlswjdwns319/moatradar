# 배포 방식 (Cloudflare Pages, 2026-11-26)

## 원칙
- Cloudflare 관리자 화면은 최초 한 번만 설정한다. 이후 배포 설정은 전부 GitHub 저장소 안의 스크립트(scripts/build_pages.py)로 관리한다.
- UI 수정, 데이터 갱신, 엔진 수정 모두 main에 병합되면 Cloudflare가 자동 배포한다. 따로 Work나 Cloudflare 접속이 필요 없다.

## Cloudflare Pages 설정 (한 번만, 이 값에서 바꾸지 않는다)
- Production branch: main, 자동 배포 켜짐
- Build command: `python3 scripts/build_pages.py`
- Build output directory: `docs`
- Root directory: 비움
- 접근 보안: Zero Trust Access 응용 프로그램 "moatradar - Cloudflare Pages"가 moatradar.pages.dev와 *.moatradar.pages.dev 전체(경로 제한 없음)를 이메일 일회용 코드로 보호한다. 이 설정은 이 문서의 대상이 아니며 건드리지 않는다.

## 스크립트가 하는 일
1. 정적 사이트(docs/)에 데이터를 복사하기 전에 허용 목록(ALLOWLIST)의 파일을 검사한다: 파일이 있는지, JSON인지, 앱(docs/app.html)이 요구하는 모양인지, 5MB 이하인지. 하나라도 어긋나면 빌드가 실패하고, 실패하면 Cloudflare는 이전 배포를 그대로 유지한다.
2. 허용 목록 파일만 docs/data/ 아래로 복사한다. 허용 목록은 paper 요약 3개, 시세 이력, 회사 소개, 포지션 이력 시드, AI summary, AI community 8개다.
3. 장부 원본(ledger*, archive, replay_inputs), 증거(evidence), 스크리닝(screen), AUTONOMY, 키와 토큰 이름은 허용 목록에 넣을 수 없다(코드가 빌드를 실패시킨다).
4. docs/_redirects는 스크립트가 만든다: `/ /app.html 200` 한 줄. `/app`을 `/app.html`로 보내는 규칙은 넣지 않는다. Pages가 /app.html을 /app으로 되돌리는 자동 주소 정리와 물려서 무한 루프가 난다(2026-11-26 장애). /app은 규칙 없이 Pages가 알아서 서빙한다.
5. docs/data/build.json에 배포 커밋과 파일 해시를 남긴다.
6. 산출물 감사: data 폴더에 허용 목록 밖 파일이 있거나 필수 사이트 파일이 없으면 실패한다.

## 자주 하는 작업
- UI만 고칠 때(docs/app.html 등): 파일만 수정해서 PR. tests/test_build_pages.py가 UI가 읽는 데이터 파일이 허용 목록에 있는지 검사한다.
- UI가 새 데이터 파일을 읽게 할 때: 같은 PR에서 scripts/build_pages.py의 ALLOWLIST와 CONTRACTS에 파일을 추가한다. 빠뜨리면 테스트가 실패한다.
- 로컬 확인: docs를 임시 폴더로 복사해서 빌드한다. `cp -r docs /tmp/site && python3 scripts/build_pages.py --out /tmp/site`. 기본값(docs)으로 돌리면 docs/data와 docs/_redirects가 생기지만 .gitignore가 제외한다.
- 배포가 실패하면: GitHub의 Cloudflare Pages 체크와 텔레그램 알림(pages-watch 워크플로)에 실패 사유가 나온다. 사유는 빌드 로그에 "빌드 실패:" 아래 줄로 모두 나온다.
- 재배포가 필요하면: main에 새 커밋이 들어가면 자동 배포된다. 데이터 갱신 워크플로의 커밋도 같다.

## 알려진 한계
- 운영 화면 검증은 Access 로그인(이메일 일회용 코드)이 필요해서, 로그인 없는 자동 검사는 "보호가 켜져 있는지"까지만 확인한다. 로그인한 상태의 자동 데이터 검증은 Access 서비스 토큰과 서비스 인증 정책이 필요하며, 사용자가 만들어 GitHub Secrets에만 넣기로 결정하면 pages-watch가 자동으로 켠다(.github/workflows/pages-watch.yml 참고).
