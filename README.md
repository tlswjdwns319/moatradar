# MoatRadar

Maintenance and collaboration: read [MAINTENANCE.md](MAINTENANCE.md) and
[AGENTS.md](AGENTS.md). Existing `data/out` results predate the backtest accounting
fixes described there; do not treat them as results of the corrected code.

버크셔 해서웨이 13F 기반 리서치/스카우트 엔진. 알림 전용이고 주문 기능은 없다.
기존 5종목 가치평가 엔진(valuation-engine)과는 저장소, 상태 파일, 테스트, 워크플로, 시크릿이 전부 별개다.

## 원칙

- 숫자를 지어내거나 추정하지 않는다. 데이터가 없거나 검증이 깨지면 "신호 없음"으로 실패한다.
- 13F는 분기말 후 최대 45일 늦은 정보다. 모든 이벤트에 시장이 그 정보를 안 시각(observable_at)을 붙이고, 백테스트는 그 시각 이후로만 진입한다.
- 비밀 처리(confidential treatment)로 빠졌다가 수정공시(13F-HR/A)로 나중에 공개된 종목은 수정공시 접수 시각에 비로소 보이는 것으로 취급한다.

## 구조

```
moatradar/edgar.py      EDGAR 접근 (SEC_USER_AGENT 필수, 초당 5회 이하, 재시도 3회)
moatradar/parse.py      primary_doc.xml, 정보표 XML 파싱 (필수 필드 없으면 예외)
moatradar/holdings.py   종목 합산, 공시 시점 스냅샷, 신규/증가/감소/청산 계산
moatradar/collect.py    수집 + 검증 + 저장 (공시는 불변이라 접수번호 단위로 한 번만 저장)
moatradar/report.py     오프라인 빌드: data/out/events.csv, positions.csv, warnings.json
moatradar/notify.py     텔레그램
data/filings/*.json     공시별 원본 보유 (집계 후, 달러 단위로 통일)
data/out/               빌드 결과
```

## 데이터 검증 (수집기가 자동으로 하는 것)

- primary_doc의 tableEntryTotal, tableValueTotal이 파싱 결과(줄수, 평가액 합)와 다르면 저장하지 않고 중단.
- 기준분기가 EDGAR 목록과 다르면 중단.
- 수정공시인데 전면수정/신규추가 구분이 안 되면 중단.
- value 단위: 2023-01-03 이후 접수분은 달러, 그 이전은 천 달러. 달러로 통일해서 저장.
- 기준분기 2013-06-30 이전은 텍스트 형식이라 수집 대상 아님(XML 전환은 2013-05-20).

## 이벤트 플래그 (clean=False면 신호에서 제외)

- SPLIT_SUSPECT: 주식수는 1.8배 이상 늘거나 0.55배 이하로 줄었는데 평가액은 거의 그대로. 액면분할 가능성.
- PRICE_DISCONTINUITY: 암시 주가가 직전 분기 대비 20배 초과 또는 0.05배 미만.
- CUSIP_CHANGE_SUSPECT: 같은 발행사 이름이 청산과 신규로 동시에 등장.
- VALUE_MISSING: 평가액 0이라 위 검사 불가.

분할 이력 데이터는 아직 안 붙였다. 지금은 의심만 표시하고 사람이 확인한다.
revised_later=True는 나중에 공시로 판정이 바뀐 이벤트(예: 직전 분기에 비밀 처리됐던 종목이 신규처럼 보였던 경우).

## 깃허브 설정 (새 비공개 저장소)

1. 새 저장소를 만들고 이 폴더를 통째로 올린다. valuation-engine 저장소와 섞지 않는다.
2. Settings > Secrets and variables > Actions 에 시크릿 3개:
   - SEC_USER_AGENT: SEC가 요구하는 식별 문자열. 이름과 이메일 포함. 예: `MoatRadar yourname you@example.com`
   - MOATRADAR_TG_TOKEN, MOATRADAR_TG_CHAT_ID: 텔레그램 봇 토큰과 채팅 ID (기존 봇 재사용해도 되지만 알림 그룹은 따로 두는 걸 권장)
3. Actions 탭에서 moatradar-collect 를 수동 실행. 첫 실행은 2013년 이후 전부 백필하고 알림은 안 보낸다(최근 10일 공시만 알림).
4. 이후 매일 08:47 KST에 돈다. 새 공시가 있을 때만 알림이 오고, 수집이나 검증이 깨지면 실패 알림이 온다.

## 로컬 실행

```
pip install -r requirements-dev.txt
python -m pytest -q                      # 오프라인 테스트
SEC_USER_AGENT="MoatRadar you@example.com" python -m moatradar run
python -m moatradar build                # 저장된 공시로 CSV만 재생성
```

테스트 픽스처는 전부 가짜 데이터다. 실제 버크셔 수치는 첫 실행 때 EDGAR에서만 들어온다.

## 다음 단계

2. 백테스트: events.csv의 observable_at 다음 거래일 시가 이후로만 진입. 공시 지연 반영. 가격 데이터 출처 확정 필요.
3. 가벼운 숫자 필터.

