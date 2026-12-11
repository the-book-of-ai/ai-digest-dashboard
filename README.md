# AI News Digest

A static dashboard of AI news, grouped by day (America/Los_Angeles). Built with
Jekyll and Minimal Mistakes, published on GitHub Pages. It follows the design of
[youtube-feed-dashboard-ai](https://github.com/the-book-of-ai/youtube-feed-dashboard-ai).

## How it works

1. `.github/workflows/update-dashboard.yml` runs every hour (and on push to `main`).
2. `scripts/fetch_news.py` downloads the feed list,
   [`digest/_ai-digest-feed.qmd`](https://github.com/the-book-of-ai/source/blob/main/digest/_ai-digest-feed.qmd)
   in the `source` repo. Every `http(s)` URL in it is a feed source.
3. Each source is read as RSS or Atom. If a URL is an HTML page, the script follows
   its `<link rel="alternate">` feed. Items from the last 7 days are kept.
4. Items are written to `assets/data/days/YYYY-MM-DD.json`, plus `index.json` and
   `search-index.json`. New data is committed back to `main`, then Jekyll builds and deploys.

A feed that fails is logged and skipped. Its stored items stay. The run only fails when
the feed list itself cannot be read.

## Add a source

Add a line to `digest/_ai-digest-feed.qmd` in the `source` repo:

    - https://example.com/feed.xml

Themes used for filtering live in `_data/themes.yml`.

## Test

    python3 -m unittest discover -s tests -v
    bash tests/test_publish_feed_data.sh

Run the fetcher locally against a local list:

    python3 scripts/fetch_news.py --source-url file:///path/to/_ai-digest-feed.qmd
