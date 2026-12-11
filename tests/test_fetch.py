import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_news  # noqa: E402

QMD = """## Daily Digest Feeds

- https://latent.space/feeds/all.xml
- [Hugging Face](https://huggingface.co/blog/feed.xml)
- https://latent.space/feeds/all.xml
- not a url
"""

RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/" xmlns:content="http://purl.org/rss/1.0/modules/content/">
  <channel>
    <title>Example Feed</title>
    <item>
      <title>Agents ship &amp; scale</title>
      <link>https://example.com/p/agents/</link>
      <pubDate>Thu, 10 Dec 2026 21:51:50 GMT</pubDate>
      <description>&lt;p&gt;Hello &lt;b&gt;world&lt;/b&gt;.&lt;/p&gt;</description>
      <enclosure url="https://example.com/a.mp3" type="audio/mpeg" length="0"/>
      <category>ainews</category>
    </item>
    <item>
      <title>Late night post</title>
      <link>https://example.com/p/late</link>
      <pubDate>Fri, 11 Dec 2026 07:30:00 GMT</pubDate>
    </item>
    <item><title>No link</title></item>
    <item><link>https://example.com/p/no-title</link></item>
  </channel>
</rss>
"""

ATOM = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Atom Feed</title>
  <entry>
    <title>Atom entry</title>
    <link rel="self" href="https://example.com/self"/>
    <link rel="alternate" href="https://example.com/atom-entry"/>
    <updated>2026-12-10T08:00:00Z</updated>
    <summary>Short summary</summary>
  </entry>
</feed>
"""

HTML = b"""<html><head>
<link rel="alternate" type="application/rss+xml" href="/feed.xml">
</head><body>hi</body></html>"""

NOW = datetime(2026, 12, 11, 20, 0, tzinfo=timezone.utc)


class FeedListTests(unittest.TestCase):
    def test_parses_bare_and_markdown_urls_and_dedupes(self):
        entries = fetch_news.parse_feed_list(QMD)
        self.assertEqual(
            [e["feed_url"] for e in entries],
            ["https://latent.space/feeds/all.xml", "https://huggingface.co/blog/feed.xml"],
        )
        self.assertEqual(entries[1]["name"], "Hugging Face")

    def test_ignores_non_http_links(self):
        self.assertEqual(fetch_news.parse_feed_list("- ftp://x.example/feed\n- javascript:alert(1)"), [])


class ParseFeedTests(unittest.TestCase):
    def test_rss_items(self):
        title, items = fetch_news.parse_feed(RSS)
        self.assertEqual(title, "Example Feed")
        self.assertEqual(len(items), 2)  # items without link or title are dropped
        first = items[0]
        self.assertEqual(first["title"], "Agents ship & scale")
        self.assertEqual(first["summary"], "Hello world.")
        self.assertEqual(first["kind"], "podcast")
        self.assertEqual(first["category"], "ainews")
        self.assertEqual(first["published"], datetime(2026, 12, 10, 21, 51, 50, tzinfo=timezone.utc))
        self.assertEqual(items[1]["kind"], "article")

    def test_atom_entry_uses_alternate_link(self):
        title, items = fetch_news.parse_feed(ATOM)
        self.assertEqual(title, "Atom Feed")
        self.assertEqual(items[0]["url"], "https://example.com/atom-entry")
        self.assertEqual(items[0]["published"], datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc))

    def test_invalid_xml_and_wrong_root(self):
        with self.assertRaises(fetch_news.FeedParseError):
            fetch_news.parse_feed(b"<rss><channel>")
        with self.assertRaises(fetch_news.FeedParseError):
            fetch_news.parse_feed(b"<html></html>")

    def test_discover_feed_resolves_relative_link(self):
        self.assertEqual(
            fetch_news.discover_feed(HTML, "https://example.com/blog/"),
            "https://example.com/feed.xml",
        )
        self.assertEqual(fetch_news.discover_feed(b"<html></html>", "https://example.com/"), "")

    def test_plain_text_truncates_on_word_boundary(self):
        text = fetch_news.plain_text("<p>" + "word " * 200 + "</p>", limit=50)
        self.assertTrue(text.endswith("…"))
        self.assertLessEqual(len(text), 51)

    def test_item_id_ignores_scheme_www_query_and_slash(self):
        a = fetch_news.item_id("https://www.example.com/p/x/?utm=1")
        b = fetch_news.item_id("http://example.com/p/x")
        self.assertEqual(a, b)
        self.assertNotEqual(a, fetch_news.item_id("https://example.com/p/y"))


