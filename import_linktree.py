#!/usr/bin/env python3
"""
One-Click Linktree Importer for shorts-bio-links.

Fetches a public Linktree page, extracts all active product links (preserving emojis),
downloads thumbnails locally into ./images/item_01.jpg .. ./images/item_19.jpg,
writes newest-first products.json, and auto-deploys via Git to Cloudflare Pages.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup

PROJECT_DIR = Path(__file__).resolve().parent
PRODUCTS_FILE = PROJECT_DIR / "products.json"
IMAGES_DIR = PROJECT_DIR / "images"
SITE_URL = "https://shorts-bio-links.pages.dev"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

SOCIAL_DOMAINS = {
    "instagram.com",
    "youtube.com",
    "youtu.be",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "facebook.com",
    "fb.com",
    "pinterest.com",
    "snapchat.com",
    "threads.net",
    "linkedin.com",
    "discord.gg",
    "discord.com",
    "twitch.tv",
    "linktr.ee",
    "linktree.com",
}

AMAZON_HINTS = ("amazon.", "amzn.to", "amzn.eu", "a.co", "link.amazon")

# Matches leading "#19", "19.", "19 -", "#01:" etc., or embedded "#19"
LEADING_NUM_RE = re.compile(r"^\s*#?(\d{1,4})(?:\s*[-:.)|]+\s*|\s+)(.+)$")
EMBEDDED_NUM_RE = re.compile(r"(?:^|\s)#(\d{1,4})(?:\b|\s)")


def normalize_linktree_url(raw: str) -> str:
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Linktree URL cannot be empty.")
    if not cleaned.startswith(("http://", "https://")):
        if cleaned.startswith("linktr.ee/"):
            cleaned = f"https://{cleaned}"
        else:
            cleaned = f"https://linktr.ee/{cleaned.lstrip('@/')}"
    parsed = urllib.parse.urlparse(cleaned)
    if not parsed.netloc:
        raise ValueError(f"Invalid URL: {raw}")
    return cleaned


def is_social_or_non_product_url(url: str) -> bool:
    if not url or not url.startswith(("http://", "https://")):
        return True
    host = urllib.parse.urlparse(url).netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    return any(host == d or host.endswith(f".{d}") for d in SOCIAL_DOMAINS)


def is_amazon_url(url: str) -> bool:
    lower = url.lower()
    return any(hint in lower for hint in AMAZON_HINTS)


def parse_number_and_title(raw_title: str) -> tuple[int | None, str]:
    """
    Extract product number and clean title while preserving emojis.
    Example: '#19 Silvervine Fish Cat Kicker Toy 🐟' -> (19, 'Silvervine Fish Cat Kicker Toy 🐟')
    """
    text = " ".join(raw_title.strip().split())
    if not text:
        return None, ""

    m = LEADING_NUM_RE.match(text)
    if m:
        num = int(m.group(1))
        title = m.group(2).strip()
        return num, title or text

    m2 = EMBEDDED_NUM_RE.search(text)
    if m2:
        num = int(m2.group(1))
        # Remove only the matched "#19" token cleanly
        cleaned = (text[: m2.start()] + " " + text[m2.end() :]).strip()
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -:|")
        return num, cleaned or text

    return None, text


def extract_links_from_next_data(soup: BeautifulSoup) -> list[dict[str, Any]]:
    script = soup.find("script", id="__NEXT_DATA__")
    if not script or not script.string:
        return []

    try:
        payload = json.loads(script.string)
    except json.JSONDecodeError:
        return []

    page_props = payload.get("props", {}).get("pageProps", {})
    raw_links = (
        page_props.get("links")
        or page_props.get("account", {}).get("links")
        or []
    )
    if not isinstance(raw_links, list):
        return []

    results: list[dict[str, Any]] = []
    for item in raw_links:
        if not isinstance(item, dict):
            continue

        # Skip disabled / hidden / locked / header-only items
        if item.get("isActive") is False or item.get("active") is False:
            continue
        if item.get("locked") is True:
            continue
        link_type = str(item.get("type", "")).upper()
        if link_type in {"HEADER", "SOCIAL_ICON", "SOCIAL", "EMAIL", "SMS"}:
            continue

        url = str(item.get("url") or "").strip()
        title = str(item.get("title") or "").strip()
        if not url or not title or is_social_or_non_product_url(url):
            continue

        thumb = (
            item.get("thumbnail")
            or item.get("modifiers", {}).get("thumbnailUrl")
            or item.get("image")
            or ""
        )
        results.append({
            "raw_title": title,
            "url": url,
            "thumbnail": str(thumb).strip(),
        })

    return results


def extract_links_from_html_fallback(soup: BeautifulSoup) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    # Linktree renders link cards with data-testid="LinkButton" or standard anchors inside main
    candidates = soup.select('a[data-testid="LinkButton"], a[data-testid="StyledLink"], main a[href]')
    if not candidates:
        candidates = soup.find_all("a", href=True)

    for a in candidates:
        url = str(a.get("href") or "").strip()
        if not url or url in seen_urls or is_social_or_non_product_url(url):
            continue

        title = " ".join(a.get_text(" ", strip=True).split())
        if not title:
            continue

        img = a.find("img")
        thumb = ""
        if img:
            thumb = str(img.get("src") or img.get("data-src") or "").strip()

        seen_urls.add(url)
        results.append({
            "raw_title": title,
            "url": url,
            "thumbnail": thumb,
        })

    return results


def fetch_linktree_html(url: str) -> str:
    resp = requests.get(url, headers=HEADERS, timeout=20)
    if resp.status_code in (403, 429):
        raise RuntimeError(
            f"Linktree returned HTTP {resp.status_code} (rate-limited or bot-protected).\n"
            "Tip: Open your Linktree page in Chrome, press Ctrl+S to save as 'linktree.html', "
            "and run:\n  python import_linktree.py --html-file linktree.html"
        )
    resp.raise_for_status()
    return resp.text


def guess_image_extension(url: str, content_type: str | None) -> str:
    if content_type:
        mime = content_type.split(";")[0].strip().lower()
        mapping = {
            "image/jpeg": ".jpg",
            "image/jpg": ".jpg",
            "image/png": ".png",
            "image/webp": ".webp",
            "image/gif": ".gif",
            "image/avif": ".avif",
        }
        if mime in mapping:
            return mapping[mime]
        guessed = mimetypes.guess_extension(mime)
        if guessed:
            return ".jpg" if guessed == ".jpe" else guessed

    path_ext = Path(urllib.parse.urlparse(url).path).suffix.lower()
    if path_ext in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"}:
        return ".jpg" if path_ext == ".jpeg" else path_ext
    return ".jpg"


def download_thumbnail(url: str, num_str: str, session: requests.Session) -> str:
    if not url or not url.startswith(("http://", "https://")):
        return ""

    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    try:
        resp = session.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        ext = guess_image_extension(url, resp.headers.get("Content-Type"))
        filename = f"item_{num_str}{ext}"
        dest = IMAGES_DIR / filename
        dest.write_bytes(resp.content)
        return f"./images/{filename}"
    except Exception as exc:
        print(f"  [!] Could not download thumbnail for #{num_str}: {exc}")
        return url  # Keep remote URL as fallback


def build_products(
    raw_items: list[dict[str, Any]],
    *,
    amazon_only: bool = False,
) -> list[dict[str, Any]]:
    if amazon_only:
        filtered = [item for item in raw_items if is_amazon_url(item["url"])]
        if filtered:
            raw_items = filtered

    parsed_entries: list[dict[str, Any]] = []
    used_numbers: set[int] = set()

    for idx, item in enumerate(raw_items):
        num, clean_title = parse_number_and_title(item["raw_title"])
        if num is not None and num not in used_numbers:
            used_numbers.add(num)
        else:
            num = None
        parsed_entries.append({
            "num": num,
            "title": clean_title or item["raw_title"],
            "url": item["url"],
            "thumbnail": item["thumbnail"],
            "orig_index": idx,
        })

    # Assign numbers to any items that did not have an explicit #number in their title
    # (Assuming Linktree lists newest at top, assign descending numbers)
    unnumbered = [e for e in parsed_entries if e["num"] is None]
    if unnumbered:
        next_num = max(used_numbers) + 1 if used_numbers else 1
        # Assign in reverse so top item gets the highest number
        for entry in reversed(unnumbered):
            while next_num in used_numbers:
                next_num += 1
            entry["num"] = next_num
            used_numbers.add(next_num)
            next_num += 1

    # Sort newest-first (#19 at the top down to #01)
    parsed_entries.sort(key=lambda e: (e["num"] or 0), reverse=True)

    products: list[dict[str, Any]] = []
    session = requests.Session()
    for entry in parsed_entries:
        num_str = f"{int(entry['num']):02d}"
        local_img = download_thumbnail(entry["thumbnail"], num_str, session)
        products.append({
            "number": num_str,
            "title": entry["title"],
            "image_url": local_img,
            "amazon_url": entry["url"],
            "featured": False,
        })
        status = local_img if local_img else "(no thumbnail)"
        print(f"  #{num_str}  {entry['title']}  ->  {status}")

    return products


def run_git(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=PROJECT_DIR, text=True, capture_output=True)


def git_deploy(count: int, no_push: bool = False) -> None:
    check = run_git(["rev-parse", "--is-inside-work-tree"])
    if check.returncode != 0:
        print(
            "\n[!] Local folder is not a Git repository yet. products.json & ./images/ were saved locally.\n"
            "Run this once to link GitHub and deploy:\n"
            f"  cd \"{PROJECT_DIR}\"\n"
            "  git init\n"
            "  git remote add origin https://github.com/makaras45-star/shorts-bio-links.git\n"
            "  git fetch origin && git reset --mixed origin/main\n"
            "  git branch -M main && git add . && git commit -m \"Import products from Linktree\" && git push -u origin main"
        )
        return

    run_git(["add", "."])
    diff = run_git(["diff", "--cached", "--quiet"])
    if diff.returncode == 0:
        print("\nNo Git changes to commit.")
        return

    commit_msg = f"Import {count} products from Linktree"
    commit = run_git(["commit", "-m", commit_msg])
    if commit.returncode != 0:
        print(f"\n[!] git commit failed:\n{commit.stderr.strip()}")
        return

    if no_push:
        print(f"\n[--no-push] Committed locally: \"{commit_msg}\" (skipped git push).")
        return

    push = run_git(["push"])
    if push.returncode != 0:
        print(f"\n[!] Committed locally, but git push failed:\n{push.stderr.strip()}")
        return

    print(f"\nDeployed {count} products! Cloudflare Pages will update {SITE_URL} in ~15 seconds.")


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="import_linktree.py",
        description="One-click Linktree importer for shorts-bio-links.",
    )
    parser.add_argument("url", nargs="?", help="Public Linktree URL (e.g. https://linktr.ee/username)")
    parser.add_argument("--html-file", help="Optional path to a locally saved Linktree HTML file")
    parser.add_argument("--amazon-only", action="store_true", help="Only import links pointing to Amazon/amzn.to")
    parser.add_argument("--no-push", action="store_true", help="Update products.json & commit locally without git push")
    args = parser.parse_args()

    try:
        if args.html_file:
            html_path = Path(args.html_file).expanduser().resolve()
            if not html_path.exists():
                raise FileNotFoundError(f"HTML file not found: {html_path}")
            print(f"Reading saved HTML: {html_path}")
            html = html_path.read_text(encoding="utf-8", errors="replace")
        else:
            raw_url = args.url or input("Enter your public Linktree URL (e.g. https://linktr.ee/username): ").strip()
            url = normalize_linktree_url(raw_url)
            print(f"Fetching {url} ...")
            html = fetch_linktree_html(url)

        soup = BeautifulSoup(html, "html.parser")
        raw_items = extract_links_from_next_data(soup)
        if not raw_items:
            raw_items = extract_links_from_html_fallback(soup)

        if not raw_items:
            print(
                "\n[!] No active product links found on the page.\n"
                "Make sure the Linktree URL is public and contains active links."
            )
            return 1

        print(f"\nFound {len(raw_items)} active link(s). Downloading thumbnails into ./images/ ...\n")
        products = build_products(raw_items, amazon_only=args.amazon_only)

        with PRODUCTS_FILE.open("w", encoding="utf-8", newline="\n") as f:
            json.dump(products, f, indent=2, ensure_ascii=False)
            f.write("\n")

        print(f"\nSaved {len(products)} products to {PRODUCTS_FILE.name} (ordered newest-first).")
        git_deploy(len(products), no_push=args.no_push)
        return 0

    except Exception as exc:
        print(f"\n[Error] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
