#!/usr/bin/env python3
"""
Shorts Bio Links — Product Automation Tool (CLI + Local Web UI)

Features:
- Auto-numbers new products (#01, #02, ...) and prepends them to products.json
- Clears initial placeholder demo items on first run (optional)
- Validates Amazon URLs and handles remote image URLs or local image files (copied to ./images/)
- Supports listing, editing, and deleting products by #number
- Auto-commits & pushes via Git for instant Cloudflare Pages redeploys (with --no-push dry run)
- Generates and copies a ready-to-paste YouTube Shorts pinned comment + ?q= deep link
- Includes a zero-dependency local web form: `python add_product.py web`
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

PROJECT_DIR = Path(__file__).resolve().parent
PRODUCTS_FILE = PROJECT_DIR / "products.json"
IMAGES_DIR = PROJECT_DIR / "images"
DEFAULT_SITE_URL = os.environ.get("SHORTS_SITE_URL", "https://shorts-bio-links.pages.dev").rstrip("/")
ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".svg"}


# ---------------------------------------------------------------------------
# JSON & Product Helpers
# ---------------------------------------------------------------------------

def load_products() -> list[dict[str, Any]]:
    if not PRODUCTS_FILE.exists():
        return []
    with PRODUCTS_FILE.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(f"{PRODUCTS_FILE.name} must contain a JSON array.")
    return data


def save_products(products: list[dict[str, Any]]) -> None:
    with PRODUCTS_FILE.open("w", encoding="utf-8", newline="\n") as f:
        json.dump(products, f, indent=2, ensure_ascii=False)
        f.write("\n")


def normalize_number(raw: str) -> str:
    """Convert '#7', '7', '07', '#07' -> '07' (zero-padded to at least 2 digits)."""
    cleaned = str(raw).strip().lstrip("#").strip()
    if not cleaned:
        raise ValueError("Product number cannot be empty.")
    if cleaned.isdigit():
        return f"{int(cleaned):02d}"
    return cleaned


def numbers_equal(a: str, b: str) -> bool:
    try:
        return normalize_number(a).lower() == normalize_number(b).lower()
    except ValueError:
        return False


def next_product_number(products: list[dict[str, Any]]) -> str:
    max_num = 0
    for item in products:
        raw = str(item.get("number", "")).strip().lstrip("#")
        if raw.isdigit():
            max_num = max(max_num, int(raw))
    return f"{max_num + 1:02d}"


def is_demo_product(item: dict[str, Any]) -> bool:
    url = str(item.get("amazon_url", ""))
    img = str(item.get("image_url", ""))
    return (
        "B0EXAMPLE" in url
        or "tag=yourtag-20" in url
        or "placehold.co" in img
    )


def has_demo_products(products: list[dict[str, Any]]) -> bool:
    return any(is_demo_product(p) for p in products)


def filter_out_demos(products: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    kept = [p for p in products if not is_demo_product(p)]
    removed = len(products) - len(kept)
    return kept, removed


def validate_http_url(url: str, label: str = "URL") -> tuple[str, str | None]:
    cleaned = url.strip()
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Invalid {label}: '{cleaned}'. Must start with http:// or https://")

    warning = None
    if label == "Amazon URL":
        host = parsed.netloc.lower()
        if "amazon." not in host and "amzn.to" not in host and "amzn.eu" not in host:
            warning = f"Note: '{host}' does not look like an Amazon or amzn.to domain."
        elif "amazon." in host and "tag=" not in parsed.query:
            warning = "Note: Full amazon.* URL has no '?tag=' affiliate parameter (ignore if using a short link)."
    return cleaned, warning


def slugify(text: str, max_len: int = 36) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return (slug[:max_len].rstrip("-")) or "item"


def resolve_image_input(image_input: str, number: str, title: str) -> str:
    """Accept a remote http(s) URL or a local file path (copied into ./images/)."""
    cleaned = image_input.strip().strip('"').strip("'")
    if not cleaned:
        raise ValueError("Image URL or local file path is required.")

    if cleaned.startswith(("http://", "https://")):
        valid_url, _ = validate_http_url(cleaned, label="Image URL")
        return valid_url

    # Already a relative ./images/... path inside the project
    if cleaned.startswith("./images/") or cleaned.startswith("images/"):
        rel = cleaned if cleaned.startswith("./") else f"./{cleaned}"
        target = PROJECT_DIR / rel.lstrip("./")
        if target.exists():
            return rel

    src = Path(cleaned).expanduser()
    if not src.is_absolute():
        src = (Path.cwd() / src).resolve()
    if not src.exists() or not src.is_file():
        raise FileNotFoundError(f"Local image file not found: {src}")

    ext = src.suffix.lower() or ".jpg"
    if ext not in ALLOWED_IMAGE_EXTS:
        raise ValueError(f"Unsupported image extension '{ext}'. Allowed: {', '.join(sorted(ALLOWED_IMAGE_EXTS))}")

    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    base_name = f"item_{number}"
    dest = IMAGES_DIR / f"{base_name}{ext}"

    # Avoid overwriting a different file if same name already exists
    counter = 2
    while dest.exists() and dest.resolve() != src.resolve():
        dest = IMAGES_DIR / f"{base_name}_{counter}{ext}"
        counter += 1

    if dest.resolve() != src.resolve():
        shutil.copy2(src, dest)

    return f"./images/{dest.name}"


def save_uploaded_image_bytes(filename: str, data: bytes, number: str, title: str) -> str:
    ext = Path(filename).suffix.lower() or ".jpg"
    if ext not in ALLOWED_IMAGE_EXTS:
        raise ValueError(f"Unsupported image file type '{ext}'.")
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    base_name = f"item_{number}"
    dest = IMAGES_DIR / f"{base_name}{ext}"
    counter = 2
    while dest.exists():
        dest = IMAGES_DIR / f"{base_name}_{counter}{ext}"
        counter += 1
    dest.write_bytes(data)
    return f"./images/{dest.name}"


# ---------------------------------------------------------------------------
# Pinned Comment & Clipboard
# ---------------------------------------------------------------------------

def generate_pinned_comment(number: str, title: str, site_url: str = DEFAULT_SITE_URL) -> dict[str, str]:
    num = normalize_number(number)
    short_title = title.strip()
    comment = f"🔗 Grab it in my channel bio -> #{num} {short_title} 👆"
    direct_link = f"{site_url.rstrip('/')}/?q={urllib.parse.quote(num)}"
    return {"comment": comment, "direct_link": direct_link}


def copy_to_clipboard(text: str) -> bool:
    # 1. Try pyperclip if installed
    try:
        import pyperclip  # type: ignore

        pyperclip.copy(text)
        return True
    except Exception:
        pass

    # 2. Native OS clipboard (preserves Unicode emojis like 🔗 and 👆)
    try:
        if sys.platform == "win32":
            # PowerShell Set-Clipboard handles Unicode/emojis cleanly via stdin
            subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "$input | Set-Clipboard",
                ],
                input=text.encode("utf-8"),
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        if sys.platform == "darwin":
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True)
            return True
        for cmd in (["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
            if shutil.which(cmd[0]):
                subprocess.run(cmd, input=text.encode("utf-8"), check=True)
                return True
    except Exception:
        return False
    return False


# ---------------------------------------------------------------------------
# Git Auto-Deploy
# ---------------------------------------------------------------------------

def run_git(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=PROJECT_DIR,
        text=True,
        capture_output=True,
    )


def git_deploy(commit_message: str, no_push: bool = False) -> tuple[bool, str]:
    check = run_git(["rev-parse", "--is-inside-work-tree"])
    if check.returncode != 0:
        msg = (
            "Local folder is not linked to a Git repository yet.\n"
            "products.json was saved locally! To enable one-click auto-deploy, run once:\n"
            f"  cd \"{PROJECT_DIR}\"\n"
            "  git init\n"
            "  git remote add origin https://github.com/YOUR_USERNAME/shorts-bio-links.git\n"
            "  git fetch origin && git reset --mixed origin/main\n"
            "  git branch -M main && git push -u origin main"
        )
        return False, msg

    add_res = run_git(["add", "."])
    if add_res.returncode != 0:
        return False, f"git add failed:\n{add_res.stderr.strip()}"

    diff_res = run_git(["diff", "--cached", "--quiet"])
    if diff_res.returncode == 0:
        return True, "No file changes to commit."

    if no_push:
        # Leave changes staged or commit locally without pushing
        commit_res = run_git(["commit", "-m", commit_message])
        if commit_res.returncode != 0:
            return False, f"git commit failed:\n{commit_res.stderr.strip()}"
        return True, f"[--no-push] Committed locally: \"{commit_message}\" (skipped git push)."

    commit_res = run_git(["commit", "-m", commit_message])
    if commit_res.returncode != 0:
        return False, f"git commit failed:\n{commit_res.stderr.strip()}"

    push_res = run_git(["push"])
    if push_res.returncode != 0:
        return False, (
            f"Committed locally (\"{commit_message}\"), but git push failed:\n"
            f"{push_res.stderr.strip()}"
        )

    return True, f"Deployed via Git! Cloudflare Pages will update {DEFAULT_SITE_URL} in ~15 seconds."


# ---------------------------------------------------------------------------
# Core Operations
# ---------------------------------------------------------------------------

def add_product_record(
    *,
    title: str,
    amazon_url: str,
    image_input: str,
    number: str | None = None,
    featured: bool = False,
    clear_demos: bool = False,
    no_push: bool = False,
    site_url: str = DEFAULT_SITE_URL,
    uploaded_image: tuple[str, bytes] | None = None,
) -> dict[str, Any]:
    products = load_products()
    demos_removed = 0

    if clear_demos:
        products, demos_removed = filter_out_demos(products)

    clean_title = title.strip()
    if not clean_title:
        raise ValueError("Title cannot be empty.")

    clean_url, url_warning = validate_http_url(amazon_url, label="Amazon URL")
    assigned_num = normalize_number(number) if number else next_product_number(products)

    if any(numbers_equal(str(p.get("number", "")), assigned_num) for p in products):
        raise ValueError(f"Product #{assigned_num} already exists. Use 'edit' or choose another number.")

    if uploaded_image is not None:
        filename, data = uploaded_image
        resolved_img = save_uploaded_image_bytes(filename, data, assigned_num, clean_title)
    else:
        resolved_img = resolve_image_input(image_input, assigned_num, clean_title)

    new_item = {
        "number": assigned_num,
        "title": clean_title,
        "image_url": resolved_img,
        "amazon_url": clean_url,
        "featured": bool(featured),
    }

    products.insert(0, new_item)
    save_products(products)

    commit_msg = f"Add product #{assigned_num}: {clean_title}"
    deploy_ok, deploy_msg = git_deploy(commit_msg, no_push=no_push)
    pinned = generate_pinned_comment(assigned_num, clean_title, site_url=site_url)
    copied = copy_to_clipboard(pinned["comment"])

    return {
        "product": new_item,
        "demos_removed": demos_removed,
        "url_warning": url_warning,
        "deploy_ok": deploy_ok,
        "deploy_msg": deploy_msg,
        "comment": pinned["comment"],
        "direct_link": pinned["direct_link"],
        "copied": copied,
    }


def edit_product_record(
    target_number: str,
    *,
    title: str | None = None,
    amazon_url: str | None = None,
    image_input: str | None = None,
    featured: bool | None = None,
    no_push: bool = False,
    site_url: str = DEFAULT_SITE_URL,
    uploaded_image: tuple[str, bytes] | None = None,
) -> dict[str, Any]:
    products = load_products()
    norm_target = normalize_number(target_number)
    idx = next((i for i, p in enumerate(products) if numbers_equal(str(p.get("number", "")), norm_target)), None)
    if idx is None:
        raise ValueError(f"Product #{norm_target} not found.")

    item = products[idx]
    url_warning = None

    if title is not None and title.strip():
        item["title"] = title.strip()
    if amazon_url is not None and amazon_url.strip():
        item["amazon_url"], url_warning = validate_http_url(amazon_url, label="Amazon URL")
    if uploaded_image is not None:
        filename, data = uploaded_image
        item["image_url"] = save_uploaded_image_bytes(filename, data, norm_target, item["title"])
    elif image_input is not None and image_input.strip():
        item["image_url"] = resolve_image_input(image_input, norm_target, item["title"])
    if featured is not None:
        item["featured"] = bool(featured)

    save_products(products)
    commit_msg = f"Update product #{norm_target}: {item['title']}"
    deploy_ok, deploy_msg = git_deploy(commit_msg, no_push=no_push)
    pinned = generate_pinned_comment(norm_target, item["title"], site_url=site_url)

    return {
        "product": item,
        "url_warning": url_warning,
        "deploy_ok": deploy_ok,
        "deploy_msg": deploy_msg,
        "comment": pinned["comment"],
        "direct_link": pinned["direct_link"],
    }


def delete_product_record(target_number: str, *, no_push: bool = False) -> dict[str, Any]:
    products = load_products()
    norm_target = normalize_number(target_number)
    idx = next((i for i, p in enumerate(products) if numbers_equal(str(p.get("number", "")), norm_target)), None)
    if idx is None:
        raise ValueError(f"Product #{norm_target} not found.")

    removed = products.pop(idx)
    save_products(products)
    commit_msg = f"Delete product #{norm_target}: {removed.get('title', '')}"
    deploy_ok, deploy_msg = git_deploy(commit_msg, no_push=no_push)
    return {"removed": removed, "deploy_ok": deploy_ok, "deploy_msg": deploy_msg}


def clear_demo_records(*, no_push: bool = False) -> dict[str, Any]:
    products = load_products()
    kept, removed_count = filter_out_demos(products)
    if removed_count == 0:
        return {"removed_count": 0, "deploy_ok": True, "deploy_msg": "No placeholder demo items found."}
    save_products(kept)
    deploy_ok, deploy_msg = git_deploy("Remove placeholder demo products", no_push=no_push)
    return {"removed_count": removed_count, "deploy_ok": deploy_ok, "deploy_msg": deploy_msg}


# ---------------------------------------------------------------------------
# CLI Output & Interactive Mode
# ---------------------------------------------------------------------------

def print_product_table(products: list[dict[str, Any]]) -> None:
    if not products:
        print("\n  (No products in products.json yet)\n")
        return
    print()
    for p in products:
        num = normalize_number(str(p.get("number", "")))
        star = "★" if p.get("featured") else " "
        demo = " [DEMO]" if is_demo_product(p) else ""
        print(f"  #{num} {star} {p.get('title', '')}{demo}")
        print(f"       URL: {p.get('amazon_url', '')}")
        print(f"       IMG: {p.get('image_url', '')}")
    print()


def print_add_result(res: dict[str, Any]) -> None:
    p = res["product"]
    if res.get("demos_removed"):
        print(f"\nRemoved {res['demos_removed']} placeholder demo item(s).")
    if res.get("url_warning"):
        print(f"\n[!] {res['url_warning']}")

    print(f"\nAdded #{p['number']} — {p['title']}")
    print(f"Image : {p['image_url']}")
    print(f"Deploy: {res['deploy_msg']}")
    print("\n--- YouTube Shorts Pinned Comment ---")
    print(res["comment"])
    print(f"Direct filtered link: {res['direct_link']}")
    if res.get("copied"):
        print("(Copied pinned comment to clipboard!)")
    print("-------------------------------------\n")


def prompt_yes_no(question: str, default: bool = False) -> bool:
    suffix = "[Y/n]" if default else "[y/N]"
    ans = input(f"{question} {suffix}: ").strip().lower()
    if not ans:
        return default
    return ans in {"y", "yes"}


def run_interactive(no_push: bool, site_url: str) -> None:
    print("\n=== Shorts Bio Links Manager ===")
    products = load_products()
    if has_demo_products(products):
        print("Placeholder demo items (#01..#06) detected in products.json.")
        if prompt_yes_no("Clear demo items now so your real products start at #01?", default=False):
            res = clear_demo_records(no_push=True)
            print(f"Cleared {res['removed_count']} demo items locally (will push with your next product).\n")

    while True:
        products = load_products()
        auto_num = next_product_number(products)
        print("Choose an action:")
        print(f"  1) Add new product (next: #{auto_num})")
        print("  2) List products")
        print("  3) Edit product by #number")
        print("  4) Delete product by #number")
        print("  5) Clear placeholder demo items")
        print("  6) Open local Web UI in browser")
        print("  q) Quit")

        choice = input("\nSelect [1]: ").strip().lower() or "1"

        try:
            if choice == "1":
                title = input("Short catchy title: ").strip()
                amazon_url = input("Amazon affiliate URL: ").strip()
                image_input = input("Image URL or local file path (drag & drop works): ").strip()
                custom_num = input(f"Product number [Enter for #{auto_num}]: ").strip() or None
                featured = prompt_yes_no("Mark as TOP PICK (featured)?", default=False)
                push_now = False if no_push else prompt_yes_no("Auto-commit & push to Cloudflare Pages?", default=True)

                res = add_product_record(
                    title=title,
                    amazon_url=amazon_url,
                    image_input=image_input,
                    number=custom_num,
                    featured=featured,
                    no_push=not push_now,
                    site_url=site_url,
                )
                print_add_result(res)

            elif choice == "2":
                print_product_table(load_products())

            elif choice == "3":
                print_product_table(load_products())
                target = input("Product #number to edit (e.g. 07): ").strip()
                new_title = input("New title (Enter to keep current): ").strip() or None
                new_url = input("New Amazon URL (Enter to keep current): ").strip() or None
                new_img = input("New Image URL/path (Enter to keep current): ").strip() or None
                feat_ans = input("Featured? (y/n, Enter to keep current): ").strip().lower()
                new_feat = True if feat_ans == "y" else (False if feat_ans == "n" else None)
                push_now = False if no_push else prompt_yes_no("Auto-commit & push?", default=True)

                res = edit_product_record(
                    target,
                    title=new_title,
                    amazon_url=new_url,
                    image_input=new_img,
                    featured=new_feat,
                    no_push=not push_now,
                    site_url=site_url,
                )
                print(f"\nUpdated #{res['product']['number']} — {res['product']['title']}")
                print(f"Deploy: {res['deploy_msg']}\n")

            elif choice == "4":
                print_product_table(load_products())
                target = input("Product #number to delete (e.g. 07): ").strip()
                if prompt_yes_no(f"Delete product #{normalize_number(target)}?", default=False):
                    push_now = False if no_push else prompt_yes_no("Auto-commit & push?", default=True)
                    res = delete_product_record(target, no_push=not push_now)
                    print(f"\nDeleted #{res['removed']['number']} — {res['removed']['title']}")
                    print(f"Deploy: {res['deploy_msg']}\n")

            elif choice == "5":
                push_now = False if no_push else prompt_yes_no("Auto-commit & push after clearing?", default=True)
                res = clear_demo_records(no_push=not push_now)
                print(f"\nRemoved {res['removed_count']} demo item(s). {res['deploy_msg']}\n")

            elif choice == "6":
                run_web_server(port=8765, site_url=site_url)
                return

            elif choice in {"q", "quit", "exit"}:
                print("Bye!")
                return
            else:
                print("Invalid option.\n")
        except Exception as exc:
            print(f"\n[Error] {exc}\n")


# ---------------------------------------------------------------------------
# Lightweight Local Web UI (Zero Dependencies)
# ---------------------------------------------------------------------------

WEB_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Shorts Bio Links — Local Product Manager</title>
  <style>
    :root { --bg:#f5f6f8; --card:#fff; --text:#111827; --muted:#5b6472; --border:#e5e7eb; --cta:#ff9900; --cta-h:#f08804; }
    * { box-sizing: border-box; }
    body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); }
    .wrap { max-width: 780px; margin: 0 auto; padding: 24px 16px 60px; }
    h1 { margin: 0 0 4px; font-size: 1.4rem; }
    .sub { margin: 0 0 18px; color: var(--muted); font-size: 0.9rem; }
    .card { background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 18px; margin-bottom: 16px; }
    .banner { background: #fef3c7; border: 1px solid #f59e0b; color: #92400e; display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; }
    label { display:block; font-weight:700; font-size:0.85rem; margin: 12px 0 5px; }
    input[type="text"], input[type="url"], input[type="file"] {
      width: 100%; padding: 10px 12px; border: 1.5px solid var(--border); border-radius: 10px; font-size: 0.95rem; font-family: inherit;
    }
    .row { display:grid; grid-template-columns: 120px 1fr; gap: 12px; }
    .checks { display:flex; gap:18px; flex-wrap:wrap; margin: 14px 0; }
    .checks label { display:inline-flex; align-items:center; gap:7px; margin:0; font-weight:600; cursor:pointer; }
    .btn { border:none; border-radius:10px; padding:11px 16px; font-weight:800; font-size:0.95rem; cursor:pointer; font-family:inherit; }
    .btn-primary { background: var(--cta); color: #111827; width: 100%; }
    .btn-primary:hover { background: var(--cta-h); }
    .btn-dark { background: #111827; color: #fff; font-size:0.82rem; padding:8px 12px; }
    .btn-danger { background: #fee2e2; color: #991b1b; font-size:0.8rem; padding:6px 10px; }
    .btn-ghost { background: #f3f4f6; color: #111827; font-size:0.8rem; padding:6px 10px; }
    .result { background: #ecfdf5; border: 1px solid #10b981; }
    .result.warn { background: #fffbeb; border-color: #f59e0b; }
    .comment-box { background:#fff; border:1px solid #d1d5db; border-radius:10px; padding:10px 12px; font-family:inherit; font-size:0.95rem; margin:8px 0; word-break:break-word; }
    .list-item { display:flex; align-items:center; justify-content:space-between; gap:12px; padding:10px 0; border-bottom:1px solid #f1f3f5; }
    .list-item:last-child { border-bottom:none; }
    .badge { display:inline-block; background:#111827; color:#fff; font-weight:800; font-size:0.78rem; padding:2px 8px; border-radius:999px; margin-right:6px; }
    .star { color:#d97706; font-weight:800; margin-right:4px; }
    .meta { font-size:0.8rem; color:var(--muted); word-break:break-all; }
    .actions { display:flex; gap:6px; flex-shrink:0; }
    @media (max-width:520px) { .row { grid-template-columns: 1fr; } }
  </style>
</head>
<body>
  <div class="wrap">
    <h1>Shorts Bio Links — Product Manager</h1>
    <p class="sub">Add a YouTube Short product → auto-updates <code>products.json</code>, pushes to Cloudflare Pages, and generates your pinned comment.</p>

    <div id="demoBanner" class="card banner" style="display:none;">
      <span>Placeholder demo items (#01–#06) are still in <code>products.json</code>.</span>
      <button class="btn btn-dark" onclick="clearDemos()">Clear Demo Items</button>
    </div>

    <div id="resultBox" class="card result" style="display:none;"></div>

    <div class="card">
      <h2 style="margin:0 0 6px;font-size:1.1rem;" id="formHeading">Add New Product</h2>
      <form id="productForm">
        <div class="row">
          <div>
            <label for="number">Number</label>
            <input id="number" type="text" placeholder="Auto" />
          </div>
          <div>
            <label for="title">Short Catchy Title *</label>
            <input id="title" type="text" required placeholder="e.g. Pocket-Sized 65W GaN Charger" />
          </div>
        </div>

        <label for="amazon_url">Amazon Affiliate URL *</label>
        <input id="amazon_url" type="url" required placeholder="https://amzn.to/..." />

        <label for="image_url">Image URL (or pick a local file below)</label>
        <input id="image_url" type="text" placeholder="https://m.media-amazon.com/images/..." />

        <label for="image_file">Or Upload Local Image (copied into ./images/)</label>
        <input id="image_file" type="file" accept="image/*" />

        <div class="checks">
          <label><input id="featured" type="checkbox" /> Mark as ★ TOP PICK</label>
          <label><input id="auto_push" type="checkbox" checked /> Auto Git commit &amp; push (Cloudflare Pages)</label>
        </div>

        <div style="display:flex;gap:8px;">
          <button type="submit" class="btn btn-primary" id="submitBtn">Add Product &amp; Generate Comment</button>
          <button type="button" class="btn btn-ghost" id="cancelEditBtn" style="display:none;" onclick="resetForm()">Cancel</button>
        </div>
      </form>
    </div>

    <div class="card">
      <h2 style="margin:0 0 10px;font-size:1.1rem;">Current Products (<span id="count">0</span>)</h2>
      <div id="productList">Loading...</div>
    </div>
  </div>

  <script>
    let editingNumber = null;

    async function loadState() {
      const res = await fetch("/api/products");
      const data = await res.json();
      document.getElementById("demoBanner").style.display = data.has_demos ? "flex" : "none";
      if (!editingNumber) {
        document.getElementById("number").placeholder = "#" + data.next_number;
      }
      document.getElementById("count").textContent = data.products.length;

      const listEl = document.getElementById("productList");
      if (!data.products.length) {
        listEl.innerHTML = '<p class="meta">No products yet. Add your first Short product above!</p>';
        return;
      }
      listEl.innerHTML = data.products.map(p => `
        <div class="list-item">
          <div>
            <div>
              <span class="badge">#${escapeHtml(String(p.number).replace(/^#/, ""))}</span>
              ${p.featured ? '<span class="star">★</span>' : ''}
              <strong>${escapeHtml(p.title)}</strong>
            </div>
            <div class="meta">${escapeHtml(p.amazon_url)}</div>
          </div>
          <div class="actions">
            <button class="btn btn-ghost" onclick='startEdit(${JSON.stringify(p)})'>Edit</button>
            <button class="btn btn-danger" onclick="deleteProduct('${escapeHtml(String(p.number))}')">Delete</button>
          </div>
        </div>
      `).join("");
    }

    function escapeHtml(s) {
      return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    }

    function startEdit(p) {
      editingNumber = p.number;
      document.getElementById("formHeading").textContent = "Edit Product #" + p.number;
      document.getElementById("submitBtn").textContent = "Save Changes";
      document.getElementById("cancelEditBtn").style.display = "inline-block";
      document.getElementById("number").value = p.number;
      document.getElementById("number").disabled = true;
      document.getElementById("title").value = p.title;
      document.getElementById("amazon_url").value = p.amazon_url;
      document.getElementById("image_url").value = p.image_url;
      document.getElementById("featured").checked = !!p.featured;
      window.scrollTo({ top: 0, behavior: "smooth" });
    }

    function resetForm() {
      editingNumber = null;
      document.getElementById("productForm").reset();
      document.getElementById("auto_push").checked = true;
      document.getElementById("number").disabled = false;
      document.getElementById("formHeading").textContent = "Add New Product";
      document.getElementById("submitBtn").textContent = "Add Product & Generate Comment";
      document.getElementById("cancelEditBtn").style.display = "none";
      loadState();
    }

    function readFileAsBase64(file) {
      return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result.split(",")[1]);
        reader.onerror = reject;
        reader.readAsDataURL(file);
      });
    }

    function showResult(html, isWarn = false) {
      const box = document.getElementById("resultBox");
      box.className = isWarn ? "card result warn" : "card result";
      box.innerHTML = html;
      box.style.display = "block";
    }

    async function copyText(text) {
      await navigator.clipboard.writeText(text);
      alert("Copied to clipboard!");
    }

    document.getElementById("productForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = document.getElementById("submitBtn");
      btn.disabled = true;
      try {
        const fileInput = document.getElementById("image_file");
        let image_file_name = null;
        let image_file_b64 = null;
        if (fileInput.files && fileInput.files[0]) {
          image_file_name = fileInput.files[0].name;
          image_file_b64 = await readFileAsBase64(fileInput.files[0]);
        }

        const payload = {
          number: document.getElementById("number").value.trim() || null,
          title: document.getElementById("title").value.trim(),
          amazon_url: document.getElementById("amazon_url").value.trim(),
          image_url: document.getElementById("image_url").value.trim(),
          image_file_name,
          image_file_b64,
          featured: document.getElementById("featured").checked,
          no_push: !document.getElementById("auto_push").checked,
        };

        const endpoint = editingNumber ? `/api/edit/${encodeURIComponent(editingNumber)}` : "/api/add";
        const res = await fetch(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || "Request failed");

        showResult(`
          <strong>Saved #${escapeHtml(data.product.number)} — ${escapeHtml(data.product.title)}</strong>
          <div class="meta" style="margin-top:4px;white-space:pre-wrap;">${escapeHtml(data.deploy_msg)}</div>
          <div class="comment-box">${escapeHtml(data.comment)}</div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
            <button class="btn btn-dark" onclick='copyText(${JSON.stringify(data.comment)})'>Copy Pinned Comment</button>
            <a href="${escapeHtml(data.direct_link)}" target="_blank" class="meta">${escapeHtml(data.direct_link)}</a>
          </div>
        `, !data.deploy_ok);

        resetForm();
      } catch (err) {
        showResult(`<strong>Error:</strong> ${escapeHtml(err.message)}`, true);
      } finally {
        btn.disabled = false;
      }
    });

    async function deleteProduct(num) {
      if (!confirm(`Delete product #${num}?`)) return;
      const no_push = !document.getElementById("auto_push").checked;
      const res = await fetch(`/api/delete/${encodeURIComponent(num)}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ no_push }),
      });
      const data = await res.json();
      if (!res.ok) return showResult(`<strong>Error:</strong> ${escapeHtml(data.error)}`, true);
      showResult(`<strong>Deleted #${escapeHtml(num)}</strong><div class="meta">${escapeHtml(data.deploy_msg)}</div>`, !data.deploy_ok);
      loadState();
    }

    async function clearDemos() {
      if (!confirm("Remove all placeholder demo items (#01–#06)?")) return;
      const no_push = !document.getElementById("auto_push").checked;
      const res = await fetch("/api/clear-demos", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ no_push }),
      });
      const data = await res.json();
      showResult(`<strong>Removed ${data.removed_count} demo item(s)</strong><div class="meta">${escapeHtml(data.deploy_msg)}</div>`, !data.deploy_ok);
      loadState();
    }

    loadState();
  </script>
</body>
</html>
"""


