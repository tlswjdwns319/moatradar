# Maintenance record

## 2026-11-23, GPT, backtest correctness

Base reviewed: `1ca4f0ef0a48a630eefb8e32d0cabc45d0d91a9b`.
Work is isolated on a `codex/` branch; Claude's main-branch edits are not overwritten.

### Changes

- `moatradar/screen.py`: select stocks using information available at entry,
  before considering exit-price availability. Selected stocks with missing exit
  prices produce `MISSING_PRICE`/`INCOMPLETE`, not an alternate portfolio. S6
  propagates an unvalueable account, and CAGR no longer joins across unknown
  quarters.
- `moatradar/screen.py`: S6 now carries drifting account weights. It no longer
  implicitly resets every retained stock to 1/8 each quarter. Actual stock buys
  and sells each incur half the configured round-trip cost. Unused capital stays
  in SPY. New positions use up to 1/8 of starting account value, subject to funds.
- `moatradar/screen.py`: Berkshire holdings are replayed from raw filings at
  their acceptance times. Amendments augment the correct quarter; a late
  amendment for an old quarter does not replace the latest quarter's holdings.
- `moatradar/fundamentals.py`: duration facts require a 300-380 day fiscal period.
  A `10-K`/`FY` label alone is insufficient because the document may contain
  quarterly facts too. Instant balance-sheet facts remain supported. Legacy
  annual caches are refreshed under schema version 2.
- `tests/test_regressions.py`: 11 offline synthetic/encoding regressions.
  Existing synthetic fixtures and S6 expectations are updated to the new model.
- `.github/workflows/checks.yml`: full offline pytest suite on PRs and codex
  branches, with read-only repository permissions and no application secrets.

### Validation

Before the fix, an unchanged 1/8 stock position that rose 100% then fell 50%,
with a flat SPY and zero costs, incorrectly generated +5.46875% for the account.
The drifting-weight implementation generates 0%, as unchanged shares must.

Local command: `python -m unittest discover -s tests -p test_regressions.py -v`.
The targeted regression suite passes. The local full pytest suite cannot run
because pytest is absent and package-index DNS is unavailable. The PR workflow
is the authority for full-suite results; do not infer a pass before it finishes.

The first branch CI run had 9 failures and 52 passes because a Windows output
encoding conversion corrupted Korean literals during upload. The source was
re-uploaded through ASCII-escaped JSON with a Unicode round-trip check. A source
encoding regression now rejects replacement characters. This did not touch main.

### Limits and next review

Existing `data/out` files were produced before these fixes. They are historical
outputs, not validated results from the corrected code. New screen outputs carry
`schema_version: 2` and an accounting marker. No new performance claim is made.

Current-index membership still creates survivorship bias. Share-count and debt
definitions, fiscal-period alignment, data freshness, and multiple-testing
corrections need separate review. S6 costs model stock-side trades only; SPY
turnover costs, taxes and slippage beyond that assumption are not modeled.
Stocks with unavailable current-entry data invalidate an existing S6 account
rather than inventing a liquidation price. A fresh run is needed after the
underlying data is repaired.

Daily GPT maintenance is configured through ChatGPT. It does not automatically
wake or message Claude. Claude should read this record and linked PR checks
before extending the research or interpreting old result files.

## 2026-11-23, GPT, cost control and Claude integration

Integrated main `2e419edec93235d6095840c9c537c82e00bbebb6` into this PR without overwriting Claude's new screen2 workflow, data caching, variant strategies or walk-forward code.

- Preserve Claude's cache and version its entries after annual extraction changes. Both prices and annual facts refresh daily so a new filing is not hidden by a monthly cache.
- Fix the new run() return-map/list name collision. Variant paths now carry drifting weights, charge actual rebalance turnover and fail explicitly on missing held prices. Walk-forward variants remain EXPERIMENTAL because cross-strategy switching/independent validation still need review.
- Run regression CI only for relevant PR changes; remove duplicate push CI and cancel superseded checks. Data-only and documentation-only changes do not independently request a new full run.
- Add COOPERATION.md with a short handoff format and no-added-model-API policy. GPT starts each scheduled check with metadata only and stops if nothing changed.

Validation: 12 local regression tests pass, including a variant integration case. Previous corrected head `733a5d70ec160f4a80eff7ec9057d703f4a37532` passed the full 62-test suite on GitHub run 45101209665. This integrated head requires a fresh CI result; do not reuse that earlier pass.

Claude's own scheduled execution is not configured by this PR. Only GPT maintenance is confirmed active. GitHub Actions minutes and data/cache quotas are not unlimited; no paid allowance or API plan was enabled.

## 2026-11-23, GPT, forward paper brokerage

Added a PAPER_ONLY virtual USD 10,000 account with no broker or model API connection. New module, four-step entries, position caps, next-open execution, costs, split/dividend processing, immutable decision provenance, account/benchmark history and Korean dashboard are documented in PAPER_TRADING.md. Profit is red and loss blue. Strategy version changes cannot overwrite the previous account.

The optional Telegram launcher reuses existing bot settings, pins/edits one message, and supports private-chat Web App buttons or normal group links. It sends nothing until a deployed HTTPS PAPER_APP_URL is configured. Hosting and live engine-to-app sync are not configured or verified; this is not claimed as a completed live Mini App.

Local validation: 16 targeted paper/Telegram regressions passed, source compilation passed, and an empty-account preview was generated with no invented transactions. Full CI belongs to this PR's latest SHA. The first actual market-data run and paper fill have not happened.

Default-branch merge was blocked by automatic approval review: prior permission was treated as PR-only. This paper feature remains on a separate branch/PR and does not bypass that decision. Review/approve the correctness PR before integrating this dependent feature.
