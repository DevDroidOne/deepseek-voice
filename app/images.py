"""Find and download a reference image for the study board (Wikimedia/Wikipedia/Openverse)."""
from __future__ import annotations

import hashlib
import html
import io
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
from PIL import Image

from .config import BOARD_IMAGES_DIR

log = logging.getLogger("dsv.images")

UA = "DeepSeekVoiceStudy/0.1 (local personal study assistant; image lookup)"
TIMEOUT = 20


class ImageError(RuntimeError):
    pass


@dataclass
class ImageResult:
    query: str
    title: str
    path: str
    page_url: str
    credit: str
    width: int
    height: int
    source: str


def _clean_html(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = html.unescape(s)
    return " ".join(s.split())


def _extmeta(meta: dict[str, Any], key: str) -> str:
    v = meta.get(key) or {}
    if isinstance(v, dict):
        return _clean_html(str(v.get("value") or ""))
    return ""


def _candidates_commons(query: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for attempt in range(3):
        try:
            r = requests.get(
                "https://commons.wikimedia.org/w/api.php",
                params={
                    "action": "query", "generator": "search", "gsrsearch": f"filetype:bitmap {query}",
                    "gsrnamespace": 6, "gsrlimit": 8, "prop": "imageinfo",
                    "iiprop": "url|mime|extmetadata|size", "iiurlwidth": 1280, "format": "json",
                },
                headers={"User-Agent": UA}, timeout=TIMEOUT,
            )
            data = r.json()
        except Exception as e:
            log.debug("commons request failed: %s", e)
            data = {}
        if data.get("error"):
            # CirrusSearch sometimes returns 'too busy'; retry after a short pause
            time.sleep(0.6 + attempt * 0.7)
            continue
        pages = ((data.get("query") or {}).get("pages") or {})
        ranked = sorted(pages.values(), key=lambda p: p.get("index", 999))
        for p in ranked:
            ii = (p.get("imageinfo") or [{}])[0]
            mime = (ii.get("mime") or "").lower()
            if mime not in ("image/jpeg", "image/png", "image/webp"):
                continue
            url = ii.get("thumburl") or ii.get("url")
            if not url:
                continue
            em = ii.get("extmetadata") or {}
            title = re.sub(r"^File:", "", p.get("title", "image"))
            artist = _extmeta(em, "Artist")
            lic = _extmeta(em, "LicenseShortName")
            credit = " / ".join(x for x in (artist, lic, "Wikimedia Commons") if x)
            out.append({
                "title": title, "image_url": url, "page_url": ii.get("descriptionurl") or "",
                "credit": credit, "source": "Wikimedia Commons",
            })
        return out
    return out


def _candidates_wikipedia(query: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    headers = {"User-Agent": UA}
    title: str | None = None
    # 1) direct title (handles redirects like "Newton's cradle" -> "Newton's cradle")
    try:
        r = requests.get("https://en.wikipedia.org/w/api.php", params={
            "action": "query", "titles": query, "redirects": 1, "prop": "pageimages",
            "piprop": "thumbnail|name", "pithumbsize": 1280, "format": "json",
        }, headers=headers, timeout=TIMEOUT)
        pages = (r.json().get("query") or {}).get("pages") or {}
        for p in pages.values():
            if "missing" not in p and p.get("thumbnail"):
                title = p.get("title")
                break
    except Exception:
        pass
    # 2) search for the closest article
    if title is None:
        try:
            r = requests.get("https://en.wikipedia.org/w/api.php", params={
                "action": "query", "list": "search", "srsearch": query, "srlimit": 1, "format": "json",
            }, headers=headers, timeout=TIMEOUT)
            hits = (r.json().get("query") or {}).get("search") or []
            if hits:
                title = hits[0]["title"]
        except Exception:
            pass
    if not title:
        return out
    try:
        r = requests.get("https://en.wikipedia.org/w/api.php", params={
            "action": "query", "titles": title, "prop": "pageimages|info",
            "piprop": "thumbnail|original", "pithumbsize": 1280,
            "inprop": "url", "format": "json",
        }, headers=headers, timeout=TIMEOUT)
        pages = (r.json().get("query") or {}).get("pages") or {}
        for p in pages.values():
            thumb = p.get("thumbnail") or {}
            orig = p.get("original") or {}
            url = orig.get("source") if str(orig.get("source", "")).lower().endswith((".jpg", ".jpeg", ".png", ".webp")) else thumb.get("source")
            if not url:
                continue
            if str(url).lower().endswith(".svg"):
                continue
            out.append({
                "title": title, "image_url": url,
                "page_url": p.get("fullurl") or f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}",
                "credit": "Wikimedia Commons / Wikipedia", "source": "Wikipedia",
            })
    except Exception:
        pass
    return out


def _candidates_openverse(query: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    try:
        r = requests.get("https://api.openverse.org/v1/images/", params={
            "q": query, "page_size": 6, "mature": "false",
        }, headers={"User-Agent": UA}, timeout=TIMEOUT)
        if r.status_code != 200:
            return out
        for item in (r.json().get("results") or []):
            url = item.get("url") or item.get("thumbnail")
            if not url:
                continue
            out.append({
                "title": item.get("title") or query,
                "image_url": url,
                "page_url": item.get("foreign_landing_url") or item.get("detail_url") or "",
                "credit": " / ".join(x for x in (item.get("creator") or "", item.get("license") or "", "Openverse") if x),
                "source": "Openverse",
            })
    except Exception:
        pass
    return out


def _download_image(url: str, path: Path, max_side: int = 1100) -> tuple[int, int]:
    headers = {"User-Agent": UA, "Accept": "image/jpeg,image/png,image/webp;q=0.9,*/*;q=0.2"}
    r = requests.get(url, headers=headers, timeout=30, stream=True)
    if r.status_code != 200:
        raise ImageError(f"download failed (HTTP {r.status_code})")
    data = bytearray()
    for chunk in r.iter_content(65536):
        if not chunk:
            continue
        data.extend(chunk)
        if len(data) > 12 * 1024 * 1024:
            raise ImageError("image is too large")
    try:
        im = Image.open(io.BytesIO(bytes(data)))
        im.load()
    except Exception as e:
        raise ImageError(f"not a readable image: {e}") from e
    if im.mode in ("RGBA", "LA", "P"):
        bg = Image.new("RGB", im.size, (255, 255, 255))
        im2 = im.convert("RGBA")
        bg.paste(im2, mask=im2.split()[-1])
        im = bg
    elif im.mode != "RGB":
        im = im.convert("RGB")
    im.thumbnail((max_side, max_side), Image.LANCZOS)
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, "JPEG", quality=86, optimize=True)
    return im.size


def find_image(query: str, *, cache_dir: Path | None = None) -> ImageResult:
    """Search for a reference image, download the first usable one, and describe credit."""
    query = " ".join((query or "").split())
    if not query:
        raise ImageError("Empty image search query.")
    cache_dir = Path(cache_dir) if cache_dir else BOARD_IMAGES_DIR
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(query.lower().encode("utf-8")).hexdigest()[:16]
    path = cache_dir / f"{key}.jpg"
    meta_path = cache_dir / f"{key}.json"
    # Reuse a previously downloaded image for the same query.
    if path.is_file() and meta_path.is_file():
        try:
            import json
            m = json.loads(meta_path.read_text(encoding="utf-8"))
            with Image.open(path) as im:
                w, h = im.size
            return ImageResult(query=query, title=m["title"], path=str(path), page_url=m.get("page_url", ""),
                               credit=m.get("credit", ""), width=w, height=h, source=m.get("source", ""))
        except Exception:
            pass

    candidates: list[dict[str, str]] = []
    tried: set[str] = set()
    for finder in (_candidates_commons, _candidates_wikipedia, _candidates_openverse):
        try:
            for c in finder(query):
                if c["image_url"] not in tried:
                    tried.add(c["image_url"])
                    candidates.append(c)
        except Exception as e:
            log.debug("%s failed: %s", finder.__name__, e)
        if candidates:
            # try sources in order but stop once one downloads
            for c in candidates:
                try:
                    w, h = _download_image(c["image_url"], path)
                    import json
                    meta_path.write_text(json.dumps({
                        "title": c["title"], "page_url": c["page_url"], "credit": c["credit"], "source": c["source"],
                    }, ensure_ascii=False), encoding="utf-8")
                    return ImageResult(query=query, title=c["title"], path=str(path), page_url=c["page_url"],
                                       credit=c["credit"], width=w, height=h, source=c["source"])
                except Exception as e:
                    log.warning("image candidate failed (%s): %s", c["image_url"][:80], e)
            candidates.clear()
    raise ImageError(f"No usable reference image found for “{query}”.")
