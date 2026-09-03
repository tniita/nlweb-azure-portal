#!/usr/bin/env python3
"""Export Microsoft Learn documentation as Schema.org JSON for NLWeb.

Walks a docset's toc.json, fetches each article, and emits one line per article as
``<url>\\t<schema.org JSON>`` — the tab-separated format accepted by NLWeb's
``data_loading.db_load``.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

LEARN = "https://learn.microsoft.com"
USER_AGENT = "nlweb-azure-docs-ingest/1.0"
MAX_DESCRIPTION_CHARS = 900

TAG_RE = re.compile(r"<[^>]+>")
# Learn renders a "In this article" nav as the first h2; it carries no topical meaning.
NOISE_HEADINGS = {"この記事の内容", "In this article", "次のステップ", "Next steps"}

# The emitted prose is part of the embedded text, so it has to be written in the
# language of the docset being ingested rather than hardcoded to one locale.
LOCALIZATION = {
    "ja": {
        "sections": "取り上げている内容: {sections}。",
        "separator": "、",
        "collection": "{docset} のドキュメント (Microsoft Learn)",
    },
    "en": {
        "sections": "Covers: {sections}.",
        "separator": ", ",
        "collection": "{docset} documentation (Microsoft Learn)",
    },
}


def localization(locale: str) -> dict[str, str]:
    return LOCALIZATION.get(locale.split("-")[0].lower(), LOCALIZATION["en"])


def collection_name(docset: str, locale: str) -> str:
    """``azure/azure-portal`` -> ``Azure Portal``, wrapped in the locale's phrasing."""
    leaf = docset.rstrip("/").rsplit("/", 1)[-1]
    title = " ".join(word.capitalize() if word.islower() else word for word in leaf.split("-"))
    return localization(locale)["collection"].format(docset=title or docset)


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read().decode("utf-8", "replace")


def strip_tags(text: str) -> str:
    return html.unescape(TAG_RE.sub("", text)).strip()


def meta(page: str, name: str) -> str | None:
    match = re.search(rf'<meta[^>]*name="{name}"[^>]*content="([^"]*)"', page)
    return html.unescape(match.group(1)).strip() if match else None


def collect_toc_entries(items: list[dict], out: list[tuple[str, str]]) -> list[tuple[str, str]]:
    for item in items:
        href = item.get("href")
        if href:
            out.append((item.get("toc_title") or "", href))
        collect_toc_entries(item.get("children", []), out)
    return out


def absolute_url(href: str, locale: str, docset: str) -> str | None:
    href = href.split("?")[0].split("#")[0]
    if not href or href in ("./", "index"):
        return None
    if href.startswith("http"):
        return href
    if href.startswith("/"):
        return f"{LEARN}/{locale}{href}"
    return f"{LEARN}/{locale}/{docset}/{href.lstrip('./')}"


def article_to_schema(url: str, toc_title: str, locale: str, collection: str) -> dict | None:
    try:
        page = fetch(url)
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
        print(f"  skip {url}: {exc}")
        return None

    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
    title = strip_tags(h1.group(1)) if h1 else toc_title
    if not title:
        return None

    sections = [
        s for s in (strip_tags(h) for h in re.findall(r"<h2[^>]*>(.*?)</h2>", page, re.S))
        if s and s not in NOISE_HEADINGS
    ]

    strings = localization(locale)
    description = meta(page, "description") or ""
    if sections:
        joined = strings["separator"].join(sections)
        description = f"{description} {strings['sections'].format(sections=joined)}"

    item = {
        "@context": "https://schema.org",
        "@type": "TechArticle",
        "@id": url,
        "url": url,
        "name": title,
        "headline": title,
        "description": description[:MAX_DESCRIPTION_CHARS],
        "inLanguage": locale,
        "isPartOf": collection,
        "publisher": "Microsoft Learn",
    }
    if sections:
        item["articleSection"] = sections
    date = meta(page, "ms.date")
    if date:
        item["dateModified"] = date[:10]
    topic = meta(page, "ms.topic")
    if topic:
        item["genre"] = topic
    return item


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docset", default="azure/azure-portal", help="Docset path under the locale")
    parser.add_argument("--locale", default="ja-jp")
    parser.add_argument("--output", default="azure_portal_docs.txt")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--collection", help="isPartOf label (default: derived from the docset and locale)")
    args = parser.parse_args()

    collection = args.collection or collection_name(args.docset, args.locale)

    toc_url = f"{LEARN}/{args.locale}/{args.docset}/toc.json"
    print(f"Reading TOC: {toc_url}")
    toc = json.loads(fetch(toc_url))

    entries = collect_toc_entries(toc.get("items", []), [])
    targets: dict[str, str] = {}
    for toc_title, href in entries:
        url = absolute_url(href, args.locale, args.docset)
        if url:
            targets.setdefault(url, toc_title)
    print(f"Found {len(targets)} articles")

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        items = list(pool.map(
            lambda kv: article_to_schema(kv[0], kv[1], args.locale, collection), targets.items()
        ))

    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    written = 0
    with open(args.output, "w", encoding="utf-8") as handle:
        for item in items:
            if item is None:
                continue
            handle.write(f"{item['url']}\t{json.dumps(item, ensure_ascii=False)}\n")
            written += 1

    print(f"Wrote {written} articles to {args.output}")


if __name__ == "__main__":
    main()
