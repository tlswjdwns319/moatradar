# Shared maintenance

Read MAINTENANCE.md before editing this repository. Keep an auditable record of
the problem, changed files, validation, and known limits there and in each PR.

Use a separate branch for each coherent change. Check the latest default-branch
SHA and open PRs before editing; inspect overlapping work instead of overwriting
another agent's changes. Never force-push main. Use fast-forward/expected-SHA
checks when updating your own branch.

Keep strategy research separate from bug fixes. Do not change selection thresholds
to manufacture outperformance. Do not use future returns to choose past holdings.
Missing data must be explicit and may not silently improve a backtest.

Run offline regressions and the full existing suite where available. Record which
checks actually ran. Never report a full-suite pass based on only a subset.
Keep secrets out of code, reports, tests, and logs.

Old result files are not proof that changed code passed. Tie a new result to the
code SHA and accounting version that produced it. Do not start expensive research
workflows or publish investment signals as part of a routine code check.

For low-cost cooperation and compact handoffs, also read COOPERATION.md.
