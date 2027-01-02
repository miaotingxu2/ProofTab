# Changelog

All notable changes to ProofTab are recorded here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versions follow [Semantic Versioning](https://semver.org/).

## [0.19.0] - 2027-01-02

### Added
- `prooftab init [--config PATH] [--client NAME] [--issuer NAME]
  [--rate N]`: writes a commented starter config
  (`~/.prooftab.toml`, or `--config`/`$PROOFTAB_CONFIG`) with
  `[defaults]`, an example `[profiles.acme]` to edit, and the
  price table commented out with placeholder numbers labeled
  not real — nothing placeholder is active on a real receipt
  (tax/payment/`cwd_contains` lines are commented until edited).
  Per-receipt fields (`--billable-hours`, `--reference`,
  `--due-date`) are explained in comments, never preset. Init
  never overwrites: an existing file (or directory) at the path
  exits 2 byte-untouched, with no `--force`. Parent directories
  are created; prefill values go through the same profile
  validation as a hand-written config and bad values write
  nothing. Non-interactive; prints next steps (edit, `doctor`,
  `demo`, `latest --profile acme`). The template self-checks
  through the config loader before writing. 118 unit tests
  (4 new).

## [0.18.0] - 2027-01-02

### Added
- Receipt fingerprint + `prooftab verify`: every receipt, digest
  and demo output now carries `sha256:<hex>`, a SHA-256 over a
  canonical JSON form of its data (sorted keys, stable separators,
  numbers normalized so 80.0 and 80 hash the same, fingerprint
  field itself excluded). One generation shows the same
  fingerprint in every format: Markdown/HTML footer, top-level
  `fingerprint` field in JSON, trailing `fingerprint` CSV column
  (existing column order unchanged), digest md/html/json likewise.
  `prooftab verify receipt.json` recomputes the hash and exits 0
  on a match, 2 on a mismatch, a missing/malformed fingerprint
  (pre-v0.18 receipts), invalid JSON or an unreadable file — never
  a traceback. Honest wording everywhere: a fingerprint is
  tamper-evidence against the original hash, not a signature or
  proof of authenticity, since anyone can recompute a hash. The
  generation timestamp is part of the hashed data, so regenerating
  later yields a different fingerprint. Examples gallery
  regenerated (footer fingerprint; the gallery test now normalizes
  the run-dependent hash). 114 unit tests (4 new).

## [0.17.0] - 2027-01-02

### Added
- `prooftab demo`: renders a clearly labeled SAMPLE receipt from
  synthetic sessions built into the tool, so a first-time evaluator
  can see the output in seconds without any agent session files (or
  config) on the machine. Supports `--format md|html|json|csv` and
  `--out` like the receipt commands. Every name, session, file and
  number is fictional (Sample Client, `SAMPLE-0000 — NOT AN
  INVOICE`), and the sample label is unmissable in every format:
  title and banner in Markdown/HTML, `"sample": true` plus a
  `sample_notice` in JSON, and a trailing `sample` CSV column
  (`true` for demo rows, `false` on real receipts; existing column
  order unchanged). Honesty rules hold in the sample too: the rate
  line is the indicative wall-clock estimate, billable hours are
  never invented, and model cost is explicitly not estimated (no
  bundled prices). 110 unit tests (3 new).

## [0.16.0] - 2027-01-02

### Added
- Payment instructions: `--payment-instructions "Bank transfer…"`
  adds a "Payment" section (multi-line text, line breaks kept) to
  Markdown and HTML receipts and digests, a top-level
  `payment_instructions` field in JSON, and a trailing
  `payment_instructions` CSV column (existing column order
  unchanged). Presettable once per client as
  `payment_instructions` in a profile or `[defaults]`; an explicit
  flag wins. The text is written by you for the client, so an email
  in it (e.g. a PayPal address) is kept even in client mode, while
  secrets are still redacted like everywhere else. Markdown/HTML
  injection from pasted lines is escaped, blank-line runs collapse,
  and values over 1000 characters (or an explicitly empty flag)
  fail with exit 2. `prooftab profiles` shows the setting as
  `(set)` instead of printing it. With nothing set there is no
  Payment section — instructions are never invented. 107 unit
  tests (3 new).

## [0.15.0] - 2027-01-01

### Added
- Payment due date: `--due-date 2027-01-15` puts a "Payment due"
  line in the header of Markdown, HTML, JSON (new `payment` object
  in the receipt envelope), CSV (trailing `payment_due_date`/
  `payment_terms_days` columns) and digests. Like `--reference` it
  belongs to one receipt and is rejected in a profile; instead
  preset the terms once as `payment_terms_days = 14` in a profile
  or `[defaults]` (or pass `--payment-terms-days 14`) and the due
  date is computed as the generated date plus that many days,
  shown as "Payment due: YYYY-MM-DD (14 days)". An explicit
  `--due-date` wins over preset terms, and terms are never shown
  beside a date they did not produce. With neither set there is no
  due line — a due date is never invented. Terms must be a whole
  number of days from 0 to 365 and the date must be real
  (exit 2 otherwise). 104 unit tests (3 new).

## [0.14.0] - 2027-01-01

### Added
- Tax line on confirmed billable amounts: `--tax-rate 20
  --tax-label VAT` adds the tax amount and a "Total due" line to
  Markdown, HTML, JSON (new `billing` object in the receipt
  envelope), CSV (trailing `tax_label`/`tax_rate_percent`/
  `billable_subtotal`/`tax_amount`/`total_due`/`total_currency`
  columns) and digests (`value.tax`). Presettable per client as
  `tax_rate`/`tax_label` in a profile or `[defaults]`; flags win.
  The rate is always user-supplied — never bundled or guessed —
  and tax is computed only on explicitly confirmed
  `--billable-hours`, never on the indicative wall-clock estimate,
  so an estimate cannot dress up as an invoice total. Money rounds
  half-up to cents. Rates must be a percent above 0 and at most
  100; labels are single-line, at most 50 characters (exit 2
  otherwise). 101 unit tests (3 new).

## [0.13.0] - 2026-12-29

### Added
- `prooftab doctor`: first-run self-check showing, per agent,
  whether the session folder is missing/empty/populated (with the
  env var to set when it is missing), whether the config parses
  (profile count, price-table summary), and whether git is on PATH
  for commit sections. It counts files only and never reads session
  contents, so its output is safe to paste into a bug report.
  Finding nothing exits 0; only a broken config exits 2.

## [0.12.0] - 2026-12-29

### Added
- Receipt header identity: `--issuer "Name"` adds a "Prepared by"
  line (presettable as `issuer` in a profile or `[defaults]`, flag
  wins) and `--reference INV-2026-001` adds the receipt/invoice
  reference so a receipt can be matched to its invoice. Reference
  identifies one receipt, so — like billable hours — it cannot be
  preset in a profile and is rejected there with a clear message.
  Both appear in Markdown, HTML, JSON and CSV receipts and in
  digests; whitespace is collapsed to one line, empty or
  over-200-character values fail with exit 2.

### Changed
- Receipt JSON is now an envelope — `title`, `client`, `issuer`,
  `reference`, `period`, `mode`, `generated`, plus the previous
  per-session objects under `sessions` — instead of a bare session
  list, so header fields travel with the data. CSV gains trailing
  `issuer`/`reference` columns (existing column order unchanged).

## [0.11.0] - 2026-12-28

### Added
- Project-directory filter: `--cwd-contains TEXT` on `file`,
  `latest`, `scan` and `digest` keeps only sessions whose recorded
  project directory contains TEXT (case-insensitive, Windows
  backslashes normalized either way), so another client's work
  cannot leak into a receipt or digest. Presettable per client as
  `cwd_contains` in a profile (explicit flag wins). Sessions with
  no recorded project directory never match a filter; exclusions
  are counted on stderr, and a filter that matches nothing exits 0
  (digest still renders its zero digest).

## [0.10.0] - 2026-12-28

### Added
- Explicit date ranges for invoicing periods: `scan` and `digest`
  accept `--since YYYY-MM-DD [--until YYYY-MM-DD]` (inclusive local
  calendar dates, `--until` defaults to today), e.g.
  `prooftab scan --since 2026-12-01 --until 2026-12-31 --profile acme`
  for a calendar-month receipt. Range filtering uses each session's
  start date; sessions without a start timestamp are excluded and
  counted on stderr. The receipt header (Markdown and HTML) now
  states the covered period. `--since/--until` cannot combine with
  `--days`/`--week`; malformed dates, reversed ranges and ranges
  longer than 366 days fail with a clear message (exit 2), and an
  empty range still exits 0 like other nothing-found cases.
- `--month YYYY-MM` shortcut on `scan` and `digest` for the common
  whole-calendar-month invoicing period (leap years handled; cannot
  combine with `--days`/`--week`/`--since`/`--until`).
- README/examples screenshots are now self-generated SVG receipts
  (`examples/receipt.svg`, `examples/digest.svg`) instead of PNGs, so
  the images ship with the repository and no manual upload is needed.

## [0.9.3] - 2026-12-27

### Fixed
- Parser hardening for damaged transcripts, all four agents:
  truncated / non-JSON / absurdly nested lines are skipped;
  wrong-typed fields (lists or dicts where payloads, models, tool
  names, paths or counts belong) are ignored instead of crashing;
  token counts are saned — strings, booleans, negatives, `NaN` and
  `Infinity` (which Python's json accepts) never print as totals and
  never raise; naive and timezone-aware timestamps can mix in one
  transcript without a comparison crash; out-of-order and invalid
  timestamps are tolerated; Aider's rounded counts are bounded.
  Zero-valued usage counters are no longer recorded, so receipts stop
  printing `tool: 0`-style noise.
- Redaction (P0) gaps closed: JSON-style assignments
  (`"api_key": "..."`), quoted passwords containing spaces,
  `Authorization: Basic …`, passwords embedded in URLs
  (`scheme://user:pass@host`), JWTs, and more vendor token shapes
  (Stripe `sk_live_`, Slack `xoxb-`, Google `AIza…`, GitLab `glpat-`,
  Hugging Face `hf_`, npm `npm_`, PyPI `pypi-`, AWS `ASIA…` session
  keys, `sk-ant-`/`sk-proj-`), plus truncated private-key blocks
  with no END line. Word boundaries stop false positives:
  "risk-management-plan", commit SHAs, file paths and ordinary prose
  stay readable.
- Performance: private-key redaction is now a linear scan (a lazy
  regex took >20 s on 2 MB of unterminated BEGIN headers; now
  ~0.02 s), and the email/URL patterns use bounded quantifiers so a
  megabyte single-token line (base64 blob in a prompt) no longer
  backtracks quadratically and hangs the render. A 50k-line /
  16 MB transcript loads in ~0.4 s.

### Added
- `CONTRIBUTING.md` (zero-dependency, local-first, honesty and
  redaction-P0 rules; new agent formats need verifiable format
  evidence and a synthetic fixture) and GitHub issue templates for
  bug reports and feature requests. 79 unit tests (15 new:
  malformed input per agent, adversarial redaction, performance
  smoke).

## [0.9.2] - 2026-12-27

### Changed
- CLI surface freeze audit, ahead of a future PyPI release. Help text
  completed everywhere: top-level positioning, runnable examples, and
  the exit-code contract; every subcommand and option now documents
  its default (`--source`, `--count`, `--format`, `--currency`,
  `--days`, …), and `digest --help` states that csv is per-session.
- Exit codes unified: 0 on success — including "nothing found" for
  `latest`/`scan`/`list`, matching `digest`'s empty-period behavior
  (previously 1) — and 2 for bad arguments, config, and file errors.
  Receipts go to stdout (or `--out`); notes and errors go to stderr.

### Fixed
- `--out` to an unwritable path no longer dumps a traceback; it
  reports `prooftab: cannot write …` and exits 2. `--out` and `file`
  paths now expand `~`. Unreadable session files fail the same clean
  way, and `file` distinguishes "not found" from "not a regular
  file" (both exit 2, previously 1).
- Negative, zero, `nan` or `inf` `--rate` / `--billable-hours` are
  rejected with exit 2 instead of printing negative money lines on a
  receipt; a profile `rate = nan`/`inf` is rejected too. `--count`,
  `scan --days` and `list --days` must be at least 1 (as `digest`
  already required). `--currency` is trimmed/upper-cased like the
  config value and must be non-empty.
- Piping output into a closed pipe (`prooftab latest | head`) ends
  quietly instead of raising `BrokenPipeError`.
- Package metadata completed for PyPI: authors, explicit Markdown
  readme, more keywords, description now names all four supported
  agents. Still not published to PyPI (needs the maintainer's
  account); install from GitHub as before. 64 unit tests (8 new).

## [0.9.1] - 2026-12-27

### Added
- Examples gallery (`examples/README.md`): one receipt per supported
  agent (Codex, Claude Code, Gemini CLI, Aider), HTML receipt and
  weekly digest with screenshots (`examples/receipt.png`,
  `examples/digest.png`), a git-commits receipt, a cost-estimate
  receipt using the clearly-labeled placeholder table in
  `examples/prices.example.toml` (invented numbers, not real model
  prices), and a client vs internal redaction pair. All samples are
  generated from the synthetic test fixtures by
  `examples/generate_examples.py` and are reproducible except for
  the `Generated:` timestamp; no real session, secret, or email is
  included. README gained a screenshot, 30-second start, supported
  agents table, and honesty-principles section. Docs only; no CLI
  behavior change. 56 unit tests (3 new: gallery regeneration,
  sample redaction, README/examples link targets).

## [0.9.0] - 2026-12-27

### Added
- PDF export via the HTML print stylesheet: open a `--format html`
  receipt (or digest) in a browser and print / save as PDF. The shared
  stylesheet now sets `@page` margins with `size:auto` (your printer's
  A4 or Letter, not a forced paper size) and a "ProofTab · page X of
  Y" margin-box footer, keeps session cards, summary stats, headings
  and table rows from splitting across pages (`break-inside:avoid`,
  repeating `thead`/`tfoot` for tables), and forces brand colors to
  print (`print-color-adjust:exact`) so the dark header stays crisp
  instead of washing out. Screen layout is unchanged. Margin-box
  footers need Chrome 131+; Firefox and Safari ignore them and print
  the same pages without the footer. There is still no native PDF
  writer — that stays demand-driven (see ROADMAP). Verified by
  printing a 12-session receipt to PDF in headless Chromium (4 pages,
  no split cards, footer on every page; A4 honored when selected).
  53 unit tests (3 new).

## [0.8.0] - 2026-12-27

### Added
- Cost estimation from a user-supplied price table — ProofTab still
  bundles no model prices and never guesses one. Add `[prices]` to
  `~/.prooftab.toml` with per-1M-token `input`/`output` prices (plus
  optional `cache_read`/`cache_write`/`other`) per model pattern
  (`[prices.models."claude-*"]`; exact name beats the longest `*`
  prefix) and a `currency`. Receipts, `scan`, and `digest` then show
  per-model tokens and estimated cost with the total, labeled as an
  estimate from the user-supplied table, in Markdown/HTML/JSON/CSV.
  With no table, cost is explicitly "not estimated" and tokens are
  reported as recorded; a model with no matching entry, or a token
  bucket the entry does not price, is listed as unpriced and the
  total is labeled a partial estimate. Token buckets are normalized
  per vendor semantics (Codex/Gemini cached tokens are a subset of
  input and are not double-charged; Claude cache counters are
  additive; Aider cache hit/write amounts are now parsed). Invalid
  prices, unknown keys/sections, and bad patterns fail with a clear
  message and exit 2, never a traceback; the Python 3.10 fallback
  TOML parser now reads quoted dotted/star section names. 50 unit
  tests (8 new).

## [0.7.0] - 2026-12-27

### Added
- Git-aware receipts: receipts list the commits that landed in the
  session's project repository during the session window (short SHA,
  commit time, subject, author, files/insertions/deletions diffstat),
  and `digest` lists every commit in the period across the covered
  projects, deduplicated by SHA. Read-only via the system `git log`
  (5s timeout, capped at 100 commits per window); no git binary, no
  repository, a missing directory, or a timeout silently omits the
  section instead of failing. On by default; `--no-git` omits it, and
  `git = false` in a client profile presets that (explicit `--git`
  overrides). Commit subjects and author names go through the same
  redaction as session text, and author emails are redacted in client
  mode (kept in internal mode, JSON only). Honesty footnote included:
  listed commits are every commit in the repo during the window,
  matched by commit time — not claimed to be made by the agent.
  Markdown/HTML/JSON carry the full list; CSV gains
  `git_commits`/`git_insertions`/`git_deletions` count columns.
  42 unit tests (5 new, against a real temporary git repository).

## [0.6.0] - 2026-12-27

### Added
- Weekly digest mode: `prooftab digest` aggregates all supported
  agents' sessions over a calendar window — last N local days
  (`--days`, default 7) or one ISO week (`--week 2026-W52`,
  Monday–Sunday) — into a per-day summary: sessions, agent wall-clock
  time, files changed, test pass/fail per day and for the whole
  period, sessions by agent, token totals, and an indicative value
  (with `--rate`) or confirmed billable line (only with explicit
  `--billable-hours`; never preset). Supports `--profile` and
  `--format md|html|json` with the same client-mode redaction as
  receipts; `--out` writes the file. An empty period still renders a
  zero digest with exit 0, so it can run on a schedule. Sample in
  `examples/sample-digest.md`. 37 unit tests.

## [0.5.0] - 2026-12-27

### Added
- Gemini CLI session support: current JSONL recordings and legacy
  single-JSON sessions under `~/.gemini/tmp/<project>/chats/`
  (`$GEMINI_CLI_HOME` honored), including the recorder's re-appended
  message updates, `$set`/`$patch`/`$rewindTo` mutation lines, tool
  calls (`run_shell_command`, `write_file`, `replace`, `read_file`),
  per-message token counters, and project-dir recovery from the
  `.project_root` marker. Tool-result messages are not prompts.
- Aider session support: `.aider.chat.history.md` at the repo root
  (current directory, or `$AIDER_CHAT_HISTORY_FILE`) is split into one
  session per run — prompts (`#### ` lines), model announcements,
  `Applied edit to` file changes, commits, rounded token counts, and
  `/run` commands. Aider records no end time, so duration stays
  unknown rather than invented.
- `--source gemini|aider` on `latest`/`scan`/`list`; discovery covers
  all four agents by default. 30 unit tests.

### Notes
- Cursor is deliberately not supported yet: its chats live in an
  undocumented SQLite store (`state.vscdb`, `cursorDiskKV`) whose
  layout changes between releases, with no vendor-published format to
  verify against. See ROADMAP.

## [0.4.0] - 2026-12-27

### Added
- Client profiles: save client/project/rate/currency/mode/format presets
  in `~/.prooftab.toml` (`[profiles.<name>]`, plus optional `[defaults]`)
  and reuse them with `--profile <name>` on `file`/`latest`/`scan`.
  Explicit flags override the profile, which overrides `[defaults]`.
  `--config PATH` (or `$PROOFTAB_CONFIG`) points at another file, and
  `prooftab profiles` lists what is defined. Unknown profiles/settings
  and invalid values fail with a clear message, not a traceback.
  Billable hours deliberately cannot be preset — they are confirmed per
  receipt with `--billable-hours`, never carried over from a profile.
  Still zero dependencies (stdlib `tomllib` on Python 3.11+, a small
  built-in parser for the documented subset on 3.10).

## [0.3.0] - 2026-12-27

### Added
- HTML receipt format (`--format html`): a single self-contained,
  printable page (no external assets, print stylesheet included) with a
  summary card row (agent time, files changed, test runs, indicative or
  billable value) and per-session cards. Same redaction and trimming as
  the Markdown receipt; all session text is HTML-escaped. Send it to a
  client as-is or print it to PDF from the browser.

## [0.2.0] - 2026-12-26

### Added
- Packaging: `pyproject.toml` with `prooftab` console entry point, so the
  tool installs with `pip install` / `pipx install` (from GitHub for now;
  not yet on PyPI). Zero runtime dependencies, Python >= 3.10.
- `prooftab --version` now prints `prooftab 0.2.0`; the version string has
  a single source of truth (`VERSION` in `prooftab.py`, read dynamically
  by the package metadata).
- CI live: GitHub Actions test matrix (Ubuntu + Windows, Python
  3.10/3.12/3.13), first run green 6/6.
- `ROADMAP.md` and this changelog.

### Notes
- The single-file workflow still works: `python prooftab.py latest`.

## [0.1.0] - 2026-12-26

### Added
- First release. Parses local Codex (`~/.codex/sessions`) and Claude Code
  (`~/.claude/projects`) JSONL session transcripts defensively.
- Commands: `latest`, `file`, `scan --days N`, `list`.
- Client mode (default) redacts API keys, tokens, passwords, private keys
  and email addresses, and trims detail; internal mode keeps more.
- Markdown / JSON / CSV receipts with prompts, files changed, commands and
  test pass/fail, duration, and model usage counters.
- `--client`, `--project`, `--rate`/`--currency` indicative value line, and
  `--billable-hours` for confirmed billable time (agent wall-clock time is
  never presented as billable time).
- 8 unit tests on synthetic Codex/Claude fixtures; sample receipt in
  `examples/`.
