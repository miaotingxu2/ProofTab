"""Pre-check: every local image referenced by a README must exist in the repo.

Catches the v0.9.1 failure mode where examples/*.png existed locally but were
never pushed (text-only connector), leaving broken README images on GitHub.
Runs in CI on a clean checkout, so unpushed files fail here first.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
READMES = [ROOT / "README.md", ROOT / "examples" / "README.md"]
IMG = re.compile(r"!\[[^\]]*\]\(([^)\s]+)\)")


class ReadmeImagesTest(unittest.TestCase):
    def test_local_readme_images_exist(self):
        missing = []
        for readme in READMES:
            for ref in IMG.findall(readme.read_text(encoding="utf-8")):
                if ref.startswith(("http://", "https://", "data:")):
                    continue
                if not (readme.parent / ref).is_file():
                    missing.append(f"{readme.relative_to(ROOT)} -> {ref}")
        self.assertEqual(missing, [], "README images missing from repo: " + ", ".join(missing))


if __name__ == "__main__":
    unittest.main()
