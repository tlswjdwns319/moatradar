# Maintenance record

## 2026-11-26, GPT, AI evidence integrity and signal ranks

Base: a3a1127dbbe0a9d4ecc14618c3264b4b9d75b7b6. User explicitly authorized GPT to implement the reproduced engine bugs in addition to review. Work is isolated on a codex branch. No investment thresholds, authorization, workflows or stored data are modified.

- SEC annual metrics now share one 300-380 day start/end across all revenue aliases. Older tags and quarterly facts cannot stand in for missing annual values. Missing fields are explicit.
- SEC interim flow metrics now share the longest available duration for the latest quarter end. A quarter-only income line cannot be combined with YTD cash flow. Chosen tags, periods and filing accessions are retained, and publication time is filing time rather than period end.
- DART missing treasury shares remain unknown. Reporting/as-of dates are not invented publication dates. Available receipt numbers, filing dates and source links are retained.
- Financial and price observations have content-sensitive IDs. Same-day collection preserves old references, including when a provider returns an older bar or a source fails. Existing IDs reject content mutation; identical retries keep the original observation.
- Spearman ranks average ties. Constant signals produce no correlation. Portfolio boundary ties share weight instead of depending on input order.
- Restore the three signal research tests lost when PRs 150 and 151 both added test_aiinvest_signals.py. Keep the watchlist test in place.
- Existing synthetic annual parser fixtures now include real duration boundaries.

Validation: 11 new unittest regressions and 3 restored research tests passed locally with bundled Python 3.12. Full pytest is unavailable locally; GitHub CI status must be checked against the PR head before claiming full-suite success.

Limits: existing generated evidence and research results are unchanged and are not validated corrected output. Previously overwritten sources are not automatically reconstructed. No live collection or expensive research is triggered. ADBE arithmetic can be checked on matching annual fields, but mixed-period LDOS/MU/AVGO ratios require corrected evidence before investment use.