def run_web_server(port: int = 8765, site_url: str = DEFAULT_SITE_URL) -> None:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return  # Keep terminal output clean

        def send_json(self, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/":
                raw = WEB_HTML.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if parsed.path == "/api/products":
                products = load_products()
                self.send_json({
                    "products": products,
                    "next_number": next_product_number(products),
                    "has_demos": has_demo_products(products),
                })
                return

            self.send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            try:
                body = self.read_json()

                if parsed.path == "/api/add":
                    uploaded = None
                    if body.get("image_file_b64") and body.get("image_file_name"):
                        uploaded = (body["image_file_name"], base64.b64decode(body["image_file_b64"]))
                    res = add_product_record(
                        title=body.get("title", ""),
                        amazon_url=body.get("amazon_url", ""),
                        image_input=body.get("image_url", ""),
                        number=body.get("number"),
                        featured=bool(body.get("featured", False)),
                        no_push=bool(body.get("no_push", False)),
                        site_url=site_url,
                        uploaded_image=uploaded,
                    )
                    self.send_json(res)
                    return

                if parsed.path.startswith("/api/edit/"):
                    target = urllib.parse.unquote(parsed.path.removeprefix("/api/edit/"))
                    uploaded = None
                    if body.get("image_file_b64") and body.get("image_file_name"):
                        uploaded = (body["image_file_name"], base64.b64decode(body["image_file_b64"]))
                    res = edit_product_record(
                        target,
                        title=body.get("title"),
                        amazon_url=body.get("amazon_url"),
                        image_input=body.get("image_url"),
                        featured=body.get("featured"),
                        no_push=bool(body.get("no_push", False)),
                        site_url=site_url,
                        uploaded_image=uploaded,
                    )
                    self.send_json(res)
                    return

                if parsed.path.startswith("/api/delete/"):
                    target = urllib.parse.unquote(parsed.path.removeprefix("/api/delete/"))
                    res = delete_product_record(target, no_push=bool(body.get("no_push", False)))
                    self.send_json(res)
                    return

                if parsed.path == "/api/clear-demos":
                    res = clear_demo_records(no_push=bool(body.get("no_push", False)))
                    self.send_json(res)
                    return

                self.send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
            except Exception as exc:
                self.send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}"
    print(f"\nLocal Product Manager running at {url}")
    print("Press Ctrl+C to stop.\n")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
        server.server_close()


