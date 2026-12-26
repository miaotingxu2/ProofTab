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


if __name__ == "__main__":
    unittest.main()
