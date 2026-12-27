# ProofTab

**Receipts for work your coding agent did.**

Freelancers and small agencies increasingly ship client work with coding
agents — but the proof of work is buried in a local JSONL transcript
nobody can read. This tool reads those transcripts on your own machine
and produces a clean receipt: what was asked, what files changed, what
commands and tests ran, whether they passed, how long it took, and how
much model usage it consumed.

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
# most recent session on this machine (Codex or Claude Code)
python3 prooftab.py latest --client "Acme Store" --rate 80

# a specific session file
python3 prooftab.py file ~/.codex/sessions/2026/12/26/rollout-*.jsonl

# aggregate the last 7 days into one weekly receipt
python3 prooftab.py scan --days 7 --out weekly-receipt.md

# printable HTML receipt to send a client (or print to PDF)
python3 prooftab.py latest --client "Acme Store" --rate 80 \
    --format html --out receipt.html

# see what session files exist
python3 prooftab.py list
```

On Windows, use `python` instead of `python3`. Session files are
discovered automatically:

- Codex: `~/.codex/sessions/` (or `%APPDATA%\codex\sessions\`, or `$CODEX_HOME`)
- Claude Code: `~/.claude/projects/` (or `$CLAUDE_CONFIG_DIR/projects`)

## Options

| Flag | What it does |
|---|---|
| `--mode client\|internal` | Client mode (default) redacts emails and trims detail; internal keeps everything |
| `--client "Name"` | Adds a "Prepared for" header |
| `--project "Title"` | Report title |
| `--rate 80 --currency USD` | Adds an indicative value line from agent wall-clock time |
| `--billable-hours 2.5` | Confirmed billable hours; replaces the estimate |
| `--format md\|html\|json\|csv` | Output format (`html` = printable client receipt) |
| `--out file.md` | Write to a file instead of stdout |

## What a receipt contains

- Summary: agent time, files changed, test runs with pass/fail, model usage
- Per session: what was asked, files changed, commands run (tests first
  in client mode), the agent's final summary, errors encountered
- Redaction of API keys, tokens, passwords, private keys, and (in
  client mode) email addresses

See [examples/sample-receipt.md](examples/sample-receipt.md) and
[examples/sample-receipt.html](examples/sample-receipt.html).

## Honest limitations

- Session file formats are internal to Codex / Claude Code and change
  between versions. Parsers are defensive, but a format change can
  drop fields until updated.
- Wall-clock agent time is not billable time. The rate line is labeled
  an estimate; use `--billable-hours` for invoices.
- Token counts are reported as recorded; no price table is bundled, so
  no invented dollar cost.

## Development

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT
