#!/usr/bin/env python3
"""Parse the breaking-news section of the Book of AI monthly digest.

Downloads digest/YYYY-MM-MonthName-digest.qmd from the source repo and turns
its "## Breaking news" list into assets/data/digest/YYYY-MM.json and
assets/data/digest/latest.json.
"""
import argparse
import calendar
import hashlib
import json
import re
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import fetch_news  # noqa: E402

TIMEZONE = "America/Los_Angeles"
RAW_BASE = "https://raw.githubusercontent.com/the-book-of-ai/source/main/digest/"
ITEM_RE = re.compile(r"^-\s*\[([^\]]+)\]\(([^)]+)\),\s*([A-Za-z]{3})\s+(\d{1,2})\s*$")


def month_name(number):
    return calendar.month_name[number]


def digest_url(moment):
    return RAW_BASE + f"{moment:%Y-%m}-{month_name(moment.month)}-digest.qmd"


def parse_breaking_news(text, year, month):
    section = None
    for line in text.splitlines():
        if line.startswith("## "):
            if section is not None:
                break
            if "breaking news" in line.lower():
                section = []
            continue
        if section is not None:
            section.append(line)
    if section is None:
        raise fetch_news.FeedParseError("No '## Breaking news' section found in the digest.")
    items = []
    for line in section:
        match = ITEM_RE.match(line.strip())
        if not match:
            continue
        title, url, month_abbr, day = match.groups()
        if list(calendar.month_abbr).index(month_abbr) != month:
            continue
        date = datetime(year, month, int(day)).date().isoformat()
        items.append(
            {
                "id": fetch_news.item_id(url),
                "title": title.strip(),
                "url": url.strip(),
                "date": date,
                "published": datetime(year, month, int(day), 12, tzinfo=timezone.utc).isoformat(timespec="seconds"),
                "source": "Book of AI",
                "summary": "",
                "kind": "breaking",
            }
        )
    return items


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default="assets/data", help="assets/data directory")
    parser.add_argument("--digest-url", help="Override monthly digest URL")
    parser.add_argument("--today", help="YYYY-MM-DD for which digest to fetch (defaults to LA today)")
    args = parser.parse_args(argv)
    moment = datetime.now(ZoneInfo(TIMEZONE)) if not args.today else datetime.strptime(args.today, "%Y-%m-%d")
    url = args.digest_url or digest_url(moment)
    try:
        text = fetch_news.fetch_bytes_retry(url).decode("utf-8", errors="replace")
        items = parse_breaking_news(text, moment.year, moment.month)
    except Exception as exc:
        print(f"warning: could not update breaking news from {url}: {exc}", file=sys.stderr)
        return 0
    out_dir = Path(args.data_dir) / "digest"
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "year": moment.year,
        "month": moment.month,
        "source": url,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "items": items,
        "days": sorted({i["date"] for i in items}, reverse=True),
    }
    for path in (out_dir / f"{moment:%Y-%m}.json", out_dir / "latest.json"):
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"breaking news: {len(items)} items across {len(payload['days'])} days from {url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
