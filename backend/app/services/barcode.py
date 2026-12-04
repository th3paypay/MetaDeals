"""Barcodes: read UPC/EAN/ISBN off a photo (zxing-cpp, no model), then name the product from free databases.

A barcode is an exact identity, so it beats any model guess: books (ISBN) from Open Library (Google Books as a backup), groceries from Open Food
Facts, everything else from UPCitemdb's free trial (100 lookups/day, counted here). Lookups are cached on disk for good
(products don't change), misses for a week. Nothing is invented: no hit means no product.
"""

import asyncio
import io
import json
import logging
import re
import time
from datetime import date
from pathlib import Path

import httpx
from PIL import Image, ImageOps

from ..config import get_settings
from . import http

log = logging.getLogger(__name__)
UPCITEMDB_DAILY = 95  # free trial allows 100/day; keep a margin
RETAIL = {"EAN13", "EAN8", "UPCA", "UPCE", "ISBN"}


def _cache_dir() -> Path:
    p = Path(get_settings().data_dir) / "cache" / "barcode"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _decode(photo: bytes) -> list[dict]:
    import zxingcpp

    img = ImageOps.exif_transpose(Image.open(io.BytesIO(photo))).convert("L")
    found: dict[str, dict] = {}
    # full frame, then the frame upscaled (glasses photos: barcodes are small)
    for im in (img, img.resize((img.width * 2, img.height * 2)) if max(img.size) < 2400 else None):
        if im is None:
            continue
        for r in zxingcpp.read_barcodes(im):
            fmt = r.format.name.replace("_", "").upper()
            code = r.text[1:] if fmt == "EAN13" and len(r.text) == 13 and r.text.startswith("0") else r.text  # = UPC-A
            if r.valid and fmt in RETAIL and code not in found:
                found[code] = {"code": code, "format": "UPCA" if len(code) == 12 else fmt}
        if found:
            break
    return list(found.values())


def is_isbn(code: str) -> bool:
    return len(code) == 13 and code[:3] in ("978", "979")


async def read(photo: bytes) -> list[dict]:
    try:
        return await asyncio.to_thread(_decode, photo)
    except Exception as e:  # a bad image must never break a scan
        log.warning("barcode decode failed: %s", e)
        return []


def _cached(code: str) -> dict | None:
    f = _cache_dir() / f"{code}.json"
    if not f.exists():
        return None
    d = json.loads(f.read_text())
    if d.get("product") is None and time.time() - d.get("at", 0) > 7 * 86400:
        return None  # retry misses after a week
    return d


def _store(code: str, product: dict | None) -> None:
    (_cache_dir() / f"{code}.json").write_text(json.dumps({"at": time.time(), "product": product}))


def _upcitemdb_budget() -> bool:
    f = _cache_dir() / "_upcitemdb_count.json"
    today = date.today().isoformat()
    d = json.loads(f.read_text()) if f.exists() else {}
    if d.get("day") != today:
        d = {"day": today, "n": 0}
    if d["n"] >= UPCITEMDB_DAILY:
        return False
    d["n"] += 1
    f.write_text(json.dumps(d))
    return True


async def _open_library_search(isbn: str) -> dict | None:
    """Open Library's search index (work-level records) is cleaner than its per-edition ISBN API."""
    r = await http.client().get("https://openlibrary.org/search.json", timeout=12,
                                params={"isbn": isbn, "fields": "title,subtitle,author_name,first_publish_year", "limit": 1})
    docs = r.json().get("docs") if r.status_code == 200 else None
    if not docs or not docs[0].get("title"):
        return None
    d = docs[0]
    return {"kind": "book", "title": d["title"] + (f": {d['subtitle']}" if d.get("subtitle") else ""),
            "brand": ", ".join(list(dict.fromkeys(d.get("author_name") or []))[:2]) or None,  # dedupe, keep order
            "model": None, "year": d.get("first_publish_year"), "category": "Books", "source": "Open Library"}


