#!/usr/bin/env python3
"""Fetch AI news RSS/Atom feeds and write per-day JSON for the dashboard.

The feed list is read at run time from the Quarto source
https://raw.githubusercontent.com/the-book-of-ai/source/main/digest/_ai-digest-feed.qmd
Every http(s) URL in that file is a source: a bare URL in a list item, or a
Markdown link. Each URL should be an RSS or Atom feed. If a URL returns an
HTML page that advertises a feed with <link rel="alternate">, that feed is
used instead.

Items are grouped by the calendar date in America/Los_Angeles, deduped by a
hash of the article URL, and merged into assets/data/days/YYYY-MM-DD.json.
Only items published within the last LOOKBACK_DAYS are added, so a feed with
years of history does not flood the first run. Items already stored are kept.

Transient failures (timeouts, connection errors, 408/425/429/5xx) are retried
with exponential backoff and jitter. A source that still fails is logged and
skipped, its stored items stay in place, and the process exits 0 so the
workflow can publish the sources that worked. Only an unreadable feed list is
fatal, and that path does not touch stored days.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import http.client
import json
import random
import re
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

SOURCE_URL = (
    "https://raw.githubusercontent.com/the-book-of-ai/source/main/"
    "digest/_ai-digest-feed.qmd"
)
SOURCE_VIEW_URL = (
    "https://github.com/the-book-of-ai/source/blob/main/digest/_ai-digest-feed.qmd"
)
TIMEZONE = "America/Los_Angeles"
LA = ZoneInfo(TIMEZONE)
USER_AGENT = (
    "Mozilla/5.0 (compatible; AIDigestDashboard/1.0; "
    "+https://github.com/the-book-of-ai/ai-digest-dashboard)"
)

# Only items published within this many days are added to the stored days.
LOOKBACK_DAYS = 7
SUMMARY_LIMIT = 400

# Retry policy for HTTP fetches. After failed try n (0-based) the wait is
# min(FEED_RETRY_BASE_DELAY * 2**n, FEED_RETRY_MAX_DELAY) plus up to
# FEED_RETRY_JITTER seconds. Defaults: 5 tries, waits of 2s, 4s, 8s, 8s.
FEED_FETCH_ATTEMPTS = 5
FEED_FETCH_TIMEOUT = 8.0
FEED_RETRY_BASE_DELAY = 2.0
FEED_RETRY_MAX_DELAY = 8.0
FEED_RETRY_JITTER = 0.5
_RETRYABLE_HTTP_STATUSES = frozenset({408, 425, 429})

ATOM = "http://www.w3.org/2005/Atom"
MEDIA = "http://search.yahoo.com/mrss/"
CONTENT = "http://purl.org/rss/1.0/modules/content/"
ITEM_FIELDS = ("id", "title", "url", "source", "source_url", "published")
_URL = re.compile(r"https?://[^\s<>()\[\]\"']+")
_MARKDOWN_LINK = re.compile(r"\[([^\]\n]*)\]\((https?://[^)\s]+)\)")


class FetchError(Exception):
    """A single HTTP fetch failed."""


class FeedParseError(Exception):
    """A feed body was not usable RSS or Atom XML."""


class FatalFetchError(Exception):
    """The feed list could not be read. Stored days are left untouched."""


def parse_datetime(value: str) -> datetime:
    """Parse an RFC 822 (RSS) or ISO 8601 (Atom) date to an aware datetime."""
    text = (value or "").strip()
    if not text:
        raise ValueError("empty date")
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        parsed = None
    if parsed is None:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def la_date_of(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(LA).date().isoformat()


def https_url(url: str) -> str:
    text = (url or "").strip()
    if text.startswith("//"):
        text = "https:" + text
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return text


def item_id(url: str) -> str:
    """Stable id from the article URL: scheme, www, query, fragment, slash ignored."""
    parsed = urllib.parse.urlparse(url.strip())
    host = parsed.netloc.lower().removeprefix("www.")
    path = parsed.path.rstrip("/")
    return hashlib.sha1(f"{host}{path}".encode("utf-8")).hexdigest()[:16]


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def plain_text(value: str, limit: int = SUMMARY_LIMIT) -> str:
    """Strip tags and collapse whitespace; cut at a word boundary with an ellipsis."""
    extractor = _TextExtractor()
    try:
        extractor.feed(value or "")
        extractor.close()
        text = "".join(extractor.parts)
    except Exception:
        text = re.sub(r"<[^>]+>", " ", value or "")
    text = " ".join(html.unescape(text).split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:.-")
    return cut + "…"


# --- feed list -------------------------------------------------------------


def parse_feed_list(text: str) -> list[dict]:
    """Return [{"name", "feed_url"}] from the Quarto file, in order, deduped."""
    found: list[dict] = []
    seen: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "<!--")):
            continue
        links = _MARKDOWN_LINK.findall(stripped)
        if links:
            candidates = [(name.strip(), url) for name, url in links]
        else:
            candidates = [("", url) for url in _URL.findall(stripped)]
        for name, url in candidates:
            url = https_url(url.rstrip(".,;"))
            if url and url not in seen:
                seen.add(url)
                found.append({"name": name, "feed_url": url})
    return found


# --- feed parsing ----------------------------------------------------------


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _child_text(node: ET.Element, *names: str) -> str:
    for child in node:
        text = (child.text or "").strip()
        if _local(child.tag) in names and text:
            return text
    return ""


def _atom_link(entry: ET.Element) -> str:
    fallback = ""
    for child in entry:
        if _local(child.tag) != "link":
            continue
        href = child.attrib.get("href", "").strip()
        rel = child.attrib.get("rel", "alternate")
        if rel == "alternate" and href:
            return href
        fallback = fallback or href
    return fallback


def _image(node: ET.Element) -> str:
    for child in node.iter():
        tag = _local(child.tag)
        if tag in {"thumbnail", "content"} and child.tag.startswith("{" + MEDIA):
            url = https_url(child.attrib.get("url", ""))
            if url and (tag == "thumbnail" or child.attrib.get("medium") == "image"):
                return url
        if tag == "enclosure" and child.attrib.get("type", "").startswith("image/"):
            url = https_url(child.attrib.get("url", ""))
            if url:
                return url
    return ""


def parse_feed(body: bytes) -> tuple[str, list[dict]]:
    """Parse RSS 2.0 or Atom. Returns (feed title, items).

    Each item: title, url, published (aware datetime), summary, image, kind,
    category. Items without a link or title are dropped.
    """
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise FeedParseError(f"invalid XML: {exc}") from exc

    kind_root = _local(root.tag)
    if kind_root == "rss" or kind_root == "RDF":
        channel = next((c for c in root if _local(c.tag) == "channel"), root)
        feed_title = _child_text(channel, "title")
        raw_items = [n for n in root.iter() if _local(n.tag) == "item"]
    elif kind_root == "feed":
        feed_title = _child_text(root, "title")
        raw_items = [n for n in root if _local(n.tag) == "entry"]
    else:
        raise FeedParseError(f"not an RSS or Atom feed (root <{kind_root}>)")

    items: list[dict] = []
    for node in raw_items:
        title = " ".join(_child_text(node, "title").split())
        url = https_url(_atom_link(node) if kind_root == "feed" else _child_text(node, "link"))
        if not title or not url:
            continue
        date_text = _child_text(node, "pubDate", "published", "updated", "date")
        try:
            published = parse_datetime(date_text)
        except ValueError:
            published = None
        summary = _child_text(node, "description", "summary") or _child_text(node, "encoded", "content")
        is_podcast = any(
            _local(c.tag) == "enclosure" and c.attrib.get("type", "").startswith(("audio/", "video/"))
            for c in node
        )
        items.append(
            {
                "title": title,
                "url": url,
                "published": published,
                "summary": plain_text(summary),
                "image": _image(node),
                "kind": "podcast" if is_podcast else "article",
                "category": _child_text(node, "category"),
            }
        )
    return feed_title, items


class _FeedLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.feeds: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag != "link":
            return
        attr = {key: (value or "") for key, value in attrs}
        kind = attr.get("type", "").lower()
        if "alternate" in attr.get("rel", "").lower().split() and kind in {
            "application/rss+xml",
            "application/atom+xml",
        }:
            href = attr.get("href", "").strip()
            if href:
                self.feeds.append(href)


def discover_feed(page: bytes, base_url: str) -> str:
    """Return the first advertised feed URL on an HTML page, or ''."""
    parser = _FeedLinkParser()
    try:
        parser.feed(page.decode("utf-8", errors="replace"))
    except Exception:
        return ""
    for href in parser.feeds:
        url = https_url(urllib.parse.urljoin(base_url, href))
        if url:
            return url
    return ""


# --- storage ---------------------------------------------------------------


def normalize_item(item: dict) -> dict | None:
    url = str(item.get("url") or "").strip()
    identifier = str(item.get("id") or "").strip() or (item_id(url) if url else "")
    if not identifier or not url:
        return None
    normalized = {
        "id": identifier,
        "title": str(item.get("title") or "(untitled)"),
        "url": url,
        "source": str(item.get("source") or ""),
        "source_url": str(item.get("source_url") or ""),
        "published": str(item.get("published") or ""),
    }
    for field in ("summary", "image", "kind", "category"):
        value = " ".join(str(item.get(field) or "").split())
        if value:
            normalized[field] = value
    return normalized


def load_days(data_dir: Path) -> dict[str, list[dict]]:
    days_dir = data_dir / "days"
    loaded: dict[str, list[dict]] = {}
    if not days_dir.is_dir():
        return loaded
    for path in sorted(days_dir.glob("*.json")):
        try:
            datetime.strptime(path.stem, "%Y-%m-%d")
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        raw = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(raw, list):
            continue
        items = [n for n in (normalize_item(i) for i in raw if isinstance(i, dict)) if n]
        loaded[path.stem] = items
    return loaded


def merge_days(existing: dict[str, list[dict]], incoming: list[dict]) -> dict[str, list[dict]]:
    """Add new items. An id already stored stays on its original day."""
    merged = {day: [dict(i) for i in items] for day, items in existing.items()}
    located = {i["id"]: day for day, items in merged.items() for i in items}
    for item in incoming:
        day = item["day"]
        stored = normalize_item(item)
        if stored is None:
            continue
        previous = located.get(stored["id"])
        if previous:
            for index, old in enumerate(merged[previous]):
                if old["id"] == stored["id"]:
                    updated = dict(old)
                    for field in ("title", "url", "source", "source_url", "summary", "image", "kind", "category"):
                        if stored.get(field):
                            updated[field] = stored[field]
                    merged[previous][index] = updated
                    break
            continue
        merged.setdefault(day, []).append(stored)
        located[stored["id"]] = day
    return merged


def published_sort_key(item: dict) -> tuple:
    try:
        moment = parse_datetime(item.get("published") or "")
    except ValueError:
        moment = datetime.min.replace(tzinfo=timezone.utc)
    return (moment, item.get("id") or "")


def write_json(path: Path, payload: dict) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return False
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)
    return True


# --- themes and search index -----------------------------------------------


def parse_theme_rules(path: Path) -> list[dict]:
    """Read simple name/keywords theme rules from _data/themes.yml."""
    if not path.exists():
        return []
    rules: list[dict] = []
    current: dict | None = None
    in_keywords = False
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("- name:"):
            if current:
                rules.append(current)
            current = {"name": line.split(":", 1)[1].strip().strip("\"'"), "keywords": []}
            in_keywords = False
        elif line.startswith("keywords:"):
            in_keywords = True
        elif in_keywords and line.startswith("- ") and current is not None:
            keyword = line[2:].strip().strip("\"'")
            if keyword:
                current["keywords"].append(keyword)
    if current:
        rules.append(current)
    return rules


def _words(value: str) -> str:
    return " " + re.sub(r"[^a-z0-9]+", " ", str(value).lower()).strip() + " "


def tags_for_item(item: dict, theme_rules: list[dict]) -> list[str]:
    text = _words(f"{item.get('title') or ''} {item.get('summary') or ''} {item.get('category') or ''}")
    tags = []
    for rule in theme_rules:
        for keyword in rule["keywords"]:
            normalized = _words(keyword)
            if normalized.strip() and normalized in text:
                tags.append(rule["name"])
                break
    return tags


def build_search_index(merged: dict[str, list[dict]], theme_rules: list[dict] | None = None) -> dict:
    theme_rules = theme_rules or []
    records: dict[str, dict] = {}
    for date in sorted(merged, reverse=True):
        for item in merged[date]:
            if item["id"] in records:
                continue
            records[item["id"]] = {
                "id": item["id"],
                "title": item["title"],
                "source": item.get("source", ""),
                "date": date,
                "url": item["url"],
                "summary": item.get("summary", ""),
                "kind": item.get("kind", "article"),
                "themes": tags_for_item(item, theme_rules),
            }
    items = sorted(records.values(), key=lambda r: (r["date"], r["title"]), reverse=True)
    return {"generated_at": "", "themes": [r["name"] for r in theme_rules], "items": items}


# --- HTTP ------------------------------------------------------------------


def _http_status(message: str) -> int | None:
    parts = message.split()
    if len(parts) < 2 or parts[0] != "HTTP":
        return None
    try:
        return int(parts[1])
    except ValueError:
        return None


def retryable_fetch_error(message: str, url: str = "") -> bool:
    """True for timeouts, connection errors, 408/425/429 and 5xx. A 404 is final."""
    if message == "timeout" or message.startswith("connection error"):
        return True
    status = _http_status(message)
    if status is None:
        return False
    return status in _RETRYABLE_HTTP_STATUSES or 500 <= status <= 599


def retry_delay(failed_attempt: int, random_fn=None) -> float:
    if failed_attempt < 0:
        raise ValueError("failed_attempt must be >= 0")
    if random_fn is None:
        random_fn = random.random
    delay = min(FEED_RETRY_BASE_DELAY * (2 ** failed_attempt), FEED_RETRY_MAX_DELAY)
    if FEED_RETRY_JITTER:
        delay += FEED_RETRY_JITTER * float(random_fn())
    return delay


def failure_message(exc: Exception) -> str:
    if isinstance(exc, (FetchError, FeedParseError)):
        return str(exc)
    return f"unexpected error: {type(exc).__name__}: {exc}"


def fetch_bytes(url: str, timeout: float = 20.0) -> bytes:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, text/html;q=0.8, */*;q=0.5",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read(5_000_001)
    except urllib.error.HTTPError as exc:
        raise FetchError(f"HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise FetchError(f"connection error: {getattr(exc, 'reason', exc)}") from exc
    except TimeoutError as exc:
        raise FetchError("timeout") from exc
    except (ConnectionError, http.client.HTTPException) as exc:
        raise FetchError(f"connection error: {exc}") from exc
    if len(data) > 5_000_000:
        raise FetchError("response too large")
    if data[:2] == b"\x1f\x8b":
        import gzip

        try:
            data = gzip.decompress(data)
        except OSError as exc:
            raise FetchError("could not decompress response") from exc
    return data


def fetch_bytes_retry(
    url: str,
    attempts: int | None = None,
    timeout: float | None = None,
    *,
    sleeper=None,
    fetch=None,
    random_fn=None,
) -> bytes:
    """Fetch ``url``, retrying transient failures with exponential backoff."""
    attempts = FEED_FETCH_ATTEMPTS if attempts is None else attempts
    timeout = FEED_FETCH_TIMEOUT if timeout is None else timeout
    sleeper = sleeper or time.sleep
    fetch = fetch or fetch_bytes
    random_fn = random_fn or random.random
    if attempts < 1:
        raise ValueError("attempts must be at least 1")

    last = "fetch failed"
    tries = 0
    while tries < attempts:
        tries += 1
        try:
            return fetch(url, timeout=timeout)
        except FetchError as exc:
            last = str(exc)
            if tries >= attempts or not retryable_fetch_error(last, url):
                break
            delay = retry_delay(tries - 1, random_fn=random_fn)
            print(
                f"retrying fetch after {last} "
                f"(failed attempt {tries} of {attempts}, waiting {delay:.1f}s): {url}",
                file=sys.stderr,
            )
            sleeper(delay)
    if tries > 1 and retryable_fetch_error(last, url):
        raise FetchError(f"{last} after {tries} attempts")
    raise FetchError(last)


def read_feed(url: str, fetcher) -> tuple[str, str, list[dict]]:
    """Fetch and parse one source. Returns (resolved feed url, title, items).

    If the body is HTML that advertises a feed, that feed is fetched instead.
    """
    body = fetcher(url)
    try:
        title, items = parse_feed(body)
        return url, title, items
    except FeedParseError as first:
        discovered = discover_feed(body, url)
        if not discovered or discovered == url:
            raise FeedParseError(f"{first}; no RSS/Atom link found on the page") from first
    body = fetcher(discovered)
    title, items = parse_feed(body)
    return discovered, title, items


def source_name(entry: dict, feed_title: str) -> str:
    if entry.get("name"):
        return entry["name"]
    if feed_title:
        return " ".join(feed_title.split())
    return urllib.parse.urlparse(entry["feed_url"]).netloc.removeprefix("www.")


# --- main flow -------------------------------------------------------------


def update_dashboard(
    data_dir: Path,
    source_url: str = SOURCE_URL,
    *,
    fetcher=fetch_bytes_retry,
    now: datetime | None = None,
    pause: float = 0.25,
    lookback_days: int = LOOKBACK_DAYS,
) -> dict:
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    cutoff = moment - timedelta(days=lookback_days)

    try:
        listing = fetcher(source_url).decode("utf-8", errors="replace")
    except FetchError as exc:
        raise FatalFetchError(f"Could not download the feed list: {exc}") from exc
    entries = parse_feed_list(listing)
    if not entries:
        raise FatalFetchError(f"No feed URLs found in the feed list ({source_url}).")

    incoming: list[dict] = []
    reports: list[dict] = []
    seen_ids: set[str] = set()
    for index, entry in enumerate(entries):
        if pause and index:
            time.sleep(pause)
        report = {
            "name": entry["name"] or urllib.parse.urlparse(entry["feed_url"]).netloc,
            "feed_url": entry["feed_url"],
            "feed_title": None,
            "status": "error",
            "items": 0,
            "error": None,
        }
        records: list[dict] = []
        try:
            resolved, feed_title, items = read_feed(entry["feed_url"], fetcher)
            name = source_name(entry, feed_title)
            report.update(name=name, feed_url=resolved, feed_title=feed_title or None)
            for item in items:
                published = item["published"] or moment
                if published < cutoff or published > moment + timedelta(days=1):
                    continue
                identifier = item_id(item["url"])
                if identifier in seen_ids:
                    continue
                records.append(
                    {
                        "id": identifier,
                        "title": item["title"],
                        "url": item["url"],
                        "source": name,
                        "source_url": resolved,
                        "published": published.astimezone(timezone.utc).isoformat(timespec="seconds"),
                        "summary": item["summary"],
                        "image": item["image"],
                        "kind": item["kind"],
                        "category": item["category"],
                        "day": la_date_of(published),
                    }
                )
            report["items"] = len(records)
            report["status"] = "ok" if records else "empty"
        except Exception as exc:
            report.update(status="error", items=0, feed_title=None, error=failure_message(exc))
            reports.append(report)
            print(f"{report['name']}: error ({report['error']})", file=sys.stderr)
            if not isinstance(exc, (FetchError, FeedParseError)):
                traceback.print_exc()
            continue
        for record in records:
            seen_ids.add(record["id"])
            incoming.append(record)
        reports.append(report)
        print(f"{report['name']}: {report['status']} ({report['items']} items)")

    merged = merge_days(load_days(data_dir), incoming)
    days_written = []
    item_count = 0
    for day in sorted(merged):
        items = sorted(merged[day], key=published_sort_key, reverse=True)
        item_count += len(items)
        if write_json(data_dir / "days" / f"{day}.json", {"date": day, "timezone": TIMEZONE, "items": items}):
            days_written.append(day)
    day_names = sorted(merged, reverse=True)
    today = la_date_of(moment)
    index_payload = {
        "timezone": TIMEZONE,
        "generated_at": moment.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "today": today,
        "source": source_url,
        "sources": reports,
        "days": day_names,
    }
    write_json(data_dir / "index.json", index_payload)
    theme_rules = parse_theme_rules(data_dir.resolve().parents[1] / "_data" / "themes.yml")
    search_index = build_search_index(merged, theme_rules)
    search_index["generated_at"] = index_payload["generated_at"]
    write_json(data_dir / "search-index.json", search_index)
    return {
        "sources": reports,
        "days": day_names,
        "days_written": days_written,
        "item_count": item_count,
        "today": today,
        "today_count": len(merged.get(today, [])),
        "errors": sum(1 for r in reports if r["status"] == "error"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default="assets/data", help="Directory for index.json and days/")
    parser.add_argument("--source-url", default=SOURCE_URL, help="Feed list URL (raw Quarto file)")
    parser.add_argument("--lookback-days", type=int, default=LOOKBACK_DAYS, help="Ignore items older than this")
    args = parser.parse_args(argv)
    try:
        summary = update_dashboard(Path(args.data_dir), args.source_url, lookback_days=args.lookback_days)
    except FatalFetchError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(
        f"today {summary['today']}: {summary['today_count']} items; "
        f"{summary['item_count']} stored across {len(summary['days'])} days; "
        f"{summary['errors']} feed errors"
    )
    failed = [s for s in summary["sources"] if s["status"] == "error"]
    if failed:
        print("Failed sources (stored items kept; other sources still saved):", file=sys.stderr)
        for source in failed:
            print(f"  - {source['name']}: {source['error']}", file=sys.stderr)
    # Exit 0 even when every feed failed: stored days are still valid and
    # index.json records which sources failed.
    return 0


if __name__ == "__main__":
    sys.exit(main())
