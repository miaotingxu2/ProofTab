import contextlib
import io
import re
import sys
import tempfile
import unittest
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
