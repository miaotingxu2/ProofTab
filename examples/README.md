# ProofTab examples

Every sample here is generated from the synthetic session fixtures in
[`../tests/fixtures/`](../tests/fixtures/) — fake client ("Acme
Store"), fake project paths (`/home/dev/...`), a fake API key and a
`dev@example.com` address that exist only to prove redaction works.
No real session, secret, or email is in any sample.

Regenerate all of them (only the `Generated:` line changes):

```bash
python3 examples/generate_examples.py
```

The commands below are the equivalent one-off invocations from the
repo root; the script additionally normalizes machine temp paths
back to the fictional `/home/dev/...` paths and pins the timezone
so samples are stable wherever they are regenerated.

## Screenshots

![HTML receipt](receipt.svg)

![Weekly digest](digest.svg)

## One receipt per agent

| Sample | What it shows | Command |
|---|---|---|
| [codex-receipt.md](codex-receipt.md) | Codex rollout session: prompt, patched files, test run | `prooftab file tests/fixtures/codex-session.jsonl --client "Acme Store" --rate 80` |
| [claude-code-receipt.md](claude-code-receipt.md) | Claude Code session: Edit + Bash tool calls, token usage | `prooftab file tests/fixtures/claude-session.jsonl --client "Acme Store" --rate 80` |
| [gemini-cli-receipt.md](gemini-cli-receipt.md) | Gemini CLI JSONL recording: tool calls, cached/thought tokens | `prooftab file tests/fixtures/gemini-session.jsonl --client "Acme Store" --rate 80` |
| [aider-receipt.md](aider-receipt.md) | Aider history file: two runs in one file, one session each | `prooftab file path/to/.aider.chat.history.md --client "Acme Store" --rate 80` |

## Formats and features

| Sample | What it shows | Command |
|---|---|---|
| [sample-receipt.md](sample-receipt.md) | Combined Markdown receipt (Codex + Claude Code) | `prooftab file tests/fixtures/codex-session.jsonl tests/fixtures/claude-session.jsonl --client "Acme Store" --rate 80` |
| [sample-receipt.html](sample-receipt.html) | Printable HTML receipt, no external assets; print to PDF from the browser | add `--format html --out receipt.html` to the above |
| [sample-digest.md](sample-digest.md) | Weekly digest across all four agents, per-day summary | `prooftab digest --week 2026-W52 --client "Acme Store" --rate 80` |
| [sample-digest.html](sample-digest.html) | The same digest as printable HTML | `prooftab digest --week 2026-W52 --format html --out digest.html` |
| [receipt-with-git-commits.md](receipt-with-git-commits.md) | Commits that landed in the project repo during the session window, with diffstat (not claimed to be the agent's) | on by default when the project is a git repo; `--no-git` omits |
| [receipt-with-cost-estimate.md](receipt-with-cost-estimate.md) | Per-model estimated cost from a user-supplied price table | `prooftab file <sessions> --config examples/prices.example.toml` |
| [prices.example.toml](prices.example.toml) | The price table used above — **placeholder numbers invented for illustration, not real model prices** | copy to `~/.prooftab.toml` and fill in your own |
| [redaction-client.md](redaction-client.md) | Client mode (default): fake API key **and** email redacted | `prooftab file tests/fixtures/codex-session.jsonl --mode client` |
| [redaction-internal.md](redaction-internal.md) | Internal mode: fake API key still redacted, email kept | `prooftab file tests/fixtures/codex-session.jsonl --mode internal` |

Honesty rules visible in every sample: agent wall-clock time is
never presented as billable time (the rate line is labeled an
estimate; `--billable-hours` is the confirmed figure), no model
prices are bundled or guessed (cost appears only from your own
table, labeled an estimate), and secrets are redacted in both
modes.
