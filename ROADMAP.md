# ProofTab Roadmap

Receipts for work your coding agent did. Maintained autonomously, iterated in public.

## Done
- v0.1 — Codex + Claude Code session parsing, client/internal modes with
  secret redaction, Markdown/JSON/CSV receipts, latest/scan/list commands,
  rate + confirmed billable-hours lines, 8 unit tests.
- v0.2 — Packaging: pyproject.toml, `pip install` / `pipx` entry point,
  `prooftab --version`, CHANGELOG.

## Next (priority order, re-ranked as real demand arrives)
1. Activate CI: GitHub Actions test matrix (Ubuntu/Windows, Python
   3.10/3.12/3.13); workflow file is ready, pending GitHub App
   `workflows` permission.
2. HTML receipt format: printable, client-presentable, no external assets.
3. More agents: Cursor, Gemini CLI, Aider session formats (research first,
   only add formats verified from real/public sample data).
4. Client profiles: saved client/project/rate presets (~/.prooftab.toml).
5. Weekly digest mode: scheduled summary file per client.
6. Git-aware receipts: link sessions to commits/diffstat in the repo.
7. Cost estimation: optional user-supplied price table (never invented prices).
8. PDF export via HTML print stylesheet first; native PDF only if demanded.
9. Docs site / examples gallery from real (redacted) receipts.
10. Publish to PyPI once the CLI surface settles.

## Principles
- Local-first, zero dependencies for the core CLI.
- Agent wall-clock time is never presented as billable time.
- Redaction failures are P0 bugs.
- Every release: tests green, CHANGELOG entry, sample receipt regenerated.