async def _google_books(isbn: str) -> dict | None:
    r = await http.client().get("https://www.googleapis.com/books/v1/volumes", params={"q": f"isbn:{isbn}"}, timeout=12)
    items = r.json().get("items") if r.status_code == 200 else None
    if not items:
        return None
    v = items[0].get("volumeInfo") or {}
    if not v.get("title"):
        return None
    title = v["title"] + (f": {v['subtitle']}" if v.get("subtitle") else "")
    return {"kind": "book", "title": title, "brand": ", ".join((v.get("authors") or [])[:2]) or None,
            "model": v.get("publisher"), "year": (v.get("publishedDate") or "")[:4] or None, "category": "Books",
            "source": "Google Books"}


async def _open_library(isbn: str) -> dict | None:
    r = await http.client().get("https://openlibrary.org/api/books",
                                params={"bibkeys": f"ISBN:{isbn}", "format": "json", "jscmd": "data"}, timeout=12)
    b = r.json().get(f"ISBN:{isbn}") if r.status_code == 200 else None
    if not b:
        return None
    authors = ", ".join(a["name"] for a in b.get("authors", [])[:2])
    return {"kind": "book", "title": b.get("title"), "brand": authors or None,
            "model": (b.get("publishers") or [{}])[0].get("name"), "year": b.get("publish_date"),
            "category": "Books", "source": "Open Library", "url": b.get("url")}


async def _open_food_facts(code: str) -> dict | None:
    r = await http.client().get(f"https://world.openfoodfacts.org/api/v2/product/{code}.json",
                                params={"fields": "product_name,brands,quantity,categories"}, timeout=12,
                                headers={"User-Agent": "CardScout/1.0 (personal use)"})
    d = r.json() if r.status_code == 200 else {}
    p = d.get("product") if d.get("status") == 1 else None
    if not p or not p.get("product_name"):
        return None
    return {"kind": "food", "title": " ".join(x for x in (p.get("product_name"), p.get("quantity")) if x),
            "brand": (p.get("brands") or "").split(",")[0].strip() or None, "model": None,
            "category": (p.get("categories") or "").split(",")[0].strip() or "Food", "source": "Open Food Facts"}


async def _upcitemdb(code: str) -> dict | None:
    if not _upcitemdb_budget():
        log.info("UPCitemdb daily budget used up; skipping %s", code)
        return None
    r = await http.client().get("https://api.upcitemdb.com/prod/trial/lookup", params={"upc": code}, timeout=12)
    items = r.json().get("items") if r.status_code == 200 else None
    if not items:
        return None
    it = items[0]
    return {"kind": "product", "title": it.get("title"), "brand": it.get("brand") or None, "model": it.get("model") or None,
            "category": (it.get("category") or "").split(">")[-1].strip() or None, "source": "UPCitemdb"}


async def lookup(code: str) -> dict | None:
    """Product for a barcode, or None. Never raises."""
    if not re.fullmatch(r"\d{8,14}", code or ""):
        return None
    hit = _cached(code)
    if hit is not None:
        return hit["product"]
    product = None
    try:
        if is_isbn(code):  # the search index first: some per-edition ISBN records are wrong
            product = await _open_library_search(code) or await _google_books(code) or await _open_library(code)
        if product is None:
            product = await _open_food_facts(code)
        if product is None:
            product = await _upcitemdb(code)
    except (httpx.HTTPError, ValueError) as e:
        log.warning("barcode lookup %s failed: %s", code, e)
        return None  # don't cache network trouble
    if product:
        product = {**product, "code": code}
    _store(code, product)
    return product


async def identify(photo: bytes) -> dict | None:
    """First readable retail barcode in the photo and its product: {"code", "format", "product"|None}."""
    codes = await read(photo)
    if not codes:
        return None
    first = codes[0]
    return {**first, "product": await lookup(first["code"])}
