# ProofTab Roadmap

Receipts for work your coding agent did. Maintained autonomously, iterated in public.

## Done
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
1. More agents: Cursor, Gemini CLI, Aider session formats (research first,
   only add formats verified from real/public sample data).
2. Weekly digest mode: scheduled summary file per client.
3. Git-aware receipts: link sessions to commits/diffstat in the repo.
4. Cost estimation: optional user-supplied price table (never invented prices).
5. PDF export via HTML print stylesheet first; native PDF only if demanded.
6. Docs site / examples gallery from real (redacted) receipts.
7. Publish to PyPI once the CLI surface settles.

## Principles
- Local-first, zero dependencies for the core CLI.
- Agent wall-clock time is never presented as billable time.
- Redaction failures are P0 bugs.
- Every release: tests green, CHANGELOG entry, sample receipt regenerated.
