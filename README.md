# ProofTab

**Receipts for work your coding agent did** — turn Codex, Claude Code,
Gemini CLI, and Aider session transcripts into a client-ready work
receipt: what was asked, what files changed, what tests ran and
whether they passed, how long it took, and what it consumed.

![ProofTab HTML receipt](examples/receipt.svg)

Freelancers and small agencies increasingly ship client work with
coding agents — but the proof of work is buried in a local session
transcript nobody can read. ProofTab reads those transcripts on your
own machine and produces a clean receipt you can send as-is
(Markdown or printable HTML/PDF), plus a weekly digest per client.
Local-first, standard-library Python only, nothing leaves your
machine. See the [examples gallery](examples/README.md) for sample
receipts from every supported agent.

## 30-second start

Python 3.10+, zero dependencies. Not on PyPI yet — install from GitHub:

```bash
pipx install git+https://github.com/miaotingxu2/ProofTab.git

# see the output first: a synthetic SAMPLE receipt, no session
# files needed (every format is labeled SAMPLE, not a real receipt)
prooftab demo
prooftab demo --format html --out demo.html

# write a starter config to edit (never overwrites an existing one)
prooftab init

# receipt for your most recent session (any supported agent)
prooftab latest --client "Acme Store" --rate 80 --format html --out receipt.html

# weekly digest for a client
prooftab digest --days 7 --client "Acme Store" --rate 80

# with a saved client preset (see Client profiles below)
prooftab latest --profile acme
```

Or skip installing entirely: it is a single file, so clone the repo
(or just download `prooftab.py`) and run `python3 prooftab.py ...`
instead of `prooftab ...` everywhere below.

## Supported agents

| Agent | Session source | Notes |
|---|---|---|
| Codex | `~/.codex/sessions/` rollout JSONL | `$CODEX_HOME`, `%APPDATA%\codex\sessions\` on Windows |
| Claude Code | `~/.claude/projects/` JSONL | `$CLAUDE_CONFIG_DIR/projects` |
| Gemini CLI | `~/.gemini/tmp/<project>/chats/` | current JSONL and legacy single-JSON recordings; `$GEMINI_CLI_HOME` |
| Aider | `.aider.chat.history.md` in the repo root | one session per run in the file; `$AIDER_CHAT_HISTORY_FILE` |

Cursor is not supported yet: its chats live in an undocumented
SQLite store whose layout changes between releases, so there is no
verifiable format to parse against (see [ROADMAP.md](ROADMAP.md)).

## Honesty principles

- **Wall-clock ≠ billable.** Agent time is reported as wall clock;
  the rate line is labeled an estimate, and `--billable-hours` is
  the only confirmed figure. Billable hours cannot be preset in a
  profile — you confirm them per receipt.
- **No bundled prices.** ProofTab ships no model price table and
  never guesses one. Cost appears only from prices you supply
  yourself, labeled an estimate (see Cost estimation).
- **Redaction first.** API keys, tokens, passwords, and private
  keys are redacted in both modes; client mode (the default) also
  redacts email addresses and trims detail. Commit subjects and
  author emails go through the same redaction.
- **Commits are not claimed.** Listed commits are everything that
  landed in the project repo during the window, matched by commit
  time — not asserted to be the agent's work.
- **Fingerprint ≠ signature.** Every receipt and digest carries a
  SHA-256 fingerprint of its data (see below). It is tamper-evidence
  against the original hash, not proof of authenticity — anyone can
  recompute a hash.

## Quick start

```bash
# most recent session on this machine (any supported agent)
python3 prooftab.py latest --client "Acme Store" --rate 80

# a specific session file
python3 prooftab.py file ~/.codex/sessions/2026/12/26/rollout-*.jsonl

# aggregate the last 7 days into one receipt
python3 prooftab.py scan --days 7 --out weekly-receipt.md

# or a calendar month for an invoice (--month, or an explicit
# --since/--until range of inclusive local dates)
python3 prooftab.py scan --month 2026-12 \
    --profile acme --out december-receipt.html

# weekly digest: per-day summary for a client (last 7 days by default,
# or one ISO week); empty periods still render, so it suits a schedule
python3 prooftab.py digest --profile acme --out digest.html
python3 prooftab.py digest --week 2026-W52 --client "Acme Store" --rate 80

# printable HTML receipt to send a client (or print to PDF)
python3 prooftab.py latest --client "Acme Store" --rate 80 \
    --format html --out receipt.html

# see what session files exist
python3 prooftab.py list

# first run / nothing found? check discovery, config and git
# (counts files only, never reads session contents)
python3 prooftab.py doctor

# no sessions yet? render the synthetic SAMPLE receipt instead
# (md/html/json/csv, labeled SAMPLE in every format)
python3 prooftab.py demo --format json

# check a JSON receipt/digest against its fingerprint
python3 prooftab.py verify receipt.json

