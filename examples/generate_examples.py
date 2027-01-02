#!/usr/bin/env python3
"""Regenerate every sample in this folder from the synthetic test
fixtures in ../tests/fixtures/.

    python3 examples/generate_examples.py [--out-dir DIR]

All data is synthetic: fake client, fake project paths, a fake API
key and a dev@example.com address that exist only to prove redaction
works. Machine-specific temp paths are normalized back to the
fictional /home/dev/... paths used by the fixtures, and timestamps
are rendered in Asia/Shanghai so the samples are stable wherever
they are regenerated. The only line that changes between runs is
the "Generated:" timestamp.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FIXTURES = ROOT / "tests" / "fixtures"
PROOFTAB = ROOT / "prooftab.py"

BASE = ["--client", "Acme Store", "--issuer", "Dev Example",
        "--reference", "INV-2026-001", "--project", "Shop fixes",
        "--rate", "80"]


def run(args, env_extra=None, cwd=None):
    env = dict(os.environ)
    env["TZ"] = "Asia/Shanghai"
    # Never let a real user config leak into the samples.
    env["PROOFTAB_CONFIG"] = str(HERE / "no-such-config.toml")
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        [sys.executable, str(PROOFTAB)] + args,
        capture_output=True, text=True, env=env, cwd=cwd)
    if proc.returncode != 0:
        raise SystemExit("prooftab %s failed:\n%s"
                         % (" ".join(args), proc.stderr))
    return proc.stdout


def write(out_dir, name, text, replacements=()):
    for old, new in replacements:
        text = text.replace(old, new)
    (out_dir / name).write_text(text, encoding="utf-8")
    print("wrote", name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default=str(HERE))
    out_dir = Path(parser.parse_args().out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    codex = str(FIXTURES / "codex-session.jsonl")
    claude = str(FIXTURES / "claude-session.jsonl")
    gemini = str(FIXTURES / "gemini-session.jsonl")

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)

        # One receipt per supported agent. Aider history files hold
        # one session per run, so its sample covers two runs; the
        # fixture is copied to a temp "project" so the receipt shows
        # a project path, normalized to the fictional one below.
        aider_dir = tmp / "shop-web"
        aider_dir.mkdir()
        aider = aider_dir / ".aider.chat.history.md"
        shutil.copy(FIXTURES / ".aider.chat.history.md", aider)
        norm = [(str(tmp), "/home/dev")]
        for name, path in [("codex-receipt.md", codex),
                           ("claude-code-receipt.md", claude),
                           ("gemini-cli-receipt.md", gemini),
                           ("aider-receipt.md", str(aider))]:
            write(out_dir, name,
                  run(["file", path, "--no-git"] + BASE), norm)

        # Combined receipt, Markdown + printable HTML.
        write(out_dir, "sample-receipt.md",
              run(["file", codex, claude, "--no-git"] + BASE))
        write(out_dir, "sample-receipt.html",
              run(["file", codex, claude, "--no-git",
                   "--format", "html"] + BASE))

        # Redaction pair: same session, client vs internal mode.
        # The fake key is redacted in both; the fake email only in
        # client mode.
        for mode in ("client", "internal"):
            write(out_dir, "redaction-%s.md" % mode,
                  run(["file", codex, "--no-git",
                       "--mode", mode] + BASE))

        # Cost estimate from the placeholder price table next to
        # this script (invented numbers, labeled as such there).
        write(out_dir, "receipt-with-cost-estimate.md",
              run(["file", codex, claude, "--no-git",
                   "--config", str(HERE / "prices.example.toml")]
                  + BASE))

        # Git-aware receipt: a throwaway repo with two commits
        # inside the Codex fixture's session window
        # (2026-12-26 18:00-18:04 Asia/Shanghai).
        repo = tmp / "shop-api"
        (repo / "src").mkdir(parents=True)
        (repo / "tests").mkdir()
        git_env = dict(os.environ)
        git_env.update({
            "GIT_AUTHOR_NAME": "Dev Example",
            "GIT_AUTHOR_EMAIL": "dev@example.com",
            "GIT_COMMITTER_NAME": "Dev Example",
            "GIT_COMMITTER_EMAIL": "dev@example.com",
        })

        def git(*args, when=None):
            env = dict(git_env)
            if when:
                env["GIT_AUTHOR_DATE"] = when
                env["GIT_COMMITTER_DATE"] = when
            subprocess.run(["git", "-C", str(repo)] + list(args),
                           check=True, env=env,
                           capture_output=True, text=True)

        git("init", "-q")
        (repo / "src" / "checkout.py").write_text(
            "def checkout(cart):\n    return cart.total if cart else 0\n",
            encoding="utf-8")
        git("add", ".")
        git("commit", "-q", "-m", "Fix checkout 500 on empty cart",
            when="2026-12-26T10:02:30Z")
        (repo / "tests" / "test_checkout.py").write_text(
            "def test_empty_cart():\n    assert checkout(None) == 0\n",
            encoding="utf-8")
        git("add", ".")
        git("commit", "-q", "-m", "Add empty-cart regression test",
            when="2026-12-26T10:03:30Z")
        session = tmp / "codex-session.jsonl"
        session.write_text(
            (FIXTURES / "codex-session.jsonl").read_text(
                encoding="utf-8").replace("/home/dev/shop-api",
                                          str(repo)),
            encoding="utf-8")
        write(out_dir, "receipt-with-git-commits.md",
              run(["file", str(session)] + BASE), norm)

        # Weekly digest over all four agents: lay the fixtures out
        # the way real discovery expects them, under a temp HOME.
        home = tmp / "home"
        layout = [
            (home / ".codex" / "sessions" / "2026" / "12" / "26"
             / "rollout-codex.jsonl", FIXTURES / "codex-session.jsonl"),
            (home / ".claude" / "projects" / "shop-web"
             / "claude.jsonl", FIXTURES / "claude-session.jsonl"),
            (home / ".gemini" / "tmp" / "shop" / "chats"
             / "session-gemini.jsonl",
             FIXTURES / "gemini-session.jsonl"),
        ]
        for dest, src in layout:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, dest)
        digest_env = {"HOME": str(home),
                      "CODEX_HOME": str(home / ".codex"),
                      "GEMINI_CLI_HOME": str(home)}
        for key in ("CLAUDE_CONFIG_DIR", "AIDER_CHAT_HISTORY_FILE",
                    "APPDATA"):
            digest_env[key] = str(tmp / ("absent-" + key.lower()))
        # Aider is discovered from the current directory.
        write(out_dir, "sample-digest.md",
              run(["digest", "--week", "2026-W52", "--no-git"] + BASE,
                  env_extra=digest_env, cwd=str(aider_dir)), norm)
        write(out_dir, "sample-digest.html",
              run(["digest", "--week", "2026-W52", "--no-git",
                   "--format", "html"] + BASE,
                  env_extra=digest_env, cwd=str(aider_dir)), norm)


if __name__ == "__main__":
    main()