# ---------------------------------------------------------------------------
# Argument Parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="add_product.py",
        description="Manage products.json, auto-deploy to Cloudflare Pages, and generate YouTube Shorts pinned comments.",
    )
    parser.add_argument("--site-url", default=DEFAULT_SITE_URL, help=f"Live site URL (default: {DEFAULT_SITE_URL})")
    parser.add_argument("--no-push", action="store_true", help="Commit locally without running git push")
    parser.add_argument("--web", action="store_true", help="Launch the lightweight local web form")
    parser.add_argument("--port", type=int, default=8765, help="Port for --web mode (default: 8765)")

    sub = parser.add_subparsers(dest="command")

    # add
    p_add = sub.add_parser("add", help="Add a new product to the top of products.json")
    p_add.add_argument("--title", required=True, help="Short catchy product title")
    p_add.add_argument("--url", required=True, help="Amazon affiliate URL")
    p_add.add_argument("--image", "--image-path", dest="image", required=True, help="Remote image URL or local image file path")
    p_add.add_argument("--number", help="Optional custom product number (auto-increments if omitted)")
    p_add.add_argument("--featured", action="store_true", help="Mark product as TOP PICK")
    p_add.add_argument("--clear-demos", action="store_true", help="Remove placeholder demo items before adding")
    p_add.add_argument("--no-push", action="store_true", help="Dry-run deploy (skip git push)")

    # edit
    p_edit = sub.add_parser("edit", help="Edit an existing product by #number")
    p_edit.add_argument("number", help="Product number to edit (e.g. 07 or #07)")
    p_edit.add_argument("--title", help="New title")
    p_edit.add_argument("--url", help="New Amazon affiliate URL")
    p_edit.add_argument("--image", help="New image URL or local file path")
    feat_group = p_edit.add_mutually_exclusive_group()
    feat_group.add_argument("--featured", action="store_true", dest="featured_on")
    feat_group.add_argument("--no-featured", action="store_true", dest="featured_off")
    p_edit.add_argument("--no-push", action="store_true", help="Dry-run deploy (skip git push)")

    # delete
    p_del = sub.add_parser("delete", help="Delete a product by #number")
    p_del.add_argument("number", help="Product number to delete (e.g. 07 or #07)")
    p_del.add_argument("--no-push", action="store_true", help="Dry-run deploy (skip git push)")

    # list
    sub.add_parser("list", help="List all products in products.json")

    # clear-demos
    p_clear = sub.add_parser("clear-demos", help="Remove placeholder demo items (#01..#06)")
    p_clear.add_argument("--no-push", action="store_true", help="Dry-run deploy (skip git push)")

    # web
    p_web = sub.add_parser("web", help="Launch the lightweight local web form")
    p_web.add_argument("--port", type=int, default=8765, help="Port to run on (default: 8765)")

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if args.web or args.command == "web":
        run_web_server(port=args.port, site_url=args.site_url)
        return 0

    if not args.command:
        run_interactive(no_push=args.no_push, site_url=args.site_url)
        return 0

    try:
        if args.command == "list":
            print_product_table(load_products())
            return 0

        if args.command == "clear-demos":
            res = clear_demo_records(no_push=args.no_push)
            print(f"Removed {res['removed_count']} placeholder demo item(s). {res['deploy_msg']}")
            return 0

        if args.command == "add":
            res = add_product_record(
                title=args.title,
                amazon_url=args.url,
                image_input=args.image,
                number=args.number,
                featured=args.featured,
                clear_demos=args.clear_demos,
                no_push=args.no_push,
                site_url=args.site_url,
            )
            print_add_result(res)
            return 0

        if args.command == "edit":
            featured = True if args.featured_on else (False if args.featured_off else None)
            res = edit_product_record(
                args.number,
                title=args.title,
                amazon_url=args.url,
                image_input=args.image,
                featured=featured,
                no_push=args.no_push,
                site_url=args.site_url,
            )
            print(f"Updated #{res['product']['number']} — {res['product']['title']}")
            if res.get("url_warning"):
                print(f"[!] {res['url_warning']}")
            print(f"Deploy: {res['deploy_msg']}")
            print(f"Pinned comment: {res['comment']}")
            return 0

        if args.command == "delete":
            res = delete_product_record(args.number, no_push=args.no_push)
            print(f"Deleted #{res['removed']['number']} — {res['removed']['title']}")
            print(f"Deploy: {res['deploy_msg']}")
            return 0

    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
