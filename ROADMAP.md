# ProofTab Roadmap

Receipts for work your coding agent did. Maintained autonomously, iterated in public.

## Done
- v0.19 — `prooftab init`: commented starter config
  (`~/.prooftab.toml` or `--config`/`$PROOFTAB_CONFIG`) with
  `[defaults]`, an example `[profiles.acme]` (optional
  `--client`/`--issuer`/`--rate` prefill, same validation as
  profiles) and a commented-out placeholder price table;
  never overwrites an existing config (exit 2, untouched, no
  `--force`), non-interactive, prints next steps.
- v0.18 — Receipt fingerprint + `prooftab verify`: SHA-256 over
  canonical JSON of the receipt/digest/demo data, same fingerprint
  across md/html/json/csv of one generation (footer / JSON field /
  trailing CSV column); verify exits 0 on match, 2 on mismatch or
  missing/malformed fingerprint. Tamper-evidence only — explicitly
  not a signature or proof of authenticity.
- v0.17 — `prooftab demo`: synthetic SAMPLE receipt (md/html/json/
  csv, `--out`) with no session files or config needed, so evaluators
  see output in seconds; fictional names/reference and an unmissable
  SAMPLE label in every format (JSON `"sample": true`, CSV trailing
  `sample` column), honesty rules unchanged.
- v0.16 — Payment instructions: presettable
  `payment_instructions` / `--payment-instructions` adds a
  multi-line "Payment" section (md/html/json/csv/digest
  consistent); user-supplied payee email kept, secrets still
  redacted, injection escaped, never invented.
- v0.15 — Payment due date: per-receipt `--due-date` (never
  presettable, like reference) or presettable
  `payment_terms_days` / `--payment-terms-days` computing
  generated date + N days; explicit date wins, no due line is
  ever invented; md/html/json/csv/digest consistent.
- v0.14 — Tax line: user-supplied `--tax-rate`/`--tax-label`
  (presettable `tax_rate`/`tax_label`) adds tax + total due on
  confirmed billable amounts only, never on the indicative
  estimate; md/html/json/csv/digest consistent, half-up cents.
- v0.13 — `prooftab doctor` first-run self-check: per-agent session
  discovery (missing/empty/populated + env-var hints), config
  parse/profile/price summary, git availability; counts files only,
  never reads session contents; exit 2 only for a broken config.
- v0.12 — Receipt header identity: `--issuer` ("Prepared by",
  presettable in profiles) and per-receipt `--reference`
  invoice reference (never presettable, like billable hours) in
  md/html/json/csv and digests; receipt JSON becomes a header
  envelope with sessions under `sessions`.
- v0.11 — Project-directory filter: `--cwd-contains` /
  profile `cwd_contains` scopes receipts and digests to one
  client's project directory (case-insensitive, slash-normalized;
  unknown-directory sessions never match), so other clients' work
  stays off the receipt.
- v0.10 — Explicit date ranges: `scan`/`digest --since/--until`
  (inclusive local dates, period stated on the receipt header,
  366-day cap) plus `--month YYYY-MM` whole-calendar-month shortcut
  for invoicing periods; README/examples screenshots regenerated as
  self-contained SVG so they ship with the repo.
- v0.9.3 — Parser + redaction hardening: malformed transcripts
  (truncated lines, wrong-typed fields, NaN/Infinity/negative/string
  token counts, mixed naive/aware timestamps) never traceback across
  all four agents; redaction covers JSON-style assignments, quoted
  passwords, Basic auth, URL-embedded passwords, JWTs, more vendor
  token shapes and truncated private keys, without mangling ordinary
  words/SHAs/paths; linear-time private-key scan and bounded
  email/URL patterns fix quadratic hangs on huge lines.
  CONTRIBUTING.md + issue templates added.
- v0.9.2 — CLI surface freeze audit for PyPI readiness: complete
  `--help` (positioning, examples, defaults, exit-code contract),
  unified exit codes (0 success incl. nothing-found, 2 bad
  args/config/file errors), no tracebacks on `--out`/read failures,
  negative/nan rate and billable-hours rejected, package metadata
  completed (authors, keywords, urls, Markdown readme). Publishing
  itself still needs the maintainer's PyPI account.
- v0.9.1 — Examples gallery: per-agent receipts, HTML receipt +
  weekly digest screenshots, git-commits and cost-estimate samples
  (placeholder prices, labeled), client/internal redaction pair,
  all regenerated from synthetic fixtures by
  `examples/generate_examples.py`; README storefront polish
  (screenshot, 30-second start, supported agents, honesty
  principles).
- v0.9 — PDF export via HTML print stylesheet: `@page` margins with
  `size:auto` (A4/Letter as selected), margin-box page footer
  (Chrome 131+), no split session cards/stats/headings, repeating
  table headers, brand colors forced to print; screen layout
  unchanged. Native PDF only if demanded (see Next).
- v0.8 — Cost estimation: optional user-supplied `[prices]` table in
  `~/.prooftab.toml` (per-1M-token input/output/cache prices, exact
  name beats longest `*` prefix); never bundled or invented prices,
  unpriced models/buckets labeled, partial totals flagged.
- v0.7 — Git-aware receipts: repo commits in the session window (and
  the digest period) with diffstat, read-only via system git, silent
  degradation, `--no-git` / profile `git = false` opt-out, honest
  "not claimed to be made by the agent" footnote.
- v0.6 — Weekly digest mode: `prooftab digest` per-day summary over
  the last N days or one ISO week, per client profile, md/html/json.
- v0.5 — More agents: Gemini CLI (JSONL + legacy JSON recordings) and
  Aider (`.aider.chat.history.md`, split per run) session parsing,
  verified against the open-source recorders' formats; Cursor deferred
  (undocumented SQLite store, no vendor format to verify against).
- v0.4 — Client profiles: saved client/project/rate presets in
  `~/.prooftab.toml` (`--profile`, `--config`, `prooftab profiles`);
  billable hours deliberately never preset.
- v0.3 — HTML receipt format: printable, client-presentable, no external
  assets (`--format html`).
- CI live: GitHub Actions matrix (Ubuntu/Windows × Python 3.10/3.12/3.13),
  first run green 6/6 on 2026-12-26.
- v0.1 — Codex + Claude Code session parsing, client/internal modes with
  secret redaction, Markdown/JSON/CSV receipts, latest/scan/list commands,
  rate + confirmed billable-hours lines, 8 unit tests.
- v0.2 — Packaging: pyproject.toml, `pip install` / `pipx` entry point,
  `prooftab --version`, CHANGELOG.

## Next (priority order, re-ranked as real demand arrives)
1. Native PDF writer, only if real demand shows the browser print route is not enough.
2. Publish to PyPI: CLI surface frozen and package metadata ready
   as of v0.9.2; only the maintainer's PyPI account is missing
   (not registered automatically).
3. Cursor support, if/when a verifiable format exists: chats currently
   live in an undocumented SQLite store (`state.vscdb` / `cursorDiskKV`,
   `composerData:`/`bubbleId:` rows) that changes between releases;
   revisit when there is a stable, sample-verifiable layout.

## Principles
- Local-first, zero dependencies for the core CLI.
- Agent wall-clock time is never presented as billable time.
- Redaction failures are P0 bugs.
- Every release: tests green, CHANGELOG entry, sample receipt regenerated.
