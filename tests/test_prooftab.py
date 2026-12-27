import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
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
            self.assertEqual(data[0]["cost"]["total"], 0.175)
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
        # The only run-dependent content is the Generated timestamp.
        return re.sub(r"Generated:?[ ]\d{4}-\d{2}-\d{2} \d{2}:\d{2}",
                      "Generated <time>", text)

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
