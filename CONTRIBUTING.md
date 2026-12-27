# Contributing to ProofTab

ProofTab turns local coding-agent session transcripts (Codex, Claude
Code, Gemini CLI, Aider) into client-ready work receipts. It is a
single-file, standard-library-only Python CLI: no dependencies, no
network, nothing leaves the machine. Contributions should keep it
that way.

## Ground rules

- **Zero dependencies.** The core CLI (`prooftab.py`) uses only the
  Python standard library and must run on Python 3.10+. Watch out for
  3.12-only syntax (e.g. nested same-quote f-strings); CI runs
  3.10 / 3.12 / 3.13 on Ubuntu and Windows.
- **Local-first.** No network calls, no telemetry, no account. Reading
  session files and (optionally, read-only) the local `git` binary is
  all it does.
- **Honesty is a feature.** Agent wall-clock time is never presented
  as billable time; token counts are reported as recorded; prices are
  never bundled or invented (cost estimation only uses a price table
  the user supplies); commits in a session window are not claimed to
  be the agent's work.
- **Redaction failures are P0.** Client mode must never leak secrets
  or email addresses. If you touch `redact()` or a renderer, add
  adversarial cases (quoted/JSON-style assignments, URL-embedded
  passwords, truncated private keys, …) and false-positive cases
  (ordinary words, commit SHAs, file paths must stay readable).
- **Parsers are defensive.** Session formats are internal to each
  agent and change between versions. Malformed input — truncated
  lines, wrong-typed fields, NaN/Infinity counts, mixed naive/aware
  timestamps — must be skipped or saned, never a traceback.

## Adding support for another agent

New format support needs **verifiable evidence of the format**, not a
guess: a link to the vendor's open-source recorder/writer, official
format documentation, or a real (redacted) sample transcript, plus a
synthetic fixture under `tests/fixtures/` built from that evidence.
Formats that live in undocumented, version-churning stores are
deferred until a stable, sample-verifiable layout exists (see the
Cursor note in [ROADMAP.md](ROADMAP.md)).

Never paste a real transcript into an issue, PR, or fixture — they
routinely contain secrets. Reduce it to a minimal synthetic sample
with fake keys (which also proves redaction works).

## Developing

```sh
python3 -m unittest discover -s tests   # full suite, must be green
python3 prooftab.py --help
python3 prooftab.py latest --format html --out /tmp/receipt.html
```

- New behavior needs tests, including malformed-input and redaction
  cases where relevant.
- Regenerate the examples gallery after changing renderers or
  fixtures, and commit the result:

  ```sh
  python3 examples/generate_examples.py
  ```

  The gallery is generated from synthetic fixtures only; sample
  prices in it are placeholders and labeled as such.
- Update `CHANGELOG.md` (Keep a Changelog format) and `ROADMAP.md`
  with every release; bump `VERSION` in `prooftab.py` (the single
  source — `pyproject.toml` reads it dynamically).
- Exit-code contract: 0 on success (including "nothing found"), 2 on
  bad arguments/config/file errors, no tracebacks for user errors.

## Reporting bugs

Use the bug-report template. Include your ProofTab version
(`prooftab --version`), Python version, OS, which agent's sessions
are involved, the exact command, and what happened vs. what you
expected. A minimal synthetic transcript snippet that reproduces the
problem is gold — **redact it first**.
