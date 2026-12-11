import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_digest

SAMPLE = """# December 2026 Digest
## :newspaper: :fire: Breaking news
- [First news](https://example.com/a), Dec 1
- [Today's news](https://example.com/b), Dec 10
- [Second today](https://example.com/c), Dec 10
- [Old November](https://example.com/d), Nov 30

## :toolbox: Agentic Engineering Tools
- [Ignore me](https://example.com/x), Dec 10
"""


class DigestTests(unittest.TestCase):
    def test_url(self):
        from datetime import datetime
        self.assertTrue(fetch_digest.digest_url(datetime(2026, 12, 11)).endswith("2026-12-December-digest.qmd"))

    def test_parse(self):
        items = fetch_digest.parse_breaking_news(SAMPLE, 2026, 12)
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0]["title"], "First news")
        self.assertEqual(items[0]["date"], "2026-12-01")
        self.assertEqual(items[1]["date"], "2026-12-10")
        self.assertEqual(items[1]["source"], "Book of AI")
        self.assertTrue(items[0]["id"])

    def test_missing_section(self):
        import fetch_news
        with self.assertRaises(fetch_news.FeedParseError):
            fetch_digest.parse_breaking_news("# No breaking news\n", 2026, 12)

    def test_real_month_file(self):
        path = Path(__file__).resolve().parents[2] / "source" / "digest" / "2026-12-December-digest.qmd"
        if not path.exists():
            self.skipTest("source repo not checked out")
        items = fetch_digest.parse_breaking_news(path.read_text(encoding="utf-8"), 2026, 12)
        self.assertGreater(len(items), 10)
        self.assertIn("2026-12-10", {i["date"] for i in items})


if __name__ == "__main__":
    unittest.main()