class ThemeTests(unittest.TestCase):
    def test_parse_rules_and_tags(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "themes.yml"
            path.write_text(
                "- name: Agents\n  keywords:\n    - agent\n    - agentic\n\n"
                "- name: Open Source\n  keywords:\n    - open source\n",
                encoding="utf-8",
            )
            rules = fetch_news.parse_theme_rules(path)
        self.assertEqual([r["name"] for r in rules], ["Agents", "Open Source"])
        item = {"title": "Agentic coding", "summary": "An open-source tool"}
        self.assertEqual(fetch_news.tags_for_item(item, rules), ["Agents", "Open Source"])
        # whole words only: "agency" must not match "agent"
        self.assertEqual(fetch_news.tags_for_item({"title": "Agency"}, rules), [])

    def test_repo_themes_file_parses(self):
        rules = fetch_news.parse_theme_rules(ROOT / "_data" / "themes.yml")
        self.assertTrue(rules)
        self.assertTrue(all(r["keywords"] for r in rules))


class MergeTests(unittest.TestCase):
    def _incoming(self, **over):
        base = {
            "id": "a1", "title": "T", "url": "https://example.com/a", "source": "S",
            "source_url": "https://example.com/feed", "published": "2026-12-10T10:00:00+00:00",
            "day": "2026-12-10",
        }
        base.update(over)
        return base

    def test_new_item_added_and_id_keeps_original_day(self):
        merged = fetch_news.merge_days({}, [self._incoming()])
        self.assertEqual(list(merged), ["2026-12-10"])
        again = fetch_news.merge_days(merged, [self._incoming(day="2026-12-11", title="Renamed")])
        self.assertEqual(list(again), ["2026-12-10"])
        self.assertEqual(again["2026-12-10"][0]["title"], "Renamed")
        self.assertEqual(len(again["2026-12-10"]), 1)

    def test_search_index_dedupes(self):
        merged = {
            "2026-12-10": [{"id": "a", "title": "One", "url": "https://e.com/1", "source": "S"}],
            "2026-12-09": [{"id": "a", "title": "Dup", "url": "https://e.com/1", "source": "S"}],
        }
        index = fetch_news.build_search_index(merged, [])
        self.assertEqual([r["id"] for r in index["items"]], ["a"])
        self.assertEqual(index["items"][0]["date"], "2026-12-10")


class RetryTests(unittest.TestCase):
    def test_retryable(self):
        for msg in ("timeout", "connection error: reset", "HTTP 429", "HTTP 503"):
            self.assertTrue(fetch_news.retryable_fetch_error(msg), msg)
        for msg in ("HTTP 404", "HTTP 403", "response too large"):
            self.assertFalse(fetch_news.retryable_fetch_error(msg), msg)

    def test_retries_then_succeeds(self):
        calls, sleeps = [], []

        def flaky(url, timeout):
            calls.append(url)
            if len(calls) < 3:
                raise fetch_news.FetchError("HTTP 503")
            return b"ok"

        data = fetch_news.fetch_bytes_retry(
            "https://e.com", fetch=flaky, sleeper=sleeps.append, random_fn=lambda: 0.0
        )
        self.assertEqual(data, b"ok")
        self.assertEqual(sleeps, [2.0, 4.0])

    def test_404_is_not_retried(self):
        calls = []

        def gone(url, timeout):
            calls.append(url)
            raise fetch_news.FetchError("HTTP 404")

        with self.assertRaises(fetch_news.FetchError) as ctx:
            fetch_news.fetch_bytes_retry("https://e.com", fetch=gone, sleeper=lambda s: None)
        self.assertEqual(len(calls), 1)
        self.assertEqual(str(ctx.exception), "HTTP 404")

    def test_gives_up_after_attempts(self):
        def down(url, timeout):
            raise fetch_news.FetchError("timeout")

        with self.assertRaises(fetch_news.FetchError) as ctx:
            fetch_news.fetch_bytes_retry("https://e.com", attempts=3, fetch=down, sleeper=lambda s: None)
        self.assertIn("after 3 attempts", str(ctx.exception))


class UpdateTests(unittest.TestCase):
    def _fetcher(self, pages):
        def fetch(url, **_kwargs):
            value = pages[url]
            if isinstance(value, Exception):
                raise value
            return value
        return fetch

    def _run(self, tmp, pages, **kwargs):
        data_dir = Path(tmp) / "assets" / "data"
        (Path(tmp) / "_data").mkdir(exist_ok=True)
        (Path(tmp) / "_data" / "themes.yml").write_text(
            "- name: Agents\n  keywords:\n    - agents\n", encoding="utf-8"
        )
        summary = fetch_news.update_dashboard(
            data_dir, "https://list.example/feeds.qmd", fetcher=self._fetcher(pages),
            now=NOW, pause=0, **kwargs,
        )
        return data_dir, summary

    def test_end_to_end_buckets_by_los_angeles_date(self):
        pages = {
            "https://list.example/feeds.qmd": b"- https://a.example/feed.xml\n- https://b.example/atom\n",
            "https://a.example/feed.xml": RSS,
            "https://b.example/atom": ATOM,
        }
        with tempfile.TemporaryDirectory() as tmp:
            data_dir, summary = self._run(tmp, pages)
            self.assertEqual(summary["errors"], 0)
            self.assertEqual(summary["today"], "2026-12-11")
            # 07:30 UTC on Dec 11 is 23:30 PST on Dec 10.
            day = json.loads((data_dir / "days" / "2026-12-10.json").read_text())
            titles = [i["title"] for i in day["items"]]
            self.assertEqual(day["timezone"], "America/Los_Angeles")
            self.assertEqual(titles, ["Late night post", "Agents ship & scale", "Atom entry"])
            self.assertEqual(day["items"][0]["source"], "Example Feed")
            index = json.loads((data_dir / "index.json").read_text())
            self.assertEqual([s["status"] for s in index["sources"]], ["ok", "ok"])
            search = json.loads((data_dir / "search-index.json").read_text())
            self.assertEqual(search["themes"], ["Agents"])
            tagged = {r["title"]: r["themes"] for r in search["items"]}
            self.assertEqual(tagged["Agents ship & scale"], ["Agents"])

    def test_old_items_are_skipped(self):
        pages = {
            "https://list.example/feeds.qmd": b"- https://a.example/feed.xml\n",
            "https://a.example/feed.xml": RSS,
        }
        with tempfile.TemporaryDirectory() as tmp:
            _, summary = self._run(tmp, pages, lookback_days=0)
            self.assertEqual(summary["item_count"], 0)
            self.assertEqual(summary["sources"][0]["status"], "empty")

    def test_failed_source_keeps_stored_items_and_exit_is_clean(self):
        good = {
            "https://list.example/feeds.qmd": b"- https://a.example/feed.xml\n- https://b.example/atom\n",
            "https://a.example/feed.xml": RSS,
            "https://b.example/atom": ATOM,
        }
        bad = dict(good)
        bad["https://b.example/atom"] = fetch_news.FetchError("HTTP 500 after 5 attempts")
        with tempfile.TemporaryDirectory() as tmp:
            data_dir, _ = self._run(tmp, good)
            _, summary = self._run(tmp, bad)
            self.assertEqual(summary["errors"], 1)
            self.assertEqual(summary["sources"][1]["error"], "HTTP 500 after 5 attempts")
            day = json.loads((data_dir / "days" / "2026-12-10.json").read_text())
            self.assertIn("Atom entry", [i["title"] for i in day["items"]])

    def test_html_page_falls_back_to_advertised_feed(self):
        pages = {
            "https://list.example/feeds.qmd": b"- https://a.example/blog/\n",
            "https://a.example/blog/": HTML,
            "https://a.example/feed.xml": RSS,
        }
        with tempfile.TemporaryDirectory() as tmp:
            _, summary = self._run(tmp, pages)
            self.assertEqual(summary["sources"][0]["feed_url"], "https://a.example/feed.xml")
            self.assertEqual(summary["sources"][0]["status"], "ok")

    def test_html_page_without_feed_is_an_error(self):
        pages = {
            "https://list.example/feeds.qmd": b"- https://a.example/page\n",
            "https://a.example/page": b"<html><body>no feed</body></html>",
        }
        with tempfile.TemporaryDirectory() as tmp:
            _, summary = self._run(tmp, pages)
            self.assertEqual(summary["sources"][0]["status"], "error")
            self.assertIn("no RSS/Atom link", summary["sources"][0]["error"])

    def test_unreadable_list_is_fatal_and_leaves_days_alone(self):
        pages = {"https://list.example/feeds.qmd": fetch_news.FetchError("HTTP 404")}
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(fetch_news.FatalFetchError):
                self._run(tmp, pages)
            self.assertFalse((Path(tmp) / "assets").exists())

    def test_empty_list_is_fatal(self):
        pages = {"https://list.example/feeds.qmd": b"## nothing here\n"}
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(fetch_news.FatalFetchError):
                self._run(tmp, pages)


if __name__ == "__main__":
    unittest.main()
