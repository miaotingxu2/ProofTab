import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import prooftab as receipt  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


class CodexParsing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = receipt.load_session(FIXTURES / "codex-session.jsonl")

    def test_source_and_meta(self):
        self.assertEqual(self.s.source, "codex")
        self.assertEqual(self.s.session_id, "codex-test-1")
        self.assertEqual(self.s.cwd, "/home/dev/shop-api")
        self.assertIn("gpt-6.3-astra", self.s.models)

    def test_prompt_files_commands(self):
        self.assertEqual(len(self.s.prompts), 1)
        self.assertIn("src/checkout.py", self.s.files_changed)
        self.assertIn("tests/test_checkout.py", self.s.files_changed)
        self.assertEqual(len(self.s.tests_run), 1)
        self.assertEqual(self.s.tests_run[0].exit_code, 0)

    def test_usage_cumulative(self):
        self.assertEqual(self.s.usage["input_tokens"], 12000)
        self.assertEqual(self.s.usage["output_tokens"], 3000)

    def test_client_mode_redacts(self):
        md = receipt.render_markdown([self.s], mode="client")
        self.assertNotIn("EXAMPLEKEY1234567890", md)
        self.assertNotIn("dev@example.com", md)
        self.assertIn("[REDACTED]", md)


class ClaudeParsing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = receipt.load_session(FIXTURES / "claude-session.jsonl")

    def test_source_and_prompt(self):
        self.assertEqual(self.s.source, "claude")
        self.assertEqual(len(self.s.prompts), 1)  # tool result is not a prompt

    def test_usage_deduped_by_message_id(self):
        # msg_1 appears on two lines with identical usage; count once
        self.assertEqual(self.s.usage["input_tokens"], 5000 + 6000 + 1000)
        self.assertEqual(self.s.usage["output_tokens"], 1200 + 800 + 300)

    def test_files_and_commands(self):
        self.assertIn("src/Home.tsx", self.s.files_changed)
        self.assertEqual(len(self.s.tests_run), 1)



class GeminiParsing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = receipt.load_session(FIXTURES / "gemini-session.jsonl")

    def test_source_and_meta(self):
        self.assertEqual(self.s.source, "gemini")
        self.assertEqual(self.s.session_id, "gemini-test-1")
        self.assertIn("gemini-2.5-pro", self.s.models)

    def test_prompt_excludes_tool_result(self):
        self.assertEqual(len(self.s.prompts), 1)
        self.assertIn("cart total", self.s.prompts[0])

    def test_reappended_message_counted_once(self):
        # g1 appears twice (update re-append); tokens counted once
        self.assertEqual(self.s.usage["input"], 2000)
        self.assertEqual(self.s.usage["total"], 2400)
        self.assertIn("tests pass", self.s.assistant_messages[-1])

    def test_tool_calls(self):
        self.assertIn("src/cart.py", self.s.files_changed)
        self.assertIn("src/pricing.py", self.s.files_read)
        self.assertEqual(len(self.s.tests_run), 1)
        self.assertEqual(self.s.tests_run[0].exit_code, 0)

    def test_client_mode_redacts(self):
        md = receipt.render_markdown([self.s], mode="client")
        self.assertNotIn("EXAMPLEKEY1234567890", md)
        self.assertNotIn("dev@example.com", md)
        self.assertIn("Gemini CLI", md)

    def test_legacy_single_json(self):
        s = receipt.load_session(FIXTURES / "gemini-legacy.json")
        self.assertEqual(s.source, "gemini")
        self.assertEqual(s.session_id, "gemini-legacy-1")
        self.assertIn("app.py", s.files_changed)
        self.assertEqual(s.usage["input"], 1000)


class AiderParsing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sessions = receipt.load_sessions(
            FIXTURES / ".aider.chat.history.md")

    def test_splits_runs(self):
        self.assertEqual(len(self.sessions), 2)
        self.assertTrue(all(s.source == "aider" for s in self.sessions))

    def test_first_run(self):
        s = self.sessions[0]
        self.assertIn("openrouter/anthropic/claude-sonnet-4", s.models)
        self.assertIn("auth.py", s.files_changed)
        self.assertEqual(s.usage["input_tokens"], 2400 + 1000)
        self.assertEqual(s.usage["output_tokens"], 312 + 100)
        self.assertEqual(len(s.tests_run), 1)  # from #### /run ...
        self.assertEqual(s.tools["git commit"], 1)

    def test_second_run_and_redaction(self):
        s = self.sessions[1]
        self.assertIn("gpt-5", s.models)
        self.assertIn("README.md", s.files_changed)
        md = receipt.render_markdown(self.sessions, mode="client")
        self.assertNotIn("EXAMPLEKEY1234567890", md)
        self.assertIn("Aider", md)


class Rendering(unittest.TestCase):
    def test_aggregate_and_csv(self):
        sessions = [receipt.load_session(FIXTURES / "codex-session.jsonl"),
                    receipt.load_session(FIXTURES / "claude-session.jsonl")]
        md = receipt.render_markdown(sessions, client_name="Acme",
                                     rate=80, billable_hours=2)
        self.assertIn("Prepared for: **Acme**", md)
        self.assertIn("160.00 USD", md)
        csv_text = receipt.render_csv(sessions)
        self.assertEqual(len(csv_text.strip().splitlines()), 3)


class HtmlRendering(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sessions = [receipt.load_session(FIXTURES / "codex-session.jsonl"),
                        receipt.load_session(FIXTURES / "claude-session.jsonl")]

    def test_structure_and_summary(self):
        page = receipt.render_html(self.sessions, client_name="Acme Store",
                                   project_name="Shop fixes \u2014 work receipt",
                                   rate=80)
        self.assertTrue(page.startswith("<!doctype html>"))
        for needle in ("Proof<span>Tab</span>", "Shop fixes", "Acme Store",
                       'class="hero"', 'class="grid"', 'class="session"',
                       'class="chip"', "Files changed", "Test runs",
                       "$9.33", "Indicative value at 80 USD/h",
                       "Agent wall-clock time is not billable time",
                       "src/checkout.py", "src/Home.tsx", "\u2713 passed"):
            self.assertIn(needle, page)
        # self-contained: no external assets
        self.assertNotIn("http://", page)
        self.assertNotIn("https://", page)
        self.assertNotIn("<script", page)
        self.assertNotIn("<link", page)

    def test_redacts_like_markdown(self):
        page = receipt.render_html(self.sessions, mode="client")
        self.assertNotIn("EXAMPLEKEY1234567890", page)
        self.assertNotIn("dev@example.com", page)
        self.assertIn("[REDACTED]", page)

    def test_escapes_user_text(self):
        evil = receipt.Session(source="codex", path="x")
        evil.prompts = ['<script>alert("x")</script> & <b>bold</b>']
        evil.files_changed['a"><img src=x onerror=alert(1)>.py'] += 1
        evil.assistant_messages = ["done <iframe src=evil></iframe>"]
        page = receipt.render_html([evil], client_name='<img onerror="x">',
                                   project_name="T <b>&</b>")
        self.assertNotIn("<script>alert", page)
        self.assertNotIn("<img", page)
        self.assertNotIn("<iframe", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn("&lt;img", page)

    def test_print_stylesheet_for_pdf(self):
        page = receipt.render_html(self.sessions, mode="client")
        for needle in ("@page{size:auto", "margin:14mm 12mm 16mm",
                       "@bottom-center", "counter(page)", "counter(pages)",
                       "@media print{", "print-color-adjust:exact",
                       ".session{break-inside:avoid}",
                       ".stat{box-shadow:none;break-inside:avoid}",
                       "h2{break-after:avoid}",
                       "thead{display:table-header-group}",
                       "tfoot{display:table-footer-group}",
                       "tr{break-inside:avoid}",
                       'a[href^="http"]:after'):
            self.assertIn(needle, page)
        # print rules must not weaken redaction
        self.assertNotIn("EXAMPLEKEY1234567890", page)
        self.assertNotIn("dev@example.com", page)

    def test_screen_layout_unchanged_by_print_rules(self):
        page = receipt.render_html(self.sessions)
        for needle in ("linear-gradient(135deg,#101828",
                       ".grid{display:grid;grid-template-columns:"
                       "repeat(4,1fr);gap:14px;margin:-58px 0 8px",
                       ".stat.accent b{color:#e85d1f}",
                       "@media(max-width:640px)"):
            self.assertIn(needle, page)

    def test_digest_shares_print_stylesheet(self):
        from datetime import date
        digest = receipt.build_digest(self.sessions, date(2026, 12, 21),
                                      date(2026, 12, 27), "2026-W52")
        page = receipt.render_digest_html(digest)
        self.assertIn("@page{size:auto", page)
        self.assertIn("print-color-adjust:exact", page)
        self.assertIn(".session{break-inside:avoid}", page)

    def test_billable_and_no_rate_fallback(self):
        page = receipt.render_html(self.sessions, rate=80, billable_hours=2)
        self.assertIn("$160.00", page)
        self.assertIn("Billable 2 h", page)
        page = receipt.render_html(self.sessions)
        self.assertIn("Model usage (tokens, as recorded)", page)


CONFIG_TEXT = """
# saved presets
[defaults]
currency = "eur"
format = "html"

[profiles.acme]
client = "Acme Store"
project = "Shop fixes"
rate = 80

[profiles.beta]
client = 'Beta LLC'
rate = 95.5
currency = "GBP"
mode = "internal"
"""


class ClientProfiles(unittest.TestCase):
    def _config_file(self, text=CONFIG_TEXT):
        fh = tempfile.NamedTemporaryFile(
            "w", suffix=".toml", delete=False, encoding="utf-8")
        fh.write(text)
        fh.close()
        self.addCleanup(Path(fh.name).unlink, missing_ok=True)
        return Path(fh.name)

    def test_fallback_parser_matches(self):
        # The Python 3.10 mini-parser must read the documented subset.
        parsed = receipt._parse_toml_fallback(CONFIG_TEXT)
        self.assertEqual(parsed["defaults"]["currency"], "eur")
        self.assertEqual(parsed["profiles"]["acme"]["rate"], 80)
        self.assertEqual(parsed["profiles"]["beta"]["rate"], 95.5)
        self.assertEqual(parsed["profiles"]["beta"]["client"], "Beta LLC")

    def test_resolve_merges_defaults_under_profile(self):
        config = receipt.load_config(self._config_file())
        settings = receipt.resolve_settings(config, "acme")
        self.assertEqual(settings["client"], "Acme Store")
        self.assertEqual(settings["rate"], 80.0)
        self.assertEqual(settings["currency"], "EUR")  # from defaults
        self.assertEqual(settings["format"], "html")   # from defaults
        settings = receipt.resolve_settings(config, "beta")
        self.assertEqual(settings["currency"], "GBP")  # profile wins
        self.assertEqual(settings["mode"], "internal")

    def test_unknown_profile_and_bad_settings(self):
        config = receipt.load_config(self._config_file())
        with self.assertRaises(receipt.ConfigError):
            receipt.resolve_settings(config, "nope")
        for bad in ('[profiles.x]\nrate = -5\n',
                    '[profiles.x]\nmode = "public"\n',
                    '[profiles.x]\nunknown_key = 1\n',
                    '[profiles.x]\nbillable_hours = 2\n',
                    '[profiles.x]\nclient = 42\n'):
            cfg = receipt.load_config(self._config_file(bad))
            with self.assertRaises(receipt.ConfigError, msg=bad):
                receipt.resolve_settings(cfg, "x")

    def test_missing_explicit_config_is_error(self):
        with self.assertRaises(receipt.ConfigError):
            receipt.load_config(Path("/nonexistent/prooftab.toml"))

    def test_cli_profile_and_flag_override(self):
        cfg = self._config_file()
        fixture = str(FIXTURES / "codex-session.jsonl")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = receipt.main(["file", fixture, "--config", str(cfg),
                                 "--profile", "acme", "--format", "md",
                                 "--rate", "100", "--billable-hours", "1"])
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("Prepared for: **Acme Store**", text)
        self.assertIn("# Shop fixes", text)
        # explicit --rate 100 beats profile rate 80; currency from defaults
        self.assertIn("1 h × 100 EUR = 100.00 EUR", text)

    def test_cli_unknown_profile_exit_2(self):
        cfg = self._config_file()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = receipt.main(["file", str(FIXTURES / "codex-session.jsonl"),
                                 "--config", str(cfg), "--profile", "nope"])
        self.assertEqual(code, 2)
        self.assertIn("unknown profile", err.getvalue())
        self.assertIn("acme", err.getvalue())

    def test_profiles_command(self):
        cfg = self._config_file()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = receipt.main(["profiles", "--config", str(cfg)])
        self.assertEqual(code, 0)
        self.assertIn("acme:", out.getvalue())
        self.assertIn("beta:", out.getvalue())


class WeeklyDigest(unittest.TestCase):
    def _session(self, source, started, minutes=30, prompt="Fix it",
                 files=("a.py",), tests=((0,),), usage=None):
        from datetime import datetime, timedelta, timezone
        s = receipt.Session(source=source, path="x", cwd="/home/dev/shop")
        # naive datetimes in tests mean local wall time, any CI timezone
        s.started = started if started.tzinfo else started.astimezone()
        s.ended = s.started + timedelta(minutes=minutes)
        s.prompts = [prompt]
        s.assistant_messages = ["Done."]
        for f in files:
            s.files_changed[f] += 1
        for (code,) in tests:
            s.commands.append(receipt.Command("python -m pytest -q", code))
        s.usage.update(usage or {"input_tokens": 1000,
                                 "output_tokens": 200})
        return s

    def _sessions(self):
        from datetime import datetime
        return [
            self._session("codex", datetime(2026, 12, 21, 10, 0,
                                            ),
                          prompt="Fix checkout, api_key=sk-EXAMPLEKEY1234567890"
                                 " mail dev@example.com"),
            self._session("claude", datetime(2026, 12, 21, 15, 0,
                                             ),
                          files=("a.py", "b.py"), tests=((0,), (1,))),
            self._session("gemini", datetime(2026, 12, 24, 9, 0,
                                             ),
                          minutes=60),
            # outside the window: must be excluded
            self._session("aider", datetime(2026, 12, 28, 9, 0,
                                            )),
        ]

    def _digest(self, **kw):
        from datetime import date
        start, end, label = receipt.digest_window(week="2026-W52")
        return receipt.build_digest(self._sessions(), start, end,
                                    label=label, **kw)

    def test_window_days_and_week(self):
        from datetime import date
        start, end, label = receipt.digest_window(
            days=7, today=date(2026, 12, 27))
        self.assertEqual((start, end), (date(2026, 12, 21),
                                        date(2026, 12, 28)))
        start, end, label = receipt.digest_window(week="2026-W52")
        self.assertEqual((start, end), (date(2026, 12, 21),
                                        date(2026, 12, 28)))
        self.assertIn("2026-W52", label)
        for bad in ({"week": "2026-52"}, {"week": "2026-W99"},
                    {"days": 0}):
            with self.assertRaises(ValueError, msg=str(bad)):
                receipt.digest_window(**bad)

    def test_grouping_and_cross_agent_totals(self):
        d = self._digest(client_name="Acme", rate=80)
        self.assertEqual(len(d["days"]), 7)
        self.assertEqual(d["days"][0]["session_count"], 2)   # Mon: 2 agents
        self.assertEqual(d["days"][3]["session_count"], 1)   # Thu: gemini
        t = d["totals"]
        self.assertEqual(t["sessions"], 3)                   # aider excluded
        self.assertEqual(t["agents"], {"claude": 1, "codex": 1,
                                       "gemini": 1})
        self.assertEqual(t["agent_seconds"], 30 * 60 + 30 * 60 + 60 * 60)
        self.assertEqual(t["files_changed"], 2)              # a.py deduped
        self.assertEqual((t["tests_run"], t["tests_passed"],
                          t["tests_failed"]), (4, 3, 1))
        self.assertEqual(t["usage"]["input_tokens"], 3000)
        # indicative: 2h wall clock x 80, labelled estimate, not billable
        self.assertEqual(d["value"]["kind"], "indicative")
        self.assertEqual(d["value"]["amount"], 160.0)
        self.assertIn("not billable", d["footnote"])

    def test_empty_week_renders(self):
        from datetime import date
        start, end, label = receipt.digest_window(week="2026-W01")
        d = receipt.build_digest([], start, end, label=label)
        self.assertEqual(d["totals"]["sessions"], 0)
        self.assertIn("No sessions recorded in this period.",
                      receipt.render_digest_markdown(d))
        self.assertIn("No sessions recorded in this period.",
                      receipt.render_digest_html(d))
        self.assertEqual(json.loads(json.dumps(d))["totals"]["sessions"], 0)

    def test_redaction_all_formats(self):
        d = self._digest(client_name="Acme", rate=80)
        for text in (receipt.render_digest_markdown(d),
                     receipt.render_digest_html(d),
                     json.dumps(d)):
            self.assertNotIn("EXAMPLEKEY1234567890", text)
            self.assertNotIn("dev@example.com", text)
            self.assertIn("[REDACTED]", text)
        md = receipt.render_digest_markdown(d)
        self.assertIn("2026-W52", md)
        self.assertIn("| 2026-12-21 Mon | 2 |", md)
        self.assertIn("Indicative value", md)

    def test_html_escapes_and_billable_confirmed(self):
        from datetime import datetime
        evil = self._session(
            "codex", datetime(2026, 12, 22, 10, 0, ),
            prompt='<script>alert("x")</script>')
        start, end, label = receipt.digest_window(week="2026-W52")
        d = receipt.build_digest([evil], start, end, label=label,
                                 rate=80, billable_hours=3)
        page = receipt.render_digest_html(d)
        self.assertNotIn("<script>alert", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("https://", page)
        self.assertEqual(d["value"]["kind"], "billable")
        self.assertIn("$240.00", page)
        self.assertIn("confirmed", page)
        self.assertIn("Billable (confirmed): 3 h",
                      receipt.render_digest_markdown(d))

    def test_cli_digest_with_fixture_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            sessions_dir = Path(tmp) / "sessions"
            sessions_dir.mkdir()
            shutil.copy(FIXTURES / "codex-session.jsonl", sessions_dir)
            env = {"CODEX_HOME": tmp, "CLAUDE_CONFIG_DIR": tmp,
                   "GEMINI_CLI_HOME": tmp}
            out = io.StringIO()
            with unittest.mock.patch.dict(os.environ, env):
                with contextlib.redirect_stdout(out):
                    code = receipt.main(
                        ["digest", "--source", "codex",
                         "--week", "2026-W52", "--client", "Acme",
                         "--rate", "80", "--format", "json"])
            self.assertEqual(code, 0)
            d = json.loads(out.getvalue())
            self.assertEqual(d["totals"]["sessions"], 1)
            self.assertEqual(d["client"], "Acme")
            self.assertNotIn("EXAMPLEKEY1234567890", out.getvalue())

    def test_cli_digest_rejects_csv_and_conflicts(self):
        for argv in (["digest", "--format", "csv"],
                     ["digest", "--days", "7", "--week", "2026-W52"],
                     ["digest", "--week", "nope"]):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = receipt.main(argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("prooftab:", err.getvalue())


@unittest.skipUnless(shutil.which("git"), "git binary required")
class GitAware(unittest.TestCase):
    """Real temp repo: commits before/inside/after the session window."""

    def _git(self, repo, *args, when=None):
        import subprocess
        env = dict(os.environ)
        if when is not None:
            stamp = when.astimezone().isoformat()
            env["GIT_AUTHOR_DATE"] = stamp
            env["GIT_COMMITTER_DATE"] = stamp
        subprocess.run(
            ["git", "-C", str(repo), "-c", "user.name=Dev Example",
             "-c", "user.email=dev@example.com",
             "-c", "commit.gpgsign=false"] + list(args),
            check=True, capture_output=True, text=True, env=env)

    def _commit(self, repo, when, subject, files):
        for name, content in files.items():
            (repo / name).write_text(content, encoding="utf-8")
        self._git(repo, "add", "-A")
        self._git(repo, "commit", "-q", "-m", subject, when=when)

    def setUp(self):
        from datetime import datetime
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        self._git(self.repo, "init", "-q", "-b", "main")
        self._commit(self.repo, datetime(2026, 12, 21, 9, 0),
                     "before window", {"a.py": "x = 1\n"})
        self._commit(
            self.repo, datetime(2026, 12, 21, 10, 15),
            "fix checkout api_key=sk-EXAMPLEKEY1234567890 "
            "ping dev@example.com",
            {"a.py": "x = 1\ny = 2\nz = 3\n", "b.py": "w = 4\n"})
        self._commit(self.repo, datetime(2026, 12, 21, 12, 0),
                     "after window", {"b.py": "w = 5\n"})

    def _session(self):
        from datetime import datetime, timedelta
        s = receipt.Session(source="codex", path="x",
                            cwd=str(self.repo))
        s.started = datetime(2026, 12, 21, 10, 0).astimezone()
        s.ended = s.started + timedelta(hours=1)
        s.prompts = ["Fix checkout"]
        s.assistant_messages = ["Done."]
        return s

    def test_window_filter_and_diffstat(self):
        s = self._session()
        receipt.attach_git_commits([s])
        self.assertEqual(len(s.git_commits), 1)
        c = s.git_commits[0]
        self.assertIn("fix checkout", c["subject"])
        self.assertEqual(c["files_changed"], 2)
        self.assertEqual(c["insertions"], 3)
        self.assertEqual(c["deletions"], 0)
        self.assertEqual(len(c["short_sha"]), 7)

    def test_rendering_and_redaction_all_formats(self):
        s = self._session()
        receipt.attach_git_commits([s])
        md = receipt.render_markdown([s], mode="client")
        self.assertIn("### Commits in this window", md)
        self.assertIn("Commits in session windows: **1**", md)
        self.assertIn("not claimed to be made by the agent", md)
        self.assertNotIn("EXAMPLEKEY1234567890", md)
        self.assertNotIn("dev@example.com", md)
        html_out = receipt.render_html([s], mode="client")
        self.assertIn("Commits", html_out)
        self.assertNotIn("EXAMPLEKEY1234567890", html_out)
        self.assertNotIn("dev@example.com", html_out)
        data = receipt.session_to_dict(s, mode="client")
        self.assertEqual(data["git_commits"][0]["author_email"],
                         "[REDACTED_EMAIL]")
        self.assertNotIn("EXAMPLEKEY1234567890",
                         data["git_commits"][0]["subject"])
        internal = receipt.session_to_dict(s, mode="internal")
        self.assertEqual(internal["git_commits"][0]["author_email"],
                         "dev@example.com")
        self.assertNotIn("EXAMPLEKEY1234567890",
                         internal["git_commits"][0]["subject"])
        csv_out = receipt.render_csv([s])
        self.assertIn("git_commits,git_insertions,git_deletions", csv_out)
        self.assertIn(",1,3,0,", csv_out)  # cost columns follow (v0.8)

    def test_degrades_silently(self):
        from datetime import datetime
        start = datetime(2026, 12, 21, 10, 0).astimezone()
        plain = Path(self.tmp.name) / "plain"
        plain.mkdir()
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        self._git(empty, "init", "-q", "-b", "main")
        for cwd in ("", str(plain), str(empty),
                    str(Path(self.tmp.name) / "missing")):
            self.assertEqual(
                receipt.git_commits_in_window(cwd, start, start), [],
                cwd)
        s = self._session()
        s.cwd = str(plain)
        receipt.attach_git_commits([s])
        self.assertEqual(s.git_commits, [])
        self.assertNotIn("Commits in this window",
                         receipt.render_markdown([s]))
        import subprocess
        with unittest.mock.patch.object(
                receipt.subprocess, "run",
                side_effect=subprocess.TimeoutExpired("git", 5)):
            self.assertEqual(receipt.git_commits_in_window(
                str(self.repo), start, start), [])

    def test_digest_period_commits_and_opt_out(self):
        from datetime import date
        start, end, label = receipt.digest_window(week="2026-W52")
        d = receipt.build_digest([self._session()], start, end,
                                 label=label)
        # whole period: all three commits that day, deduped by sha
        self.assertEqual(d["totals"]["commits"], 3)
        self.assertEqual(len(d["git_commits"]), 3)
        md = receipt.render_digest_markdown(d)
        self.assertIn("## Commits in this period", md)
        self.assertNotIn("dev@example.com", md)
        self.assertNotIn("EXAMPLEKEY1234567890", md)
        html_out = receipt.render_digest_html(d)
        self.assertIn("Commits in this period", html_out)
        self.assertNotIn("dev@example.com", html_out)
        off = receipt.build_digest([self._session()], start, end,
                                   label=label, git=False)
        self.assertEqual(off["git_commits"], [])
        self.assertEqual(off["totals"]["commits"], 0)
        self.assertNotIn("Commits in this period",
                         receipt.render_digest_markdown(off))
        self.assertEqual(date(2026, 12, 21), start)

    def test_cli_no_git_and_profile_opt_out(self):
        s = self._session()
        lines = [
            {"timestamp": s.started.isoformat(), "type": "session_meta",
             "payload": {"id": "git-test", "cwd": str(self.repo)}},
            {"timestamp": s.ended.isoformat(), "type": "event_msg",
             "payload": {"type": "agent_message", "message": "Done."}},
        ]
        session_file = Path(self.tmp.name) / "session.jsonl"
        session_file.write_text(
            "\n".join(json.dumps(x) for x in lines), encoding="utf-8")
        cfg = Path(self.tmp.name) / "prooftab.toml"
        cfg.write_text("[profiles.nogit]\ngit = false\n",
                       encoding="utf-8")

        def run(*extra):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = receipt.main(
                    ["file", str(session_file), "--config", str(cfg)]
                    + list(extra))
            self.assertEqual(code, 0)
            return out.getvalue()

        self.assertIn("Commits in this window", run())
        self.assertNotIn("Commits in this window", run("--no-git"))
        self.assertNotIn("Commits in this window",
                         run("--profile", "nogit"))
        # explicit --git overrides the profile opt-out
        self.assertIn("Commits in this window",
                      run("--profile", "nogit", "--git"))


PRICES_TEXT = """
[prices]
currency = "USD"

[prices.models."claude-*"]
input = 1
output = 2
cache_read = 0.1

[prices.models."claude-sonnet-5"]
input = 10
output = 20
cache_read = 1

[prices.models."gpt-6.3-*"]
input = 5
output = 15
cache_read = 0.5
"""


class CostEstimation(unittest.TestCase):
    def _prices(self, text=PRICES_TEXT):
        return receipt.validate_prices(
            receipt._parse_toml_fallback(text))

    def _sessions(self):
        return [receipt.load_session(FIXTURES / "codex-session.jsonl"),
                receipt.load_session(FIXTURES / "claude-session.jsonl")]

    def test_usage_by_model_buckets(self):
        codex, claude = self._sessions()
        # Codex cached tokens are a subset of input: 12000-8000 billable
        self.assertEqual(dict(codex.usage_by_model["gpt-6.3-astra"]),
                         {"input": 4000, "cache_read": 8000,
                          "output": 3000})
        # Claude counters are additive, deduped by message id
        self.assertEqual(dict(claude.usage_by_model["claude-sonnet-5"]),
                         {"input": 12000, "output": 2300,
                          "cache_read": 9000})
        gemini = receipt.load_session(FIXTURES / "gemini-session.jsonl")
        self.assertEqual(dict(gemini.usage_by_model["gemini-2.5-pro"]),
                         {"input": 1500, "cache_read": 500,
                          "output": 300, "other": 100})
        aider = receipt.load_sessions(
            FIXTURES / ".aider.chat.history.md")[0]
        self.assertEqual(
            dict(aider.usage_by_model[
                "openrouter/anthropic/claude-sonnet-4"]),
            {"input": 3400, "output": 412})

    def test_exact_beats_longest_prefix(self):
        prices = self._prices(PRICES_TEXT + """
[prices.models."claude-sonnet-*"]
input = 3
output = 4
cache_read = 0.3
""")
        cost = receipt.estimate_cost(
            {"claude-sonnet-5": {"input": 1000000},
             "claude-sonnet-9": {"input": 1000000},
             "claude-haiku-9": {"input": 1000000}}, prices)
        by_model = {e["model"]: e for e in cost["models"]}
        self.assertEqual(by_model["claude-sonnet-5"]["matched_pattern"],
                         "claude-sonnet-5")  # exact wins
        self.assertEqual(by_model["claude-sonnet-5"]["cost"], 10.0)
        self.assertEqual(by_model["claude-sonnet-9"]["matched_pattern"],
                         "claude-sonnet-*")  # longest prefix wins
        self.assertEqual(by_model["claude-sonnet-9"]["cost"], 3.0)
        self.assertEqual(by_model["claude-haiku-9"]["matched_pattern"],
                         "claude-*")
        self.assertTrue(cost["complete"])
        self.assertEqual(cost["total"], 14.0)

    def test_no_price_table_degrades_honestly(self):
        sessions = self._sessions()
        md = receipt.render_markdown(sessions)
        self.assertIn("Model cost: **not estimated**", md)
        self.assertNotIn("Estimated model cost", md)
        html_out = receipt.render_html(sessions)
        self.assertIn("Not estimated", html_out)
        data = receipt.session_to_dict(sessions[0])
        self.assertFalse(data["cost"]["configured"])
        self.assertIsNone(data["cost"]["total"])
        csv_out = receipt.render_csv(sessions)
        self.assertIn("estimated_cost", csv_out)
        self.assertIn("gpt-6.3-astra", csv_out.splitlines()[1])

    def test_unpriced_model_and_bucket_partial(self):
        prices = self._prices("""
[prices.models."claude-*"]
input = 1
output = 2
""")  # cache_read deliberately unpriced
        sessions = self._sessions()
        cost = receipt.estimate_cost(
            receipt._merge_usage_by_model(sessions), prices)
        self.assertFalse(cost["complete"])
        self.assertEqual(cost["unpriced_models"], ["gpt-6.3-astra"])
        claude = [e for e in cost["models"]
                  if e["model"] == "claude-sonnet-5"][0]
        self.assertEqual(claude["unpriced_tokens"], {"cache_read": 9000})
        md = receipt.render_markdown(sessions, prices=prices)
        self.assertIn("partial", md)
        self.assertIn("not priced (no matching [prices] entry)", md)
        self.assertIn("unpriced: cache_read 9,000", md)
        self.assertIn("user-supplied price table", md)

    def test_invalid_price_config(self):
        for bad in ('[prices.models."m"]\ninput = -1\noutput = 2\n',
                    '[prices.models."m"]\ninput = 1\n',  # output missing
                    '[prices.models."m"]\ninput = 1\noutput = 2\n'
                    'bogus = 3\n',
                    '[prices.models."m"]\ninput = "x"\noutput = 2\n',
                    '[prices]\ncurrency = 5\n'
                    '[prices.models."m"]\ninput = 1\noutput = 2\n',
                    '[prices]\nfoo = 1\n'
                    '[prices.models."m"]\ninput = 1\noutput = 2\n',
                    '[prices.models."a*b*"]\ninput = 1\noutput = 2\n',
                    '[prices]\ncurrency = "USD"\n'):  # no models
            cfg = receipt._parse_toml_fallback(bad)
            with self.assertRaises(receipt.ConfigError, msg=bad):
                receipt.validate_prices(cfg)
        with self.assertRaises(receipt.ConfigError):
            receipt.resolve_settings({"price": {}}, None)

    def test_fallback_parser_prices(self):
        # 3.10 mini-parser: quoted dotted/star patterns stay whole
        parsed = receipt._parse_toml_fallback(PRICES_TEXT)
        self.assertIn("claude-*", parsed["prices"]["models"])
        self.assertIn("gpt-6.3-*", parsed["prices"]["models"])
        prices = receipt.validate_prices(parsed)
        self.assertEqual(prices["currency"], "USD")
        self.assertEqual(
            prices["models"]["claude-sonnet-5"]["cache_read"], 1.0)

    def test_formats_and_digest_aggregate(self):
        prices = self._prices()
        sessions = self._sessions()
        # claude exact: .12+.046+.009=.175; codex prefix:
        # .02+.045+.004=.069; total .244
        md = receipt.render_markdown(sessions, prices=prices)
        self.assertIn("Estimated model cost: **$0.244**", md)
        self.assertIn("matched `gpt-6.3-*`", md)
        html_out = receipt.render_html(sessions, prices=prices)
        self.assertIn("Model cost (estimate)", html_out)
        self.assertIn("$0.244", html_out)
        self.assertIn("user-supplied price table", html_out)
        csv_out = receipt.render_csv(sessions, prices)
        self.assertIn("0.069,USD,true,", csv_out)
        self.assertIn("0.175,USD,true,", csv_out)
        from datetime import date
        digest = receipt.build_digest(
            sessions, date(2026, 12, 21), date(2026, 12, 28),
            label="test", git=False, prices=prices)
        self.assertEqual(digest["totals"]["cost"]["total"], 0.244)
        self.assertTrue(digest["totals"]["cost"]["complete"])
        dmd = receipt.render_digest_markdown(digest)
        self.assertIn("Estimated model cost: **$0.244**", dmd)
        dhtml = receipt.render_digest_html(digest)
        self.assertIn("$0.244", dhtml)

    def test_cli_prices_and_bad_config_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cfg.toml"
            cfg.write_text(PRICES_TEXT, encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = receipt.main(
                    ["file", str(FIXTURES / "claude-session.jsonl"),
                     "--config", str(cfg), "--format", "json"])
            self.assertEqual(code, 0)
            data = json.loads(out.getvalue())
            self.assertEqual(data["sessions"][0]["cost"]["total"], 0.175)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = receipt.main(["profiles", "--config", str(cfg)])
            self.assertEqual(code, 0)
            self.assertIn("prices: 3 model pattern(s)", out.getvalue())
            cfg.write_text('[prices.models."m"]\ninput = -1\n'
                           "output = 2\n", encoding="utf-8")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = receipt.main(
                    ["file", str(FIXTURES / "claude-session.jsonl"),
                     "--config", str(cfg)])
            self.assertEqual(code, 2)
            self.assertIn("non-negative", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())


class ExamplesGallery(unittest.TestCase):
    GENERATED = [
        "codex-receipt.md", "claude-code-receipt.md",
        "gemini-cli-receipt.md", "aider-receipt.md",
        "sample-receipt.md", "sample-receipt.html",
        "redaction-client.md", "redaction-internal.md",
        "receipt-with-cost-estimate.md",
        "receipt-with-git-commits.md",
        "sample-digest.md", "sample-digest.html",
    ]

    @staticmethod
    def _normalize(text):
        # Run-dependent content: the Generated timestamp, and the
        # fingerprint (which hashes that timestamp).
        text = re.sub(r"Generated:?[ ]\d{4}-\d{2}-\d{2} \d{2}:\d{2}",
                      "Generated <time>", text)
        return re.sub(r"sha256:[0-9a-f]{64}", "sha256:<fp>", text)

    def test_gallery_regenerates_from_fixtures(self):
        if not shutil.which("git"):
            self.skipTest("git needed for the git-commits sample")
        root = Path(__file__).resolve().parent.parent
        examples = root / "examples"
        with tempfile.TemporaryDirectory() as tmp:
            import subprocess
            proc = subprocess.run(
                [sys.executable,
                 str(examples / "generate_examples.py"),
                 "--out-dir", tmp],
                capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            for name in self.GENERATED:
                with self.subTest(sample=name):
                    self.assertEqual(
                        self._normalize(
                            (examples / name).read_text(
                                encoding="utf-8")),
                        self._normalize(
                            (Path(tmp) / name).read_text(
                                encoding="utf-8")))

    def test_samples_carry_no_real_secrets(self):
        root = Path(__file__).resolve().parent.parent
        examples = root / "examples"
        for name in self.GENERATED:
            text = (examples / name).read_text(encoding="utf-8")
            self.assertNotIn("EXAMPLEKEY1234567890", text, name)
            self.assertNotIn(str(root), text, name)
        client = (examples / "redaction-client.md").read_text(
            encoding="utf-8")
        internal = (examples / "redaction-internal.md").read_text(
            encoding="utf-8")
        self.assertIn("[REDACTED]", client)
        self.assertIn("[REDACTED_EMAIL]", client)
        self.assertNotIn("dev@example.com", client)
        self.assertIn("[REDACTED]", internal)
        self.assertIn("dev@example.com", internal)
        prices = (examples / "prices.example.toml").read_text(
            encoding="utf-8")
        self.assertIn("PLACEHOLDER", prices)
        self.assertIn("NOT real", prices)

    def test_readme_link_targets_exist(self):
        root = Path(__file__).resolve().parent.parent
        for doc in (root / "README.md",
                    root / "examples" / "README.md"):
            text = doc.read_text(encoding="utf-8")
            for target in re.findall(r"\]\(([^)]+)\)", text):
                if target.startswith(("http://", "https://",
                                       "mailto:", "#")):
                    continue
                path = (doc.parent
                        / target.split("#")[0]).resolve()
                self.assertTrue(
                    path.exists(),
                    "%s links missing %s" % (doc.name, target))


class CliSurface(unittest.TestCase):
    """CLI freeze audit (v0.9.2): help, exit codes, error paths."""

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = receipt.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_help_everywhere(self):
        for argv in (["--help"], ["file", "--help"], ["latest", "--help"],
                     ["scan", "--help"], ["digest", "--help"],
                     ["list", "--help"], ["profiles", "--help"]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                with self.assertRaises(SystemExit) as cm:
                    receipt.main(argv)
            self.assertEqual(cm.exception.code, 0, argv)
            self.assertIn("usage: prooftab", out.getvalue(), argv)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit):
                receipt.main(["--help"])
        top = out.getvalue()
        self.assertIn("Receipts for work your coding agent did", top)
        self.assertIn("prooftab latest --client", top)
        self.assertIn("Exit codes: 0", top)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit):
                receipt.main(["latest", "--help"])
        latest = out.getvalue()
        for needle in ("(default all)", "(default 1)", "(default md)",
                       "(default USD)", "$PROOFTAB_CONFIG"):
            self.assertIn(needle, latest)

    def test_invalid_numbers_exit_2(self):
        fixture = str(FIXTURES / "codex-session.jsonl")
        cases = (
            ["file", fixture, "--rate", "-5"],
            ["file", fixture, "--rate", "0"],
            ["file", fixture, "--rate", "nan"],
            ["file", fixture, "--rate", "inf"],
            ["file", fixture, "--billable-hours", "-1"],
            ["file", fixture, "--billable-hours", "nan"],
            ["file", fixture, "--currency", "  "],
            ["latest", "--count", "0"],
            ["latest", "--count", "-2"],
            ["scan", "--days", "0"],
            ["scan", "--days", "-3"],
            ["list", "--days", "0"],
            ["digest", "--days", "0"],
        )
        for argv in cases:
            code, out, err = self.run_cli(argv)
            self.assertEqual(code, 2, argv)
            self.assertEqual(out, "", argv)
            self.assertIn("prooftab:", err, argv)
            self.assertNotIn("Traceback", err, argv)

    def test_profile_rate_nan_rejected(self):
        with self.assertRaises(receipt.ConfigError):
            receipt._validate_profile("defaults",
                                      {"rate": float("nan")})
        with self.assertRaises(receipt.ConfigError):
            receipt._validate_profile("defaults",
                                      {"rate": float("inf")})

    def test_empty_results_exit_0(self):
        with unittest.mock.patch.object(receipt, "discover",
                                        return_value=[]):
            for argv in (["latest"], ["scan"], ["list"]):
                code, out, err = self.run_cli(argv)
                self.assertEqual(code, 0, argv)
                self.assertEqual(out, "", argv)
                self.assertIn("No session", err, argv)

    def test_file_errors_exit_2(self):
        code, out, err = self.run_cli(["file", "/nonexistent/x.jsonl"])
        self.assertEqual(code, 2)
        self.assertIn("session file not found", err)
        code, out, err = self.run_cli(["file", str(FIXTURES)])
        self.assertEqual(code, 2)
        self.assertIn("not a regular file", err)

    def test_out_failure_exit_2_no_traceback(self):
        fixture = str(FIXTURES / "codex-session.jsonl")
        for argv in (["file", fixture, "--out", "/nonexistent-dir/x.md"],
                     ["digest", "--out", "/nonexistent-dir/x.md"]):
            code, out, err = self.run_cli(argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("cannot write", err, argv)
            self.assertNotIn("Traceback", err, argv)

    def test_out_success_and_currency_normalized(self):
        fixture = str(FIXTURES / "codex-session.jsonl")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "receipt.md"
            code, out, err = self.run_cli(
                ["file", fixture, "--rate", "80", "--currency", "eur",
                 "--out", str(target)])
            self.assertEqual(code, 0)
            self.assertEqual(out, "")  # receipt to file, note to stderr
            self.assertIn("Wrote", err)
            self.assertIn("EUR/h", target.read_text(encoding="utf-8"))

    def test_broken_pipe_is_quiet(self):
        class BrokenStdout(io.StringIO):
            def write(self, text):
                raise BrokenPipeError

        with unittest.mock.patch.object(sys, "stdout", BrokenStdout()):
            receipt._emit("receipt text")  # must not raise



class MalformedInput(unittest.TestCase):
    """Parsers must never traceback on damaged transcripts: bad lines
    are skipped, wrong-typed fields ignored, counts saned."""

    def load(self, text, name="session.jsonl"):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / name
            path.write_text(text, encoding="utf-8")
            return receipt.load_sessions(path)

    def assert_sane(self, sessions):
        for s in sessions:
            for value in s.usage.values():
                self.assertIsInstance(value, int)
                self.assertGreaterEqual(value, 0)
            for counter in s.usage_by_model.values():
                for value in counter.values():
                    self.assertGreater(value, 0)
            if s.duration is not None:
                self.assertGreaterEqual(s.duration.total_seconds(), 0)
            # every renderer survives whatever the parser kept
            receipt.render_markdown(sessions)
            receipt.render_html(sessions)
            receipt.render_csv(sessions)
            json.dumps([receipt.session_to_dict(s) for s in sessions])

    def test_empty_and_garbage_files(self):
        for text in ("", "\n\n\n", "not json at all\n{broken\n",
                     "[1,2,3]\n\"a string\"\n42\nnull\n"):
            self.assert_sane(self.load(text))

    def test_truncated_and_non_json_lines_between_good_ones(self):
        text = "\n".join([
            '{"type":"session_meta","payload":{"id":"x","cwd":"/tmp"}}',
            '{"type":"event_msg","payload":{"type":"user_message",'
            '"message":"do the thing"}}',
            '{"type":"event_msg","payload":{"type":"agent_mess',
            'plain text line, not json',
            '{"type":"event_msg","payload":{"type":"agent_message",'
            '"message":"done"}}',
        ])
        sessions = self.load(text, "rollout-x.jsonl")
        self.assertEqual(sessions[0].prompts, ["do the thing"])
        self.assertEqual(sessions[0].assistant_messages, ["done"])
        self.assert_sane(sessions)

    def test_codex_wrong_types(self):
        text = "\n".join([
            '{"type":"session_meta","payload":[1,2]}',
            '{"type":"turn_context","payload":{"model":["m"],"cwd":123}}',
            '{"type":"event_msg","payload":{"type":"token_count","info":'
            '{"total_token_usage":{"input_tokens":"abc",'
            '"output_tokens":[1],"cached_input_tokens":{"x":1}}}}}',
            '{"type":"event_msg","payload":{"type":"token_count","info":'
            '{"total_token_usage":{"input_tokens":NaN,'
            '"output_tokens":Infinity,"total_tokens":-50}}}}',
            '{"type":"event_msg","payload":{"type":"token_count","info":'
            '{"total_token_usage":{"input_tokens":"1200",'
            '"output_tokens":300.9,"cached_input_tokens":true}}}}',
            '{"type":"response_item","payload":{"type":"function_call",'
            '"name":["shell"],"arguments":"[1,2]"}}',
            '{"type":"item.completed","payload":{"item":'
            '{"type":"file_change","changes":[{"path":["x"]},'
            '{"path":"ok.py"},"junk"]}}}',
            '{"type":"item.completed","payload":{"item":'
            '{"type":"command_execution","command":"pytest",'
            '"exit_code":"0"}}}',
            '{"type":"turn.completed","usage":{"input_tokens":-5,'
            '"output_tokens":"many"}}',
        ])
        sessions = self.load(text, "rollout-x.jsonl")
        s = sessions[0]
        self.assertEqual(s.usage["input_tokens"], 1200)
        self.assertEqual(s.usage["output_tokens"], 300)
        self.assertIn("ok.py", s.files_changed)
        self.assertEqual(s.tests_run[0].exit_code, 0)
        self.assert_sane(sessions)

    def test_claude_wrong_types(self):
        text = "\n".join([
            '{"type":"assistant","message":[1,2]}',
            '{"type":"user","cwd":42,"sessionId":["x"],'
            '"message":{"content":"hello"}}',
            '{"type":"assistant","message":{"id":["m"],"model":["x"],'
            '"usage":{"input_tokens":Infinity,"output_tokens":-3,'
            '"cache_read_input_tokens":"25","weird":true},'
            '"content":[{"type":"tool_use","name":["Bash"],'
            '"input":{"command":"ls"}},'
            '{"type":"tool_use","name":"Edit","input":[1]},'
            '{"type":"text","text":"hi"}]}}',
        ])
        sessions = self.load(text)
        s = sessions[0]
        self.assertEqual(s.prompts, ["hello"])
        self.assertEqual(s.usage["cache_read_input_tokens"], 25)
        self.assertNotIn("output_tokens", s.usage)
        self.assert_sane(sessions)

    def test_gemini_wrong_types(self):
        text = "\n".join([
            '{"sessionId":"g1","projectHash":"h"}',
            '{"$set":{"messages":[{"id":["a"],"type":"user",'
            '"content":"lost"},{"id":"b","type":"user",'
            '"content":"kept"}]}}',
            '{"$patch":{"updates":[{"id":["b"],"content":"x"}],'
            '"removeIds":[["b"],null]}}',
            '{"$rewindTo":["b"]}',
            '{"type":"gemini","id":"c","model":["m"],'
            '"content":"reply","tokens":{"input":"abc","output":-1,'
            '"cached":NaN,"thoughts":"10"},'
            '"toolCalls":"not-a-list"}',
            '{"type":"gemini","id":"d","content":"more",'
            '"toolCalls":[{"name":["run_shell_command"],'
            '"args":{"command":"ls"},"status":"success"},'
            '{"name":"run_shell_command","args":{"command":42},'
            '"status":"success"}]}',
        ])
        sessions = self.load(text)
        s = sessions[0]
        self.assertEqual(s.source, "gemini")
        self.assertIn("kept", s.prompts)
        self.assertEqual(s.usage.get("thoughts"), 10)
        self.assert_sane(sessions)

    def test_gemini_legacy_wrong_types(self):
        doc = {"sessionId": "g", "projectHash": "h",
               "messages": ["junk", {"type": "user", "content": "hi"},
                            {"type": "gemini", "content": "yo",
                             "tokens": {"input": "lots"}}]}
        sessions = self.load(json.dumps(doc), "session.json")
        self.assertEqual(sessions[0].prompts, ["hi"])
        self.assert_sane(sessions)

    def test_aider_garbage(self):
        text = "\n".join([
            "preamble before any header",
            "# aider chat started at 2026-13-45 99:99:99",
            "#### fix it",
            "> Model: some-model with whole edit format",
            "> Tokens: 999999999999999999999k sent, "
            "1.2.3k received",
            "> Tokens: 2.4k sent, 960 received",
            "done",
            "# aider chat started at 2026-12-27 10:00:00",
            "#### second run",
            "ok",
        ])
        sessions = self.load(text, ".aider.chat.history.md")
        self.assertEqual(len(sessions), 2)
        self.assertGreaterEqual(sessions[0].usage["input_tokens"], 2400)
        self.assertLessEqual(sessions[0].usage["input_tokens"],
                             receipt._COUNT_CAP + 2400)
        self.assert_sane(sessions)

    def test_timestamps_out_of_order_invalid_and_mixed_tz(self):
        text = "\n".join([
            '{"type":"user","timestamp":"not-a-date",'
            '"message":{"content":"a"}}',
            '{"type":"user","timestamp":"2026-12-27T12:00:00Z",'
            '"message":{"content":"b"}}',
            '{"type":"user","timestamp":"2026-12-27T10:00:00",'
            '"message":{"content":"c"}}',
            '{"type":"user","timestamp":12345,'
            '"message":{"content":"d"}}',
            '{"type":"user","timestamp":"2026-13-01T00:00:00Z",'
            '"message":{"content":"e"}}',
        ])
        sessions = self.load(text)
        self.assertEqual(len(sessions[0].prompts), 5)
        self.assert_sane(sessions)

    def test_metadata_only_and_huge_line(self):
        huge = "x" * 1_000_000
        text = ('{"type":"session_meta","payload":{"id":"only"}}\n'
                '{"type":"event_msg","payload":{"type":"agent_message",'
                '"message":"' + huge + '"}}\n')
        sessions = self.load(text, "rollout-x.jsonl")
        self.assertEqual(sessions[0].session_id, "only")
        self.assert_sane(sessions)

    def test_cli_file_on_malformed_input_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rollout-bad.jsonl"
            path.write_text('{"type":"session_meta","payload":[1]}\n'
                            'garbage\n', encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = receipt.main(["file", str(path), "--no-git"])
            self.assertEqual(code, 0)
            self.assertIn("work receipt", out.getvalue())


class RedactionAdversarial(unittest.TestCase):
    SECRETS = [
        ("sk-" "proj-1234567890abcdefghij", "1234567890abcdefghij"),
        ("key is sk-" "ant-1234567890abcdefghij ok", "1234567890abcdefghij"),
        ('"api_key": "supersecretvalue123"', "supersecretvalue123"),
        ("API_KEY='supersecretvalue123'", "supersecretvalue123"),
        ("x-api-key: supersecretvalue123", "supersecretvalue123"),
        ('password="correct horse battery"', "correct horse"),
        ("Authorization: Bearer abcdefghijklmnopqrst", "abcdefghij"),
        ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpw"),
        ("basic dXNlcjpwYXNzd29yZA==", "dXNlcjpw"),
        ("https://alice:hunter2pass@example.com/repo.git", "hunter2pass"),
        ("ghp_" "1234567890abcdefghijklmnopqrstuv", "1234567890abc"),
        ("github_pat_" "1234567890abcdefghijklmnopqrstuv", "1234567890abc"),
        ("AKIA" "IOSFODNN7EXAMPLE", "IOSFODNN7"),
        ("ASIA" "IOSFODNN7EXAMPLE", "IOSFODNN7"),
        ("sk_" "live_51H7exampleexampleexample", "51H7example"),
        ("xoxb-" "123456789012-abcdefghijkl", "123456789012"),
        ("AIza" "SyA1234567890abcdefghijklmnopqrstuv", "SyA1234567890"),
        ("glpat-" "1234567890abcdefghij", "1234567890abc"),
        ("hf_" "1234567890abcdefghijklmnopqrstuvwx", "1234567890abc"),
        ("npm_" "1234567890abcdefghijklmnopqrstuvwx12", "1234567890abc"),
        ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0."
         "signaturepart123456", "eyJhbGci"),
        ("-----BEGIN RSA PRIVATE KEY-----\nMIIabc123def456\n"
         "-----END RSA PRIVATE KEY-----", "MIIabc123"),
        ("-----BEGIN OPENSSH PRIVATE KEY-----\nMIIabc123def456\n"
         "(truncated, no end)", "MIIabc123"),
        ("mail first.last+tag@mail.example.co.uk please",
         "first.last+tag"),
    ]

    def test_client_mode_catches_secret_shapes(self):
        for text, leaked in self.SECRETS:
            with self.subTest(text=text[:40]):
                self.assertNotIn(leaked, receipt.redact(text))

    def test_internal_mode_keeps_email_but_not_secrets(self):
        out = receipt.redact("mail a.b+tag@example.com key "
                             "sk-" "proj-1234567890abcdefghij",
                             emails=False)
        self.assertIn("a.b+tag@example.com", out)
        self.assertNotIn("1234567890abcdefghij", out)

    def test_ordinary_text_not_mangled(self):
        text = ("risk-management-plan-for-the-team reviewed commit "
                "578ad6700c743183dc00a2034af34dc307977347 in "
                "/home/dev/project/src/main.py; the secret sauce is "
                "patience, basic principles apply, token effort "
                "counts, and the task-force shipped it")
        self.assertEqual(receipt.redact(text), text)


class PerformanceSmoke(unittest.TestCase):
    def test_large_transcript_loads_and_renders_quickly(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rollout-big.jsonl"
            with path.open("w", encoding="utf-8") as fh:
                fh.write('{"type":"session_meta","payload":'
                         '{"id":"big","cwd":"/tmp"}}\n')
                for i in range(30000):
                    fh.write(json.dumps({
                        "type": "event_msg",
                        "timestamp": "2026-12-27T10:00:01Z",
                        "payload": {"type": "agent_message",
                                    "message": "step %d %s"
                                               % (i, "x" * 200)}})
                        + "\n")
            start = time.perf_counter()
            sessions = receipt.load_sessions(path)
            receipt.render_markdown(sessions)
            receipt.render_html(sessions)
            elapsed = time.perf_counter() - start
        self.assertEqual(len(sessions[0].assistant_messages), 30000)
        self.assertLess(elapsed, 15)

    def test_redact_many_unterminated_key_headers_is_linear(self):
        evil = ("-----BEGIN RSA PRIVATE KEY-----\n" + "A" * 1000
                + "\n") * 500
        start = time.perf_counter()
        out = receipt.redact(evil)
        elapsed = time.perf_counter() - start
        self.assertNotIn("A" * 100, out)
        self.assertLess(elapsed, 5)


class DateRange(unittest.TestCase):
    """--since/--until explicit ranges for scan and digest (v0.10)."""

    def test_window_range(self):
        from datetime import date
        start, end, label = receipt.digest_window(
            since="2026-12-01", until="2026-12-31")
        self.assertEqual((start, end), (date(2026, 12, 1),
                                        date(2027, 1, 1)))
        self.assertEqual(label, "2026-12-01 to 2026-12-31")
        # until defaults to today
        start, end, label = receipt.digest_window(
            since="2026-12-20", today=date(2026, 12, 27))
        self.assertEqual(end, date(2026, 12, 28))
        self.assertEqual(label, "2026-12-20 to 2026-12-27")
        # single day is a valid range
        start, end, _ = receipt.digest_window(
            since="2026-12-27", until="2026-12-27")
        self.assertEqual((end - start).days, 1)

    def test_window_range_rejects_bad_input(self):
        for bad in ({"since": "2026/12/01"},
                    {"since": "2026-2-1"},
                    {"since": "2026-02-30"},
                    {"since": "2026-12-31", "until": "2026-12-01"},
                    {"until": "2026-12-31"},
                    {"since": "2020-01-01", "until": "2026-12-31"}):
            with self.assertRaises(ValueError, msg=str(bad)):
                receipt.digest_window(**bad)

    def _fixture_home(self, tmp):
        sessions_dir = Path(tmp) / "sessions"
        sessions_dir.mkdir()
        shutil.copy(FIXTURES / "codex-session.jsonl", sessions_dir)
        return {"CODEX_HOME": tmp, "CLAUDE_CONFIG_DIR": tmp,
                "GEMINI_CLI_HOME": tmp}

    def test_cli_scan_range_filters_and_labels_period(self):
        # Codex fixture session starts 2026-12-26 (local date may
        # shift a day by timezone; use a wide December range).
        with tempfile.TemporaryDirectory() as tmp:
            env = self._fixture_home(tmp)
            out = io.StringIO()
            with unittest.mock.patch.dict(os.environ, env):
                with contextlib.redirect_stdout(out):
                    code = receipt.main(
                        ["scan", "--source", "codex", "--no-git",
                         "--since", "2026-12-01",
                         "--until", "2026-12-31"])
            self.assertEqual(code, 0)
            self.assertIn("Period: **2026-12-01 to 2026-12-31**",
                          out.getvalue())
            self.assertIn("Sessions covered: **1**", out.getvalue())
            self.assertNotIn("EXAMPLEKEY1234567890", out.getvalue())
            # a range with no sessions: exit 0, note on stderr
            out, err = io.StringIO(), io.StringIO()
            with unittest.mock.patch.dict(os.environ, env):
                with contextlib.redirect_stdout(out), \
                        contextlib.redirect_stderr(err):
                    code = receipt.main(
                        ["scan", "--source", "codex", "--no-git",
                         "--since", "2026-11-01",
                         "--until", "2026-11-30"])
            self.assertEqual(code, 0)
            self.assertEqual(out.getvalue(), "")
            self.assertIn("No sessions in 2026-11-01 to 2026-11-30",
                          err.getvalue())

    def test_cli_range_conflicts_and_bad_dates_exit_2(self):
        for argv in (["scan", "--days", "7", "--since", "2026-12-01"],
                     ["scan", "--since", "nope"],
                     ["scan", "--until", "2026-12-31"],
                     ["scan", "--since", "2026-12-31",
                      "--until", "2026-12-01"],
                     ["digest", "--week", "2026-W52",
                      "--since", "2026-12-01"],
                     ["digest", "--days", "7",
                      "--since", "2026-12-01"]):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = receipt.main(argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("prooftab:", err.getvalue())

    def test_cli_digest_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._fixture_home(tmp)
            out = io.StringIO()
            with unittest.mock.patch.dict(os.environ, env):
                with contextlib.redirect_stdout(out):
                    code = receipt.main(
                        ["digest", "--source", "codex", "--no-git",
                         "--since", "2026-12-01",
                         "--until", "2026-12-31",
                         "--format", "json"])
            self.assertEqual(code, 0)
            d = json.loads(out.getvalue())
            self.assertEqual(d["totals"]["sessions"], 1)
            self.assertEqual(len(d["days"]), 31)
            self.assertEqual(d["period"]["label"], "2026-12-01 to 2026-12-31")

    def test_window_month(self):
        from datetime import date
        start, end, label = receipt.digest_window(month="2026-12")
        self.assertEqual((start, end), (date(2026, 12, 1),
                                        date(2027, 1, 1)))
        self.assertEqual(label, "2026-12 (2026-12-01 to 2026-12-31)")
        # leap-year February
        start, end, _ = receipt.digest_window(month="2028-02")
        self.assertEqual((end - start).days, 29)
        for bad in ("2026-13", "2026-00", "2026-1", "Dec 2026"):
            with self.assertRaises(ValueError, msg=bad):
                receipt.digest_window(month=bad)

    def test_cli_month_scan_digest_and_conflicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._fixture_home(tmp)
            out = io.StringIO()
            with unittest.mock.patch.dict(os.environ, env):
                with contextlib.redirect_stdout(out):
                    code = receipt.main(
                        ["scan", "--source", "codex", "--no-git",
                         "--month", "2026-12"])
            self.assertEqual(code, 0)
            self.assertIn("Period: **2026-12 (2026-12-01 to "
                          "2026-12-31)**", out.getvalue())
            out = io.StringIO()
            with unittest.mock.patch.dict(os.environ, env):
                with contextlib.redirect_stdout(out):
                    code = receipt.main(
                        ["digest", "--source", "codex", "--no-git",
                         "--month", "2026-12", "--format", "json"])
            self.assertEqual(code, 0)
            d = json.loads(out.getvalue())
            self.assertEqual(len(d["days"]), 31)
        for argv in (["scan", "--month", "2026-12", "--days", "7"],
                     ["scan", "--month", "2026-12",
                      "--since", "2026-12-01"],
                     ["scan", "--month", "2026-13"],
                     ["digest", "--month", "2026-12",
                      "--week", "2026-W52"]):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = receipt.main(argv)
            self.assertEqual(code, 2, argv)

    def test_period_in_html_header(self):
        s = receipt.load_session(FIXTURES / "codex-session.jsonl")
        page = receipt.render_html([s], period="2026-12-01 to "
                                              "2026-12-31")
        self.assertIn("Period <b>2026-12-01 to 2026-12-31</b>", page)
        self.assertNotIn("Period <b>", receipt.render_html([s]))


class CwdFilter(unittest.TestCase):
    def _s(self, cwd):
        return receipt.Session(source="codex", path="x", cwd=cwd)

    def test_match_semantics(self):
        sessions = [self._s("/home/dev/Shop-API"),
                    self._s(r"C:\work\shop-api\sub"),
                    self._s("/home/dev/other-client"), self._s("")]
        kept, excluded = receipt.filter_sessions_by_cwd(
            sessions, "shop-api")
        self.assertEqual(len(kept), 2)
        self.assertEqual(excluded, 2)
        # Windows-style needle matches POSIX-recorded cwd too
        kept, _ = receipt.filter_sessions_by_cwd(
            sessions, r"dev\shop")
        self.assertEqual(len(kept), 1)
        kept, excluded = receipt.filter_sessions_by_cwd(sessions, "")
        self.assertEqual((len(kept), excluded), (4, 0))

    def test_cli_file_filter_and_empty(self):
        fixture = str(FIXTURES / "codex-session.jsonl")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = receipt.main(["file", fixture,
                                 "--cwd-contains", "no-such-project"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("excluded 1", err.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = receipt.main(["file", fixture,
                                 "--cwd-contains", "SHOP"])
        self.assertEqual(code, 0)
        self.assertIn("shop-api", out.getvalue())

    def test_profile_preset_and_flag_override(self):
        fh = tempfile.NamedTemporaryFile(
            "w", suffix=".toml", delete=False, encoding="utf-8")
        fh.write('[profiles.acme]\nclient = "Acme"\n'
                 'cwd_contains = "other-client"\n')
        fh.close()
        self.addCleanup(Path(fh.name).unlink, missing_ok=True)
        fixture = str(FIXTURES / "codex-session.jsonl")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = receipt.main(["file", fixture, "--config", fh.name,
                                 "--profile", "acme"])
        self.assertEqual((code, out.getvalue()), (0, ""))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = receipt.main(["file", fixture, "--config", fh.name,
                                 "--profile", "acme",
                                 "--cwd-contains", "shop-api"])
        self.assertEqual(code, 0)
        self.assertIn("Acme", out.getvalue())
        # bad profile value / empty flag: exit 2, no traceback
        cfg = receipt.load_config(Path(fh.name))
        cfg["profiles"]["acme"]["cwd_contains"] = "  "
        with self.assertRaises(receipt.ConfigError):
            receipt.resolve_settings(cfg, "acme")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = receipt.main(["file", fixture,
                                 "--cwd-contains", " "])
        self.assertEqual(code, 2)


class IssuerReference(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = receipt.load_session(FIXTURES / "codex-session.jsonl")

    def test_header_in_md_html_csv_and_digest(self):
        kw = {"issuer": "Dev Example", "reference": "INV-2026-001"}
        md = receipt.render_markdown([self.s], client_name="Acme", **kw)
        self.assertIn("Prepared by: **Dev Example**", md)
        self.assertIn("Reference: **INV-2026-001**", md)
        page = receipt.render_html([self.s], client_name="Acme", **kw)
        self.assertIn("Prepared by <b>Dev Example</b>", page)
        self.assertIn("Reference <b>INV-2026-001</b>", page)
        csv_text = receipt.render_csv([self.s], **kw)
        self.assertIn(",issuer,reference,tax_label", csv_text.splitlines()[0])
        self.assertIn(",Dev Example,INV-2026-001,,,,,,",
                      csv_text.splitlines()[1])
        from datetime import date
        digest = receipt.build_digest(
            [self.s], date(2026, 12, 21), date(2026, 12, 28), **kw)
        self.assertEqual(digest["issuer"], "Dev Example")
        self.assertEqual(digest["reference"], "INV-2026-001")
        self.assertIn("Reference: **INV-2026-001**",
                      receipt.render_digest_markdown(digest))
        self.assertIn("Reference <b>INV-2026-001</b>",
                      receipt.render_digest_html(digest))
        # omitted by default: no empty header lines
        self.assertNotIn("Prepared by", receipt.render_markdown([self.s]))
        self.assertNotIn("Reference", receipt.render_html([self.s]))

    def test_header_escaped_and_single_line(self):
        evil = '<img onerror="x">\n# Injected'
        page = receipt.render_html([self.s], issuer=evil,
                                   reference="INV\n-1")
        self.assertNotIn("<img onerror", page)
        self.assertIn("&lt;img", page)
        md = receipt.render_markdown([self.s], issuer=evil)
        self.assertNotIn("\n# Injected", md)
        self.assertIn("Prepared by: **<img", md)

    def test_cli_json_envelope_and_validation(self):
        fixture = str(FIXTURES / "codex-session.jsonl")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = receipt.main(
                ["file", fixture, "--no-git", "--format", "json",
                 "--client", "Acme", "--issuer", "Dev Example",
                 "--reference", "INV-2026-001"])
        self.assertEqual(code, 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["client"], "Acme")
        self.assertEqual(data["issuer"], "Dev Example")
        self.assertEqual(data["reference"], "INV-2026-001")
        self.assertEqual(len(data["sessions"]), 1)
        self.assertEqual(data["sessions"][0]["source"], "codex")
        for argv in (["file", fixture, "--issuer", "  "],
                     ["file", fixture, "--reference", ""],
                     ["file", fixture, "--reference", "x" * 201]):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(receipt.main(argv), 2, argv)
            self.assertIn("prooftab:", err.getvalue())

    def test_profile_issuer_preset_reference_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cfg.toml"
            cfg.write_text('[profiles.acme]\nclient = "Acme"\n'
                           'issuer = "Dev Example"\n',
                           encoding="utf-8")
            fixture = str(FIXTURES / "codex-session.jsonl")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = receipt.main(
                    ["file", fixture, "--no-git", "--config", str(cfg),
                     "--profile", "acme"])
            self.assertEqual(code, 0)
            self.assertIn("Prepared by: **Dev Example**", out.getvalue())
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = receipt.main(
                    ["file", fixture, "--no-git", "--config", str(cfg),
                     "--profile", "acme", "--issuer", "Other Dev"])
            self.assertEqual(code, 0)
            self.assertIn("Prepared by: **Other Dev**", out.getvalue())
            self.assertNotIn("Dev Example", out.getvalue())
            # reference identifies one receipt: never presettable
            cfg.write_text('[profiles.acme]\nreference = "INV-1"\n',
                           encoding="utf-8")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = receipt.main(
                    ["file", fixture, "--config", str(cfg),
                     "--profile", "acme"])
            self.assertEqual(code, 2)
            self.assertIn("cannot be preset", err.getvalue())


class TaxLine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = receipt.load_session(FIXTURES / "codex-session.jsonl")
        cls.kw = {"rate": 80, "currency": "EUR", "billable_hours": 2.5,
                  "tax_rate": 20, "tax_label": "VAT"}

    def test_tax_in_md_html_csv_json_and_digest(self):
        md = receipt.render_markdown([self.s], **self.kw)
        self.assertIn("- VAT (20%): **40.00 EUR**", md)
        self.assertIn("- Total due: **240.00 EUR**", md)
        page = receipt.render_html([self.s], **self.kw)
        self.assertIn("Total due incl. VAT 20%", page)
        self.assertIn("\u20ac240.00", page)
        csv_text = receipt.render_csv([self.s], **self.kw)
        self.assertIn(",VAT,20.0,200.00,40.00,240.00,EUR,,,,false,sha256:",
                      csv_text.splitlines()[1])
        from datetime import date
        digest = receipt.build_digest(
            [self.s], date(2026, 12, 21), date(2026, 12, 28), **self.kw)
        self.assertEqual(digest["value"]["tax"]["total_due"], 240.0)
        self.assertIn("Total due: 240.00 EUR",
                      receipt.render_digest_markdown(digest))
        self.assertIn("Total due incl. VAT 20%",
                      receipt.render_digest_html(digest))
        # CLI JSON envelope carries the billing breakdown
        fixture = str(FIXTURES / "codex-session.jsonl")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = receipt.main(
                ["file", fixture, "--no-git", "--format", "json",
                 "--rate", "80", "--currency", "EUR",
                 "--billable-hours", "2.5", "--tax-rate", "20",
                 "--tax-label", "VAT"])
        self.assertEqual(code, 0)
        billing = json.loads(out.getvalue())["billing"]
        self.assertEqual(billing["amount"], 200.0)
        self.assertEqual(billing["tax"]["tax_amount"], 40.0)
        self.assertEqual(billing["tax"]["total_due"], 240.0)

    def test_tax_never_on_indicative_estimate_and_rounding(self):
        # No confirmed billable hours: tax must not dress the
        # wall-clock estimate up as an invoice total.
        md = receipt.render_markdown(
            [self.s], rate=80, tax_rate=20, tax_label="VAT")
        self.assertIn("Indicative value", md)
        self.assertNotIn("Total due", md)
        self.assertNotIn("VAT", md)
        # Half-up cent rounding, not float/banker's artifacts.
        tax = receipt._tax_breakdown(10.005, 10, "Tax")
        self.assertEqual(tax["subtotal"], 10.01)
        self.assertEqual(tax["tax_amount"], 1.0)
        self.assertEqual(tax["total_due"], 11.01)
        self.assertIsNone(receipt._tax_breakdown(100, None))

    def test_tax_profile_preset_and_validation(self):
        fixture = str(FIXTURES / "codex-session.jsonl")
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cfg.toml"
            cfg.write_text('[profiles.acme]\nrate = 80\n'
                           'currency = "EUR"\ntax_rate = 20\n'
                           'tax_label = "VAT"\n', encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = receipt.main(
                    ["file", fixture, "--no-git", "--config", str(cfg),
                     "--profile", "acme", "--billable-hours", "2.5"])
            self.assertEqual(code, 0)
            self.assertIn("- Total due: **240.00 EUR**", out.getvalue())
            # flag overrides profile
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = receipt.main(
                    ["file", fixture, "--no-git", "--config", str(cfg),
                     "--profile", "acme", "--billable-hours", "2.5",
                     "--tax-rate", "10", "--tax-label", "GST"])
            self.assertEqual(code, 0)
            self.assertIn("- GST (10%): **20.00 EUR**", out.getvalue())
            cfg.write_text('[profiles.acme]\ntax_rate = 120\n',
                           encoding="utf-8")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(receipt.main(
                    ["file", fixture, "--config", str(cfg),
                     "--profile", "acme"]), 2)
            self.assertIn("tax_rate", err.getvalue())
        for argv in (["file", fixture, "--tax-rate", "0"],
                     ["file", fixture, "--tax-rate", "101"],
                     ["file", fixture, "--tax-rate", "nan"],
                     ["file", fixture, "--tax-label", "  "],
                     ["file", fixture, "--tax-label", "x" * 51]):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(receipt.main(argv), 2, argv)
            self.assertIn("prooftab:", err.getvalue())


class PaymentDue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = receipt.load_session(FIXTURES / "codex-session.jsonl")

    def test_due_in_md_html_csv_json_and_digest(self):
        kw = {"due_date": "2027-01-15"}
        self.assertIn("Payment due: 2027-01-15",
                      receipt.render_markdown([self.s], **kw))
        self.assertIn("Payment due: 2027-01-15",
                      receipt.render_html([self.s], **kw))
        csv_text = receipt.render_csv([self.s], **kw)
        self.assertTrue(csv_text.splitlines()[0].endswith(
            ",payment_due_date,payment_terms_days,"
            "payment_instructions,sample,fingerprint"))
        self.assertIn(",2027-01-15,,,false,sha256:",
                      csv_text.splitlines()[1])
        from datetime import date
        digest = receipt.build_digest(
            [self.s], date(2026, 12, 21), date(2026, 12, 28), **kw)
        self.assertEqual(digest["payment"],
                         {"due_date": "2027-01-15", "terms_days": None})
        self.assertIn("Payment due: 2027-01-15",
                      receipt.render_digest_markdown(digest))
        self.assertIn("Payment due: 2027-01-15",
                      receipt.render_digest_html(digest))
        fixture = str(FIXTURES / "codex-session.jsonl")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = receipt.main(
                ["file", fixture, "--no-git", "--format", "json",
                 "--due-date", "2027-01-15"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["payment"],
                         {"due_date": "2027-01-15", "terms_days": None})
        # nothing set: no invented due line anywhere
        self.assertNotIn("Payment due",
                         receipt.render_markdown([self.s]))

    def test_terms_compute_and_explicit_date_wins(self):
        from datetime import date
        payment = receipt._payment_due("", 14, today=date(2027, 1, 1))
        self.assertEqual(payment, {"due_date": "2027-01-15",
                                   "terms_days": 14})
        self.assertEqual(receipt._due_text(payment),
                         "Payment due: 2027-01-15 (14 days)")
        self.assertEqual(
            receipt._payment_due("", 0, today=date(2027, 1, 1)),
            {"due_date": "2027-01-01", "terms_days": 0})
        # explicit date wins; terms it did not produce are not shown
        payment = receipt._payment_due("2027-02-01", 14,
                                       today=date(2027, 1, 1))
        self.assertEqual(payment, {"due_date": "2027-02-01",
                                   "terms_days": None})
        self.assertIsNone(receipt._payment_due())
        with self.assertRaises(ValueError):
            receipt._payment_due("2027-02-30")

    def test_terms_profile_preset_and_validation(self):
        fixture = str(FIXTURES / "codex-session.jsonl")
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cfg.toml"
            cfg.write_text("[profiles.acme]\n"
                           "payment_terms_days = 14\n",
                           encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = receipt.main(
                    ["file", fixture, "--no-git", "--config", str(cfg),
                     "--profile", "acme"])
            self.assertEqual(code, 0)
            self.assertIn("(14 days)", out.getvalue())
            # explicit due date overrides preset terms, no terms shown
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = receipt.main(
                    ["file", fixture, "--no-git", "--config", str(cfg),
                     "--profile", "acme", "--due-date", "2027-03-01"])
            self.assertEqual(code, 0)
            self.assertIn("Payment due: 2027-03-01", out.getvalue())
            self.assertNotIn("(14 days)", out.getvalue())
            # due_date itself cannot be preset; bad terms rejected
            for body in ('due_date = "2027-03-01"\n',
                         "payment_terms_days = 366\n",
                         "payment_terms_days = 1.5\n",
                         "payment_terms_days = true\n"):
                cfg.write_text("[profiles.acme]\n" + body,
                               encoding="utf-8")
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    self.assertEqual(receipt.main(
                        ["file", fixture, "--config", str(cfg),
                         "--profile", "acme"]), 2, body)
                self.assertIn("prooftab:", err.getvalue())
        for argv in (["file", fixture, "--due-date", "2027-02-30"],
                     ["file", fixture, "--due-date", "15/01/2027"],
                     ["file", fixture, "--due-date", "  "],
                     ["file", fixture, "--payment-terms-days", "-1"],
                     ["file", fixture, "--payment-terms-days", "366"]):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(receipt.main(argv), 2, argv)
            self.assertIn("prooftab:", err.getvalue())


class PaymentInstructions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = receipt.load_session(FIXTURES / "codex-session.jsonl")

    def test_instructions_in_all_formats_and_digest(self):
        fake_key = "sk-" + "proj-" + "A" * 24
        text = ("Bank transfer to Example Bank\n"
                "IBAN: DE00 1234 5678\n"
                "PayPal: pay@example.com\n"
                f"api_key={fake_key}")
        kw = {"payment_instructions": text}
        md = receipt.render_markdown([self.s], **kw)
        self.assertIn("## Payment", md)
        self.assertIn("IBAN: DE00 1234 5678", md)
        # user-supplied payee email kept; secret still redacted
        self.assertIn("pay@example.com", md)
        self.assertNotIn(fake_key, md)
        page = receipt.render_html([self.s], **kw)
        self.assertIn("<h2>Payment</h2>", page)
        self.assertIn("pay@example.com", page)
        self.assertNotIn(fake_key, page)
        csv_text = receipt.render_csv([self.s], **kw)
        self.assertIn("payment_instructions", csv_text.splitlines()[0])
        self.assertIn("IBAN: DE00 1234 5678", csv_text)
        self.assertNotIn(fake_key, csv_text)
        from datetime import date
        digest = receipt.build_digest(
            [self.s], date(2026, 12, 21), date(2026, 12, 28), **kw)
        self.assertIn("IBAN: DE00 1234 5678",
                      digest["payment_instructions"])
        self.assertIn("## Payment",
                      receipt.render_digest_markdown(digest))
        self.assertIn("<h2>Payment</h2>",
                      receipt.render_digest_html(digest))
        fixture = str(FIXTURES / "codex-session.jsonl")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = receipt.main(
                ["file", fixture, "--no-git", "--format", "json",
                 "--payment-instructions", text])
        self.assertEqual(code, 0)
        env = json.loads(out.getvalue())
        self.assertIn("pay@example.com",
                      env["payment_instructions"])
        self.assertNotIn(fake_key, env["payment_instructions"])
        # nothing set: no Payment section invented
        self.assertNotIn("## Payment",
                         receipt.render_markdown([self.s]))
        self.assertEqual(receipt.build_digest(
            [self.s], date(2026, 12, 21),
            date(2026, 12, 28))["payment_instructions"], "")

    def test_instructions_cleaning_and_md_injection(self):
        cleaned = receipt._clean_instructions(
            "  Line one \r\n\r\n\r\n# Not a heading\n\n")
        self.assertEqual(cleaned, "Line one\n\n# Not a heading")
        md = receipt.render_markdown(
            [self.s], payment_instructions="# Not a heading")
        self.assertIn("\\# Not a heading", md)
        page = receipt.render_html(
            [self.s],
            payment_instructions="<script>alert(1)</script>")
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_instructions_profile_preset_override_validation(self):
        fixture = str(FIXTURES / "codex-session.jsonl")
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cfg.toml"
            cfg.write_text(
                "[profiles.acme]\n"
                'payment_instructions = "Bank transfer, ref INV"\n',
                encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = receipt.main(
                    ["file", fixture, "--no-git", "--config",
                     str(cfg), "--profile", "acme"])
            self.assertEqual(code, 0)
            self.assertIn("Bank transfer, ref INV", out.getvalue())
            # explicit flag wins over the preset
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = receipt.main(
                    ["file", fixture, "--no-git", "--config",
                     str(cfg), "--profile", "acme",
                     "--payment-instructions", "Cash on delivery"])
            self.assertEqual(code, 0)
            self.assertIn("Cash on delivery", out.getvalue())
            self.assertNotIn("Bank transfer", out.getvalue())
            # profiles listing masks the value
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = receipt.main(
                    ["profiles", "--config", str(cfg)])
            self.assertEqual(code, 0)
            self.assertIn("payment_instructions=(set)",
                          out.getvalue())
            self.assertNotIn("Bank transfer", out.getvalue())
            # over-long preset rejected
            cfg.write_text(
                "[profiles.acme]\npayment_instructions = \""
                + "x" * 1001 + "\"\n", encoding="utf-8")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(receipt.main(
                    ["file", fixture, "--config", str(cfg),
                     "--profile", "acme"]), 2)
        for argv in (["file", fixture,
                      "--payment-instructions", "  "],
                     ["file", fixture,
                      "--payment-instructions", "x" * 1001]):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(receipt.main(argv), 2, argv[:3])
            self.assertIn("prooftab:", err.getvalue())


class Doctor(unittest.TestCase):
    def run_doctor(self, env, argv=("doctor",)):
        out = io.StringIO()
        with unittest.mock.patch.dict(os.environ, env):
            with contextlib.redirect_stdout(out):
                code = receipt.main(list(argv))
        return code, out.getvalue()

    def test_doctor_counts_without_reading_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            sessions = Path(tmp) / "sessions"
            sessions.mkdir()
            # Garbage contents: doctor must count, never parse.
            (sessions / "rollout-x.jsonl").write_text(
                "not json at all", encoding="utf-8")
            env = {"CODEX_HOME": tmp, "CLAUDE_CONFIG_DIR": tmp,
                   "GEMINI_CLI_HOME": tmp,
                   "PROOFTAB_CONFIG": str(Path(tmp) / "nope.toml")}
            code, out = self.run_doctor(env)
            self.assertEqual(code, 0)
            self.assertIn("[ok]      Codex: 1 session file(s)", out)
            self.assertIn("never reads session contents", out)
            self.assertIn("not present", out)  # config optional

    def test_doctor_missing_folders_give_hints_exit_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"CODEX_HOME": tmp, "CLAUDE_CONFIG_DIR": tmp,
                   "GEMINI_CLI_HOME": tmp,
                   "PROOFTAB_CONFIG": str(Path(tmp) / "nope.toml")}
            code, out = self.run_doctor(env)
            self.assertEqual(code, 0)
            self.assertIn("[missing] Codex", out)
            self.assertIn("$CODEX_HOME", out)
            self.assertIn("0 session file(s)", out)

    def test_doctor_broken_config_exit_2_and_valid_config_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cfg.toml"
            cfg.write_text("[profiles.acme]\nrate = -1\n",
                           encoding="utf-8")
            env = {"CODEX_HOME": tmp, "CLAUDE_CONFIG_DIR": tmp,
                   "GEMINI_CLI_HOME": tmp}
            code, out = self.run_doctor(
                env, ("doctor", "--config", str(cfg)))
            self.assertEqual(code, 2)
            self.assertIn("[error]   config", out)
            cfg.write_text('[profiles.acme]\nclient = "Acme"\n',
                           encoding="utf-8")
            code, out = self.run_doctor(
                env, ("doctor", "--config", str(cfg)))
            self.assertEqual(code, 0)
            self.assertIn("1 profile(s)", out)
            self.assertIn("no price table", out)



class Demo(unittest.TestCase):
    def run_demo(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = receipt.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_demo_all_formats_labeled_sample(self):
        for fmt in ("md", "html", "json", "csv"):
            with self.subTest(fmt=fmt):
                code, out, _ = self.run_demo(
                    ("demo", "--format", fmt))
                self.assertEqual(code, 0)
                self.assertIn("SAMPLE", out)
                self.assertIn("fictional", out)
        code, out, _ = self.run_demo(("demo",))  # md is the default
        self.assertEqual(code, 0)
        self.assertIn("not a client receipt", out)
        self.assertIn("NOT AN INVOICE", out)
        # Honesty rules hold in the sample too: indicative estimate
        # only, cost explicitly not estimated, no billable line.
        self.assertIn("estimate only", out)
        self.assertIn("not estimated", out)
        self.assertNotIn("Billable:", out)

    def test_demo_json_and_csv_sample_flags(self):
        code, out, _ = self.run_demo(("demo", "--format", "json"))
        self.assertEqual(code, 0)
        env = json.loads(out)
        self.assertIs(env["sample"], True)
        self.assertIn("SAMPLE", env["sample_notice"])
        self.assertIsNone(env["billing"])
        self.assertEqual(len(env["sessions"]), 2)
        code, out, _ = self.run_demo(("demo", "--format", "csv"))
        self.assertEqual(code, 0)
        lines = out.strip().splitlines()
        self.assertTrue(lines[0].endswith(",sample,fingerprint"))
        self.assertTrue(all(",true,sha256:" in ln
                            for ln in lines[1:]))
        # Real receipts carry sample=false, never a missing column.
        real = receipt.render_csv(
            [receipt.load_session(FIXTURES / "codex-session.jsonl")])
        self.assertIn(",false,sha256:",
                      real.strip().splitlines()[1])

    def test_demo_out_and_bad_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "demo.html"
            code, _, err = self.run_demo(
                ("demo", "--format", "html", "--out", str(target)))
            self.assertEqual(code, 0)
            self.assertIn("SAMPLE", err)
            text = target.read_text(encoding="utf-8")
            self.assertIn("SAMPLE", text)
            self.assertIn("not a client receipt", text)
            bad = Path(tmp) / "nope" / "demo.md"
            code, _, _ = self.run_demo(
                ("demo", "--out", str(bad)))
            self.assertEqual(code, 2)
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                receipt.main(["demo", "--format", "yaml"])
        self.assertEqual(cm.exception.code, 2)

class Fingerprint(unittest.TestCase):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = receipt.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    @staticmethod
    def fp_of(text):
        m = re.search(r"sha256:[0-9a-f]{64}", text)
        return m.group(0) if m else None

    def test_consistent_across_formats_same_generation(self):
        # Same generated stamp => same fingerprint in every format.
        s = receipt.load_session(FIXTURES / "codex-session.jsonl")
        kw = dict(client_name="Acme", rate=80,
                  generated="2027-01-02 14:37")
        data = receipt.receipt_data([s], **kw)
        fp = data["fingerprint"]
        self.assertEqual(
            self.fp_of(receipt.render_markdown(
                [s], fingerprint=fp, **kw)), fp)
        self.assertEqual(
            self.fp_of(receipt.render_html(
                [s], fingerprint=fp, **kw)), fp)
        self.assertEqual(
            self.fp_of(receipt.render_csv(
                [s], fingerprint=fp,
                generated=kw["generated"])), fp)
        # Renderers computing it themselves agree too.
        self.assertEqual(
            self.fp_of(receipt.render_markdown([s], **kw)), fp)
        self.assertIn("not a signature",
                      receipt.render_markdown([s], **kw))

    def test_verify_ok_tamper_and_old(self):
        code, out, _ = self.run_cli(("demo", "--format", "json"))
        self.assertEqual(code, 0)
        env = json.loads(out)
        self.assertRegex(env["fingerprint"],
                         r"^sha256:[0-9a-f]{64}$")
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "receipt.json"
            good.write_text(out, encoding="utf-8")
            code, out, _ = self.run_cli(("verify", str(good)))
            self.assertEqual(code, 0)
            self.assertIn("OK", out)
            # Tamper: change a name, keep the fingerprint.
            env["client"] = "Mallory"
            bad = Path(tmp) / "tampered.json"
            bad.write_text(json.dumps(env), encoding="utf-8")
            code, _, err = self.run_cli(("verify", str(bad)))
            self.assertEqual(code, 2)
            self.assertIn("MISMATCH", err)
            # Tamper a number.
            env2 = json.loads(good.read_text(encoding="utf-8"))
            env2["sessions"][0]["duration_seconds"] += 3600
            bad.write_text(json.dumps(env2), encoding="utf-8")
            code, _, err = self.run_cli(("verify", str(bad)))
            self.assertEqual(code, 2)
            self.assertIn("MISMATCH", err)
            # Old receipt without fingerprint.
            del env2["fingerprint"]
            bad.write_text(json.dumps(env2), encoding="utf-8")
            code, _, err = self.run_cli(("verify", str(bad)))
            self.assertEqual(code, 2)
            self.assertIn("no fingerprint", err)
            # Invalid JSON, non-object, missing file: exit 2, no crash.
            bad.write_text("{not json", encoding="utf-8")
            self.assertEqual(self.run_cli(("verify", str(bad)))[0], 2)
            bad.write_text("[1, 2]", encoding="utf-8")
            self.assertEqual(self.run_cli(("verify", str(bad)))[0], 2)
            self.assertEqual(
                self.run_cli(("verify", str(Path(tmp) / "nope.json")))[0],
                2)

    def test_number_and_unicode_round_trip(self):
        # 80.0 at generation, 80 after a JSON edit: same fingerprint.
        data = {"client": "客户甲", "rate": 80.0, "hours": 2.5,
                "neg_zero": -0.0, "nested": {"amount": 200.00}}
        fp = receipt.canonical_fingerprint(data)
        round_tripped = json.loads(json.dumps(
            data, ensure_ascii=False).replace("80.0", "80"))
        self.assertEqual(
            receipt.canonical_fingerprint(round_tripped), fp)
        # Unicode client name verifies end to end.
        s = receipt.load_session(FIXTURES / "codex-session.jsonl")
        env = receipt.receipt_data([s], client_name="客户甲",
                                   rate=80, billable_hours=2.5)
        text = json.dumps(env, ensure_ascii=False, indent=2)
        code, msg = receipt.verify_receipt_data(json.loads(text))
        self.assertEqual(code, 0, msg)

    def test_demo_and_digest_fingerprints(self):
        fps = {self.fp_of(receipt.render_demo(fmt))
               for fmt in ("md", "html", "json", "csv")}
        self.assertEqual(len(fps), 1)
        self.assertNotIn(None, fps)
        from datetime import date
        d = receipt.build_digest([], date(2026, 12, 21),
                                 date(2026, 12, 28))
        self.assertEqual(
            self.fp_of(receipt.render_digest_markdown(d)),
            d["fingerprint"])
        self.assertEqual(
            self.fp_of(receipt.render_digest_html(d)),
            d["fingerprint"])
        code, _ = receipt.verify_receipt_data(
            json.loads(json.dumps(d)))
        self.assertEqual(code, 0)


class Init(unittest.TestCase):
    def run_cli(self, argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        with unittest.mock.patch.dict(os.environ, env or {}):
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                code = receipt.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_init_creates_parseable_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "nested" / "cfg.toml"
            code, out, _ = self.run_cli(
                ("init", "--config", str(cfg)))
            self.assertEqual(code, 0)
            self.assertIn("Next steps", out)
            self.assertIn("prooftab doctor", out)
            self.assertIn("prooftab demo", out)
            text = cfg.read_text(encoding="utf-8")
            # Placeholder prices are commented out, never active,
            # and per-receipt fields are explained, not preset.
            self.assertIn("# [prices]", text)
            self.assertIn("PLACEHOLDERS, not real prices", text)
            self.assertNotIn("\nbillable_hours", text)
            self.assertNotIn("\nreference =", text)
            self.assertNotIn("\ndue_date", text)
            config = receipt.load_config(cfg)
            settings = receipt.resolve_settings(config, "acme")
            self.assertIn("example", settings["client"])
            self.assertEqual(settings["rate"], 80.0)
            self.assertIsNone(receipt.validate_prices(config))
            # profiles + doctor accept the generated config.
            code, out, _ = self.run_cli(
                ("profiles", "--config", str(cfg)))
            self.assertEqual(code, 0)
            self.assertIn("acme:", out)
            # A receipt can be generated with the example profile.
            code, out, _ = self.run_cli(
                ("file", str(FIXTURES / "codex-session.jsonl"),
                 "--config", str(cfg), "--profile", "acme",
                 "--no-git"))
            self.assertEqual(code, 0)
            self.assertIn("Acme Store (example", out)

    def test_init_refuses_overwrite_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cfg.toml"
            original = b"# mine\n[profiles.me]\nclient = \"Me\"\n"
            cfg.write_bytes(original)
            code, _, err = self.run_cli(
                ("init", "--config", str(cfg)))
            self.assertEqual(code, 2)
            self.assertIn("already exists", err)
            self.assertEqual(cfg.read_bytes(), original)
            # A directory at the path is refused too, not crashed on.
            code, _, err = self.run_cli(("init", "--config", tmp))
            self.assertEqual(code, 2)
            self.assertIn("already exists", err)

    def test_init_prefill_and_bad_values_write_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cfg.toml"
            code, _, _ = self.run_cli(
                ("init", "--config", str(cfg),
                 "--client", 'Bob "The Builder" Ltd',
                 "--issuer", "客户甲", "--rate", "95.5"))
            self.assertEqual(code, 0)
            settings = receipt.resolve_settings(
                receipt.load_config(cfg), "acme")
            self.assertEqual(settings["client"],
                             'Bob "The Builder" Ltd')
            self.assertEqual(settings["issuer"], "客户甲")
            self.assertEqual(settings["rate"], 95.5)
            for argv in (("--rate", "-5"), ("--rate", "nan"),
                         ("--client", "  "), ("--issuer", "")):
                bad = Path(tmp) / "bad.toml"
                code, _, _ = self.run_cli(
                    ("init", "--config", str(bad)) + argv)
                self.assertEqual(code, 2, argv)
                self.assertFalse(bad.exists(), argv)

    def test_init_default_path_env_and_help(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "env.toml"
            code, out, _ = self.run_cli(
                ("init",), env={"PROOFTAB_CONFIG": str(cfg)})
            self.assertEqual(code, 0)
            self.assertTrue(cfg.is_file())
            self.assertIn(str(cfg), out)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as cm:
                receipt.main(["--help"])
        self.assertEqual(cm.exception.code, 0)
        self.assertIn("init", out.getvalue())
        self.assertIn("prooftab init", out.getvalue())


class Version(unittest.TestCase):
    def test_version_flag(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as cm:
                receipt.main(["--version"])
        self.assertEqual(cm.exception.code, 0)
        self.assertEqual(out.getvalue().strip(),
                         f"prooftab {receipt.VERSION}")

    def test_version_single_source(self):
        self.assertEqual(receipt.__version__, receipt.VERSION)
        self.assertRegex(receipt.VERSION, r"^\d+\.\d+\.\d+$")
        root = Path(__file__).resolve().parent.parent
        pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
        # Package version is read dynamically from prooftab.VERSION,
        # so pyproject.toml must not hard-code a second copy.
        self.assertIn('attr = "prooftab.VERSION"', pyproject)
        self.assertIsNone(re.search(r'^version\s*=\s*"', pyproject, re.M))
        changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn(f"## [{receipt.VERSION}]", changelog)


if __name__ == "__main__":
    unittest.main()
