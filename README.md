# ProofTab

**Receipts for work your coding agent did.**

Freelancers and small agencies increasingly ship client work with coding
agents — but the proof of work is buried in a local session transcript
nobody can read. This tool reads those transcripts on your own machine
and produces a clean receipt: what was asked, what files changed, what
commands and tests ran, whether they passed, how long it took, how
much model usage it consumed, and which commits landed in the project
repo during the session.

Local-first. Standard-library Python only. Nothing leaves your machine.
Secrets and email addresses are redacted in client mode.

## Install

Python 3.10+, zero dependencies. Not on PyPI yet — install from GitHub:

```bash
pipx install git+https://github.com/miaotingxu2/ProofTab.git
# or
pip install git+https://github.com/miaotingxu2/ProofTab.git

prooftab --version
prooftab latest --client "Acme Store" --rate 80
```

Or skip installing entirely: it is a single file, so clone the repo (or
just download `prooftab.py`) and run it directly, as below.

## Quick start

```bash
# most recent session on this machine (any supported agent)
python3 prooftab.py latest --client "Acme Store" --rate 80

# a specific session file
python3 prooftab.py file ~/.codex/sessions/2026/12/26/rollout-*.jsonl

# aggregate the last 7 days into one receipt
python3 prooftab.py scan --days 7 --out weekly-receipt.md

# weekly digest: per-day summary for a client (last 7 days by default,
# or one ISO week); empty periods still render, so it suits a schedule
python3 prooftab.py digest --profile acme --out digest.html
python3 prooftab.py digest --week 2026-W52 --client "Acme Store" --rate 80

# printable HTML receipt to send a client (or print to PDF)
python3 prooftab.py latest --client "Acme Store" --rate 80 \
    --format html --out receipt.html

# see what session files exist
python3 prooftab.py list

# reuse a saved client preset (see Client profiles below)
python3 prooftab.py latest --profile acme --out receipt.html
```

## Client profiles

Stop retyping `--client/--project/--rate` for every receipt. Save presets
in `~/.prooftab.toml`:

```toml
[defaults]
currency = "USD"
format = "html"

[profiles.acme]
client = "Acme Store"
project = "Shop fixes"
rate = 80
```

Then `prooftab latest --profile acme`. Explicit flags override the
profile, which overrides `[defaults]`. `prooftab profiles` lists what is
defined; `--config PATH` (or `$PROOFTAB_CONFIG`) uses another file.
Billable hours cannot be preset on purpose — confirm them per receipt
with `--billable-hours`.

On Windows, use `python` instead of `python3`. Session files are
discovered automatically:

- Codex: `~/.codex/sessions/` (or `%APPDATA%\codex\sessions\`, or `$CODEX_HOME`)
- Claude Code: `~/.claude/projects/` (or `$CLAUDE_CONFIG_DIR/projects`)
- Gemini CLI: `~/.gemini/tmp/<project>/chats/` (or `$GEMINI_CLI_HOME`),
  current JSONL recordings and legacy single-JSON sessions
- Aider: `.aider.chat.history.md` in the current directory / repo root
  (or `$AIDER_CHAT_HISTORY_FILE`); one session per run in the file

Use `--source codex|claude|gemini|aider` on `latest`/`scan`/`digest`/`list` to
narrow discovery. Cursor is not supported yet: its chats live in an
undocumented SQLite store whose layout changes between releases, so
there is no verifiable format to parse against (see ROADMAP).

## Options

| Flag | What it does |
|---|---|
| `--mode client\|internal` | Client mode (default) redacts emails and trims detail; internal keeps everything |
| `--client "Name"` | Adds a "Prepared for" header |
| `--project "Title"` | Report title |
| `--rate 80 --currency USD` | Adds an indicative value line from agent wall-clock time |
| `--billable-hours 2.5` | Confirmed billable hours; replaces the estimate |
| `--format md\|html\|json\|csv` | Output format (`html` = printable client receipt; `digest` takes md/html/json) |
| `--days N` / `--week 2026-W52` | `digest` window: last N local days (default 7) or one ISO week |
| `--profile acme` | Saved preset from `~/.prooftab.toml` (flags override it) |
| `--config path.toml` | Use a different config file |
| `--no-git` | Omit repo commits from the receipt/digest (on by default; `git = false` in a profile presets this) |
| `--out file.md` | Write to a file instead of stdout |

## What a receipt contains

- Summary: agent time, files changed, test runs with pass/fail, model usage
- Per session: what was asked, files changed, commits that landed in
  the project repo during the session window (short SHA, subject,
  author, diffstat; digests list the whole period), commands run
  (tests first in client mode), the agent's final summary, errors
  encountered
- Redaction of API keys, tokens, passwords, private keys, and (in
  client mode) email addresses — commit subjects and author emails
  included

See [examples/sample-receipt.md](examples/sample-receipt.md) and
[examples/sample-receipt.html](examples/sample-receipt.html).

## Honest limitations

- Session file formats are internal to each agent and change
  between versions. Parsers are defensive, but a format change can
  drop fields until updated.
- Wall-clock agent time is not billable time. The rate line is labeled
  an estimate; use `--billable-hours` for invoices.
- Token counts are reported as recorded; no price table is bundled, so
  no invented dollar cost. Aider prints rounded counts (e.g. `2.4k`)
  and records no session end time, so Aider durations stay unknown.
- Listed commits are every commit in the project repo during the
  window, matched by commit time — ProofTab does not claim the agent
  made them. Git access is read-only (`git log` via the system git,
  5s timeout); if git or the repo is unavailable the section is
  silently omitted. `--no-git` turns it off.

## Development

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT
