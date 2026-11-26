# Sonar UI stability and release rules

## Ownership and boundaries
- GPT owns UI presentation; Claude owns engine and export. Coordinate in PR #3 before touching the other area.
- Never edit generated data/ai or data/paper ledgers to fix UI. Never reset accounts or replay trades as a UI test.
- Keep UI changes separate from trading decisions, authentication and engine changes.
- Start from latest main. One coherent change per PR. Superseded UI PRs must not be merged later.
- Preserve the existing data contract; add optional fields rather than rename or remove fields without migration.

## Release gate
- Existing Python tests plus real browser smoke tests on local Cloudflare build output must pass.
- Browser tests use 320, 360, 412, 768 pixel widths and exercise account selection, securities, trades, stock detail, learning, community/chat when available and reload.
- Verify changed UI-specific behavior with targeted tests; smoke tests alone do not prove every chart, filter or conversation works.
- Review diff and exact tested head SHA before merge. Confirm preview deployment and verify authenticated production screen after merge.
- If production UI fails, revert only the faulty UI commit via PR or Cloudflare rollback for emergency display recovery. Never reset main or roll back current ledger data to fix presentation.
- Private free repository may lack enforceable required status checks. Do not claim branch protection exists. Do not merge failing/pending checks even if API allows it.

## Incremental modularization
First establish green browser baseline. Then extract pure view helpers, navigation, community, chat, learning in separate PRs with matching tests. Do not split the entire app at once. Keep engine and source ledgers independent. Preserve current public asset/data allowlist; update build and tests together when asset paths change.

## Incident record
Record failing route, viewport, commit, exact error, reproduction and regression test. No speculative fixes on production. Prefer a small reversible patch.