# reuse a saved client preset (see Client profiles below)
python3 prooftab.py latest --profile acme --out receipt.html
```

## Client profiles

Stop retyping `--client/--project/--rate` for every receipt. Run
`prooftab init` to write a commented starter `~/.prooftab.toml`
(it never overwrites an existing config; `--config PATH` writes
elsewhere, and `--client`/`--issuer`/`--rate` prefill the example
profile), then edit the example values. Or write it yourself:

```toml
[defaults]
currency = "USD"
format = "html"

[profiles.acme]
client = "Acme Store"
issuer = "Your Name"
project = "Shop fixes"
rate = 80
cwd_contains = "shop-api"
tax_rate = 20
tax_label = "VAT"
payment_terms_days = 14
payment_instructions = "Bank transfer — IBAN on file, quote the reference"
```

Then `prooftab latest --profile acme`. Explicit flags override the
profile, which overrides `[defaults]`. `prooftab profiles` lists what is
defined; `--config PATH` (or `$PROOFTAB_CONFIG`) uses another file.
Billable hours cannot be preset on purpose — confirm them per receipt
with `--billable-hours`. The same goes for `--reference INV-2026-001`,
the receipt/invoice reference shown in the header: it identifies one
receipt, so it is set per receipt and rejected in a profile. Your own
name (`issuer`, "Prepared by") presets fine, in a profile or
`[defaults]`. Header fields appear in Markdown, HTML, JSON and CSV
output alike. `cwd_contains` scopes the profile to one
project directory: only sessions recorded under a directory containing
that text (case-insensitive) reach the receipt or digest, so another
client's work cannot leak in; `--cwd-contains TEXT` does the same
without a profile, and sessions with no recorded directory never
match a filter. Payment terms preset the same way
(`payment_terms_days = 14`): the header then shows "Payment due"
as the generated date plus that many days. A specific
`--due-date 2027-01-15` belongs to one receipt, so it cannot be
preset, and it wins over preset terms when given. How to pay
presets the same way (`payment_instructions`, multi-line text is
kept): receipts and digests gain a "Payment" section. That text is
yours for the client, so an email in it is kept even in client
mode, while secrets are still redacted; `prooftab profiles` shows
it only as `(set)`.

## Cost estimation (your prices, never ours)

ProofTab bundles **no model prices** and never guesses one. If you add
a `[prices]` table to `~/.prooftab.toml`, receipts, `scan`, and
`digest` show per-model tokens and an estimated cost (Markdown, HTML,
JSON, and CSV), labeled as an estimate from your table — not a bill.
Without a table, cost is explicitly "not estimated" and tokens are
reported as recorded.

```toml
[prices]
currency = "USD"

# PLACEHOLDER numbers for illustration only — these are NOT real
# prices. Fill in the per-1M-token prices from your own bill/plan.
[prices.models."claude-*"]
input = 1.0        # per 1M input tokens
output = 2.0       # per 1M output tokens
cache_read = 0.1   # optional; omit = cache tokens listed unpriced
cache_write = 1.25 # optional

