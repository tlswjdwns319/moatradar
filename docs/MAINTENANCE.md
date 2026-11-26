# Sonar maintenance and release contract

- Keep UI changes in docs; presentation exports may add backward-compatible fields only. Never rewrite ledgers, decisions, approvals, keys, strategy or history in a UI PR.
- One UI owner at a time; GPT owns UI, Claude reviews. Start from current main, use a separate branch, small scoped PRs. Do not merge stale overlapping UI PRs.
- Preserve stable account selectors, stock detail/community, transaction filters, chart controls, learning and joint discussion routes. Old saved route values must migrate safely.
- Every PR must pass existing Python tests, Pages build and browser regression job. For UI changes also inspect authenticated preview at 320/390/768 CSS pixels. Expand tests before adding features; never delete a failed assertion simply to pass.
- Browser tests use local built data, no real order or external requests. Production authentication is checked separately by authorized user.
- Merge only tested head SHA, after current-main conflict check; review Cloudflare production deployment and data/build.json commit. A successful GitHub merge is not proof of a working production site.
- For a regression use a targeted revert of UI changes on latest main; never reset main or roll back live ledger files. Cloudflare old deployment rollback is temporary only, because it can show stale data.
- Existing Cloudflare build rejects missing/invalid JSON and preserves allowlist. Keep build command and Access policy unchanged.
- Free private repository may not support required branch checks; this document and CI do not enforce merge permission. Humans and automation must honor them. Do not claim zero bugs.
- Large refactor: first establish browser baseline; split CSS/render helpers one module at a time, preserving behavior and testing each PR. Do not combine with strategy changes.
