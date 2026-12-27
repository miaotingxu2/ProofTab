import contextlib
import io
import re
import sys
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