[prices.models."gpt-5.2"]
input = 1.0
output = 2.0
cache_read = 0.1
```

Matching: an exact model name beats a trailing-`*` prefix pattern,
and among prefixes the longest wins (`claude-sonnet-*` over
`claude-*`; `"*"` matches everything). Always quote the pattern.
`input` and `output` are required (0 is allowed); `cache_read`,
`cache_write`, and `other` (e.g. Gemini thought tokens) are optional —
a bucket you do not price is listed as unpriced and the total is
labeled a partial estimate, as is a model with no matching entry.
Cached tokens are not double-charged: Codex/Gemini report them as a
subset of input, Claude Code as separate counters, and ProofTab
normalizes accordingly. `prooftab profiles` shows the configured
patterns; invalid prices or unknown keys fail with a clear message.

On Windows, use `python` instead of `python3`. Session files are
discovered automatically from the locations in the Supported agents
table above; use `--source codex|claude|gemini|aider` on
`latest`/`scan`/`digest`/`list` to narrow discovery.

## Options

| Flag | What it does |
|---|---|
| `--mode client\|internal` | Client mode (default) redacts emails and trims detail; internal keeps emails and full detail (secrets redacted in both) |
| `--client "Name"` | Adds a "Prepared for" header |
| `--issuer "Name"` | Adds a "Prepared by" header (presettable as `issuer` in a profile) |
| `--reference INV-2026-001` | Receipt/invoice reference in the header (per receipt; cannot be preset) |
| `--project "Title"` | Report title |
| `--rate 80 --currency USD` | Adds an indicative value line from agent wall-clock time |
| `--billable-hours 2.5` | Confirmed billable hours; replaces the estimate |
| `--tax-rate 20 --tax-label VAT` | Tax percent + label on the confirmed billable amount, with a Total due line (presettable as `tax_rate`/`tax_label`; never applied to the indicative estimate) |
| `--due-date 2027-01-15` / `--payment-terms-days 14` | "Payment due" header line: explicit date per receipt (cannot be preset), or generated date + N days (presettable as `payment_terms_days`); explicit date wins |
| `--payment-instructions "Bank transfer…"` | "Payment" section with how to pay (multi-line; presettable as `payment_instructions`; payee email kept, secrets still redacted) |
| `--format md\|html\|json\|csv` | Output format (`html` = printable client receipt; receipt JSON is an envelope with header fields plus a `sessions` list; `digest` takes md/html/json) |
| `--days N` / `--week 2026-W52` | `digest` window: last N local days (default 7) or one ISO week |
| `--since YYYY-MM-DD [--until YYYY-MM-DD]` | `scan`/`digest` explicit inclusive date range; period is stated on the receipt |
| `--month YYYY-MM` | `scan`/`digest` whole calendar month (invoicing period shortcut) |
| `--profile acme` | Saved preset from `~/.prooftab.toml` (flags override it) |
| `--config path.toml` | Use a different config file |
| `--no-git` | Omit repo commits from the receipt/digest (on by default; `git = false` in a profile presets this) |
| `--out file.md` | Write to a file instead of stdout |

## What a receipt contains

- Summary: agent time, files changed, test runs with pass/fail, model
  usage, and (only with your `[prices]` table) estimated model cost
  per model
- Per session: what was asked, files changed, commits that landed in
  the project repo during the session window (short SHA, subject,
  author, diffstat; digests list the whole period), commands run
  (tests first in client mode), the agent's final summary, errors
  encountered
- Redaction of API keys, tokens, passwords, private keys, and (in
  client mode) email addresses — commit subjects and author emails
  included

See the [examples gallery](examples/README.md): one receipt per
agent, HTML receipt and weekly digest (with screenshots), a
git-commits receipt, a cost-estimate receipt, and a client vs
internal redaction pair — all generated from synthetic fixtures by
`examples/generate_examples.py`.

## Fingerprint and verify

Every receipt, digest and demo output carries a fingerprint:
`sha256:<hex>` over a canonical JSON form of its data (sorted keys,
numbers normalized, the fingerprint field itself excluded). The same
generation shows the same fingerprint in Markdown/HTML (footer),
JSON (top-level `fingerprint` field) and CSV (trailing `fingerprint`
column). The generation timestamp is part of the hashed data, so
regenerating later produces a different fingerprint.

```bash
prooftab latest --format json --out receipt.json
prooftab verify receipt.json   # exit 0 = unchanged, 2 = mismatch
```

`verify` recomputes the hash from the file's contents and compares.
It also exits 2 for a missing fingerprint (receipts from before
v0.18), a malformed fingerprint, invalid JSON, or an unreadable
file — never a traceback.

Honest limits: a fingerprint is **tamper-evidence against the
original hash, not a signature and not proof of authenticity**.
Anyone who changes the data can also recompute the hash; the check
only helps when the original fingerprint reached you through a
channel you trust (e.g. the footer of the HTML you were sent, or a
hash quoted in email) and you compare the JSON against that.

## Exporting PDF

PDF export goes through the HTML receipt — there is no native PDF
writer (yet; it will only be added if the browser route proves not
enough). Generate the HTML, open it in your browser, then:

1. Press `Ctrl+P` (Windows/Linux) or `Cmd+P` (macOS).
2. Choose **Save as PDF** as the destination.
3. Paper size: A4 or Letter, whichever you normally send — the
   stylesheet uses `size:auto`, so your selection is respected, with
   print margins already set. Leave margins on **Default**.
4. Background graphics: leave it on if offered. The stylesheet forces
   brand colors to print (`print-color-adjust:exact`), so the dark
   header and accent stay crisp either way in Chrome; for an
   ink-saving copy, pick grayscale/draft in your printer settings
   instead.

Session cards, the summary stats, and headings are kept from splitting
across pages, and Chrome 131+ adds a "ProofTab · page X of Y" footer
to every page. Firefox and Safari print the same layout but ignore
the page footer (they do not support CSS margin boxes yet). The same
steps work for `digest --format html`.

## Honest limitations

- Session file formats are internal to each agent and change
  between versions. Parsers are defensive, but a format change can
  drop fields until updated.
- Wall-clock agent time is not billable time. The rate line is labeled
  an estimate; use `--billable-hours` for invoices.
- Token counts are reported as recorded; no price table is bundled,
  so any cost shown is an estimate from prices you supplied yourself
  (see Cost estimation) — check them against your bill. Aider prints
  rounded counts (e.g. `2.4k`) and records no session end time, so
  Aider durations stay unknown.
- Listed commits are every commit in the project repo during the
  window, matched by commit time — ProofTab does not claim the agent
  made them. Git access is read-only (`git log` via the system git,
  5s timeout); if git or the repo is unavailable the section is
  silently omitted. `--no-git` turns it off.

## Development

```bash
python3 -m unittest discover -s tests -v
python3 examples/generate_examples.py   # regenerate the gallery
```

Roadmap: [ROADMAP.md](ROADMAP.md) · Changes:
[CHANGELOG.md](CHANGELOG.md) · Examples:
[examples/README.md](examples/README.md) · Contributing:
[CONTRIBUTING.md](CONTRIBUTING.md)

## License

MIT
