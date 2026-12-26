# Changelog

All notable changes to ProofTab are recorded here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versions follow [Semantic Versioning](https://semver.org/).

## [0.2.0] - 2026-12-26

### Added
- Packaging: `pyproject.toml` with `prooftab` console entry point, so the
  tool installs with `pip install` / `pipx install` (from GitHub for now;
  not yet on PyPI). Zero runtime dependencies, Python >= 3.10.
- `prooftab --version` now prints `prooftab 0.2.0`; the version string has
  a single source of truth (`VERSION` in `prooftab.py`, read dynamically
  by the package metadata).
- CI workflow prepared (`.github/workflows/test.yml`: Ubuntu + Windows,
  Python 3.10/3.12/3.13, unit tests on push/PR). Activation is pending a
  GitHub App `workflows` permission grant, so it is not live yet.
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
