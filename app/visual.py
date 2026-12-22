"""Study Board data model: validate visual sub-agent JSON, resolve images, keep page history."""
from __future__ import annotations

import base64
import io
import json
import logging
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from PIL import Image

from .config import DATA_DIR
from .images import ImageError, find_image

log = logging.getLogger("dsv.visual")

CANVAS_W, CANVAS_H = 800, 500
COLORS = {"blue", "red", "green", "orange", "violet", "gray", "black"}
BOARD_STATE_PATH = DATA_DIR / "board.json"
MAX_PAGES = 12


class VisualError(RuntimeError):
    pass


def _num(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
        if x != x or x in (float("inf"), float("-inf")):
            return default
        return x
    except Exception:
        return default


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _color(v: Any) -> str:
    c = str(v or "black").strip().lower()
    return c if c in COLORS else "black"


def _short(v: Any, limit: int = 160) -> str:
    s = " ".join(str(v or "").split())
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def extract_json_object(text: str) -> dict[str, Any]:
    """Pull the visual agent's JSON object out of its reply, tolerating fences/prose."""
    raw = (text or "").strip()
    if not raw:
        raise VisualError("The visual agent returned an empty reply.")
    # strip markdown fences
    raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\s*```\s*$", "", raw)
    candidates: list[str] = [raw]
    a, b = raw.find("{"), raw.rfind("}")
    if a >= 0 and b > a:
        candidates.append(raw[a:b + 1])
    last_err: Exception | None = None
    for cand in candidates:
        for loader in (json.loads, _repair_json):
            if loader is None:
                continue
            try:
                obj = loader(cand)
                if isinstance(obj, dict):
                    return obj
            except Exception as e:
                last_err = e
    raise VisualError(f"Could not parse the visual JSON: {last_err}")


def _repair_json(s: str):
    try:
        from json_repair import repair_json
        obj = repair_json(s, return_objects=True)
        return obj
    except Exception:
        return None


def _norm_formula(card: dict[str, Any]) -> dict[str, Any] | None:
    latex_raw = card.get("latex") or card.get("formula") or card.get("formulas") or []
    if isinstance(latex_raw, str):
        latex_raw = [latex_raw]
    if not isinstance(latex_raw, list):
        return None
    latex: list[str] = []
    for item in latex_raw[:5]:
        s = str(item or "").strip()
        s = re.sub(r"^\$+|\$+$", "", s).strip()
        s = re.sub(r"^\\\[|\\\]$", "", s).strip()
        s = re.sub(r"^\\\(|\\\)$", "", s).strip()
        if s:
            latex.append(s[:500])
    caption = _short(
        card.get("caption") or card.get("note") or card.get("notes")
        or card.get("description") or "", 280
    )
    if not latex and not caption:
        return None
    out: dict[str, Any] = {"type": "formula", "title": _short(card.get("title") or "Formula", 90),
                           "latex": latex, "caption": caption}
    return out


def _norm_diagram(card: dict[str, Any]) -> dict[str, Any] | None:
    elems_raw = card.get("elements")
    if not isinstance(elems_raw, list):
        return None
    elems: list[dict[str, Any]] = []
    for el in elems_raw:
        if not isinstance(el, dict):
            continue
        kind = str(el.get("kind") or el.get("type") or "").strip().lower()
        if kind in ("rect", "rectangle", "box", "ellipse", "circle", "oval", "diamond", "decision"):
            shape = {"rect": "rectangle", "box": "rectangle", "circle": "ellipse", "oval": "ellipse",
                     "decision": "diamond"}.get(kind, kind)
            if shape not in ("rectangle", "ellipse", "diamond"):
                shape = "rectangle"
            x = _clamp(_num(el.get("x"), 100), 0, CANVAS_W - 30)
            y = _clamp(_num(el.get("y"), 100), 0, CANVAS_H - 24)
            w = _clamp(_num(el.get("w", el.get("width")), 120), 24, CANVAS_W - x)
            h = _clamp(_num(el.get("h", el.get("height")), 60), 20, CANVAS_H - y)
            elems.append({"kind": "box", "shape": shape, "x": round(x, 1), "y": round(y, 1),
                          "w": round(w, 1), "h": round(h, 1),
                          "text": _short(el.get("text") or el.get("label") or "", 70),
                          "color": _color(el.get("color"))})
        elif kind in ("arrow", "line"):
            frm = el.get("from") or []
            to = el.get("to") or []
            if not (isinstance(frm, (list, tuple)) and len(frm) >= 2 and isinstance(to, (list, tuple)) and len(to) >= 2):
                # also accept x1,y1,x2,y2
                if all(k in el for k in ("x1", "y1", "x2", "y2")):
                    frm, to = [el["x1"], el["y1"]], [el["x2"], el["y2"]]
                else:
                    continue
            x1, y1 = _clamp(_num(frm[0]), 0, CANVAS_W), _clamp(_num(frm[1]), 0, CANVAS_H)
            x2, y2 = _clamp(_num(to[0]), 0, CANVAS_W), _clamp(_num(to[1]), 0, CANVAS_H)
            if abs(x2 - x1) + abs(y2 - y1) < 6:
                continue
            item: dict[str, Any] = {"kind": kind, "from": [round(x1, 1), round(y1, 1)],
                                    "to": [round(x2, 1), round(y2, 1)], "color": _color(el.get("color"))}
            label = _short(el.get("text") or el.get("label") or "", 40)
            if label:
                item["label"] = label
            if el.get("dashed") or el.get("style") == "dashed":
                item["dashed"] = True
            elems.append(item)
        elif kind in ("curve", "polyline", "path"):
            pts_raw = el.get("points")
            if not isinstance(pts_raw, list):
                continue
            pts: list[list[float]] = []
            for p in pts_raw[:30]:
                if isinstance(p, (list, tuple)) and len(p) >= 2:
                    pts.append([round(_clamp(_num(p[0]), 0, CANVAS_W), 1), round(_clamp(_num(p[1]), 0, CANVAS_H), 1)])
            if len(pts) < 2:
                continue
            label = _short(el.get("text") or el.get("label") or "", 40)
            item = {"kind": "curve", "points": pts, "color": _color(el.get("color"))}
            if label:
                item["label"] = label
            elems.append(item)
        elif kind == "text":
            text = _short(el.get("text") or el.get("label") or "", 90)
            if not text:
                continue
            size = str(el.get("size") or "m").lower()
            if size not in ("s", "m", "l"):
                size = "m"
            elems.append({"kind": "text", "x": round(_clamp(_num(el.get("x"), 100), 0, CANVAS_W - 10), 1),
                          "y": round(_clamp(_num(el.get("y"), 100), 0, CANVAS_H - 10), 1),
                          "text": text, "size": size, "color": _color(el.get("color"))})
        if len(elems) >= 70:
            break
    if not elems:
        return None
    return {"type": "diagram", "title": _short(card.get("title") or "Sketch", 90),
            "caption": _short(card.get("caption") or "", 300),
            "width": CANVAS_W, "height": CANVAS_H, "elements": elems}


def _norm_image(card: dict[str, Any], query_fallback: str) -> dict[str, Any] | None:
    q = _short(card.get("query") or card.get("search") or card.get("search_query") or query_fallback, 140)
    if not q:
        return None
    out: dict[str, Any] = {"type": "image", "title": _short(card.get("title") or "Reference image", 90),
                           "query": q, "caption": _short(card.get("caption") or "", 320)}
    try:
        res = find_image(q)
        out.update({"image_path": res.path, "credit": res.credit, "page_url": res.page_url,
                    "source": res.source, "image_title": res.title, "img_w": res.width, "img_h": res.height})
    except ImageError as e:
        out["error"] = str(e)
    return out


def normalize_visual_page(raw: dict[str, Any], *, query: str, board_store: "BoardStore | None" = None) -> dict[str, Any]:
    title = _short(raw.get("title") or raw.get("heading") or "Study board", 100)
    cards_raw = raw.get("cards")
    if cards_raw is None and any(k in raw for k in ("type", "latex", "elements")):
        cards_raw = [raw]
    if not isinstance(cards_raw, list):
        raise VisualError("The visual reply had no 'cards' list.")
    cards: list[dict[str, Any]] = []
    errors: list[str] = []
    for c in cards_raw[:8]:
        if not isinstance(c, dict):
            continue
        typ = str(c.get("type") or "").strip().lower()
        if typ in ("formula", "equation", "math", "latex"):
            card = _norm_formula(c)
        elif typ in ("diagram", "sketch", "drawing", "excalidraw"):
            card = _norm_diagram(c)
        elif typ in ("image", "picture", "photo"):
            card = _norm_image(c, query)
            if card and card.get("error"):
                errors.append(card["error"])
        else:
            # sniff fields when the type is missing
            if "elements" in c:
                card = _norm_diagram(c)
            elif "latex" in c or "formula" in c:
                card = _norm_formula(c)
            else:
                card = None
        if card is not None:
            cards.append(card)
        if len(cards) >= 8:
            break
    if not cards:
        raise VisualError(errors[0] if errors else "The visual reply contained no usable cards.")
    return {
        "id": "vis_" + uuid.uuid4().hex[:10],
        "title": title, "query": query, "created": time.time(), "cards": cards,
        "errors": errors,
    }


def image_data_url(path: str | Path, *, max_w: int = 960, quality: int = 82) -> str:
    try:
        with Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((max_w, max_w), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=quality, optimize=True)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return ""


class BoardStore:
    """Thread-safe Study Board history, persisted as JSON."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else BOARD_STATE_PATH
        self._lock = threading.RLock()
        self.pages: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            pages = raw.get("pages", [])
            if isinstance(pages, list):
                self.pages = pages[:MAX_PAGES]
        except Exception:
            self.pages = []

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"pages": self.pages}, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
        except Exception as e:
            log.warning("could not save board history: %s", e)

    def add_page(self, page: dict[str, Any]) -> None:
        with self._lock:
            self.pages.insert(0, page)
            self.pages = self.pages[:MAX_PAGES]
            self._save()

    def delete_page(self, page_id: str) -> bool:
        with self._lock:
            before = len(self.pages)
            self.pages = [p for p in self.pages if p.get("id") != page_id]
            if len(self.pages) != before:
                self._save()
                return True
            return False

    def restore(self, pages: list[dict[str, Any]]) -> None:
        with self._lock:
            self.pages = [dict(p) for p in (pages or []) if isinstance(p, dict)][:MAX_PAGES]
            self._save()

    def replace_page(self, page_id: str, page: dict[str, Any]) -> dict[str, Any]:
        """Replace an existing page in place (same id, bumped version) or add it."""
        with self._lock:
            for i, old in enumerate(self.pages):
                if old.get("id") == page_id:
                    new = dict(page)
                    new["id"] = page_id
                    new["created"] = old.get("created", page.get("created", time.time()))
                    new["version"] = int(old.get("version", 1)) + 1
                    new["updated"] = time.time()
                    self.pages[i] = new
                    self._save()
                    return new
            page = dict(page)
            page.setdefault("version", 1)
            self.pages.insert(0, page)
            self.pages = self.pages[:MAX_PAGES]
            self._save()
            return page

    def clear(self) -> None:
        with self._lock:
            self.pages = []
            self._save()

    def payload(self, active_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            pages = []
            for p in self.pages:
                cards = []
                for c in p.get("cards", []):
                    c2 = dict(c)
                    if c2.get("type") == "image" and c2.get("image_path"):
                        c2["data_url"] = image_data_url(c2["image_path"])
                    cards.append(c2)
                pages.append({"id": p["id"], "title": p.get("title", "Study board"),
                              "query": p.get("query", ""), "created": p.get("created", 0),
                              "version": int(p.get("version", 1)), "cards": cards})
            if pages:
                active = active_id if active_id and any(p["id"] == active_id for p in pages) else pages[0]["id"]
            else:
                active = None
            return {"pages": pages, "activeId": active}


# ------------------------------------------------------------------ diagram layout checks
_TEXT_FS = {"s": 15, "m": 19, "l": 25}
_MARGIN = 2.0


def _text_rect(x: float, y: float, text: str, fs: float) -> tuple[float, float, float, float]:
    w = max(8.0, len(str(text)) * 0.56 * fs + 2.0)
    h = fs * 1.15
    return (float(x), float(y), float(x) + w, float(y) + h)


def _label_entries(card: dict[str, Any]) -> list[dict[str, Any]]:
    """Approximate label boxes the same way board/src/main.jsx places them."""
    W = float(card.get("width") or CANVAS_W)
    H = float(card.get("height") or CANVAS_H)
    entries: list[dict[str, Any]] = []
    for el in card.get("elements", []) or []:
        kind = el.get("kind")
        if kind == "text" and el.get("text"):
            fs = _TEXT_FS.get(str(el.get("size") or "m"), 19)
            entries.append({"el": el, "kind": "text", "text": str(el["text"]),
                            "rect": _text_rect(_num(el.get("x")), _num(el.get("y")), el["text"], fs),
                            "movable": True})
        elif kind in ("arrow", "line") and el.get("label"):
            frm = el.get("from") or [0, 0]
            to = el.get("to") or [0, 0]
            x1, y1, x2, y2 = _num(frm[0]), _num(frm[1]), _num(to[0]), _num(to[1])
            dx, dy = x2 - x1, y2 - y1
            length = (dx * dx + dy * dy) ** 0.5 or 1.0
            ox, oy = (-dy / length) * 16, (dx / length) * 16
            lx = (x1 + x2) / 2 + (ox if dx >= 0 else -ox)
            ly = (y1 + y2) / 2 + (oy if dy >= 0 else -oy)
            lx, ly = max(8.0, lx), max(8.0, ly)
            entries.append({"el": el, "kind": "arrow", "text": str(el["label"]),
                            "rect": _text_rect(lx, ly, el["label"], 16),
                            "movable": False})
        elif kind == "curve" and el.get("label"):
            pts = el.get("points") or []
            if len(pts) >= 2:
                mid = pts[len(pts) // 2]
                lx, ly = _num(mid[0]) + 10, _num(mid[1]) - 24
                entries.append({"el": el, "kind": "curve", "text": str(el["label"]),
                                "rect": _text_rect(lx, ly, el["label"], 16),
                                "movable": False})
        elif kind == "box" and el.get("text"):
            bx, by = _num(el.get("x")), _num(el.get("y"))
            bw, bh = _num(el.get("w"), 120), _num(el.get("h"), 60)
            fs = 17
            w = max(8.0, len(str(el["text"])) * 0.56 * fs + 2.0)
            h = fs * 1.15
            rx, ry = bx + (bw - w) / 2, by + (bh - h) / 2
            entries.append({"el": el, "kind": "box", "text": str(el["text"]),
                            "rect": (rx, ry, rx + w, ry + h), "movable": False})
    return entries


def _off_canvas(el: dict[str, Any], W: float, H: float) -> bool:
    kind = el.get("kind")
    if kind == "box":
        x, y = _num(el.get("x")), _num(el.get("y"))
        w, h = _num(el.get("w")), _num(el.get("h"))
        return x < 0 or y < 0 or x + w > W or y + h > H
    if kind in ("arrow", "line"):
        frm, to = el.get("from") or [], el.get("to") or []
        if len(frm) < 2 or len(to) < 2:
            return False
        pts = [frm, to]
    elif kind == "curve":
        pts = el.get("points") or []
    elif kind == "text":
        return _num(el.get("x")) < 0 or _num(el.get("y")) < 0
    else:
        return False
    for p in pts:
        if not isinstance(p, (list, tuple)) or len(p) < 2:
            continue
        if _num(p[0]) < 0 or _num(p[1]) < 0 or _num(p[0]) > W or _num(p[1]) > H:
            return True
    return False


def _overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    ix = min(a[2], b[2]) - max(a[0], b[0])
    iy = min(a[3], b[3]) - max(a[1], b[1])
    return ix > 3.0 and iy > 3.0


def diagram_issues(card: dict[str, Any]) -> list[str]:
    """Deterministically find off-canvas elements and overlapping labels in a diagram card."""
    if not isinstance(card, dict) or card.get("type") != "diagram":
        return []
    W = float(card.get("width") or CANVAS_W)
    H = float(card.get("height") or CANVAS_H)
    issues: list[str] = []
    for el in card.get("elements", []) or []:
        if _off_canvas(el, W, H):
            issues.append(f"{el.get('kind') or 'element'} is off the canvas")
    entries = _label_entries(card)
    for ent in entries:
        x0, y0, x1, y1 = ent["rect"]
        if x0 < 0 or y0 < 0 or x1 > W or y1 > H:
            issues.append(f"label '{_short(ent['text'], 24)}' is off the canvas")
    for i in range(len(entries)):
        for j in range(i + 1, len(entries)):
            if _overlap(entries[i]["rect"], entries[j]["rect"]):
                issues.append(
                    f"labels '{_short(entries[i]['text'], 18)}' and "
                    f"'{_short(entries[j]['text'], 18)}' overlap"
                )
    return issues


def nudge_diagram(card: dict[str, Any]) -> bool:
    """Cheap deterministic layout fix: move/clamp free text labels away from overlaps."""
    if not isinstance(card, dict) or card.get("type") != "diagram":
        return False
    W = float(card.get("width") or CANVAS_W)
    H = float(card.get("height") or CANVAS_H)
    changed = False
    # Clamp text labels back inside the canvas.
    for ent in _label_entries(card):
        if ent["kind"] != "text":
            continue
        el = ent["el"]
        x0, y0, x1, y1 = ent["rect"]
        w, h = x1 - x0, y1 - y0
        nx = min(max(_num(el.get("x")), 4.0), max(4.0, W - w - 4.0))
        ny = min(max(_num(el.get("y")), 4.0), max(4.0, H - h - 4.0))
        if abs(nx - _num(el.get("x"))) > 0.5 or abs(ny - _num(el.get("y"))) > 0.5:
            el["x"], el["y"] = round(nx, 1), round(ny, 1)
            changed = True
    # Push overlapping free text labels apart (down/right/up/left, first free spot).
    for _ in range(24):
        entries = _label_entries(card)
        pair = None
        for i in range(len(entries)):
            for j in range(i + 1, len(entries)):
                if _overlap(entries[i]["rect"], entries[j]["rect"]):
                    pair = (i, j)
                    break
            if pair:
                break
        if not pair:
            break
        i, j = pair
        a, b = entries[i], entries[j]
        mover = a if a["movable"] else (b if b["movable"] else None)
        if mover is None:
            break
        other = b if mover is a else a
        x0, y0, x1, y1 = mover["rect"]
        w, h = x1 - x0, y1 - y0
        ox0, oy0, ox1, oy1 = other["rect"]
        candidates = [
            (ox0, oy1 + 6.0), (ox1 + 6.0, oy0), (ox0, oy0 - h - 6.0),
            (ox0 - w - 6.0, oy0), (x0, y0 + h + 6.0), (x0 + w + 6.0, y0),
        ]
        moved = False
        for cx, cy in candidates:
            cx = min(max(cx, 4.0), max(4.0, W - w - 4.0))
            cy = min(max(cy, 4.0), max(4.0, H - h - 4.0))
            cand_rect = (cx, cy, cx + w, cy + h)
            if any(_overlap(cand_rect, e["rect"]) for e in entries if e is not mover):
                continue
            mover["el"]["x"], mover["el"]["y"] = round(cx, 1), round(cy, 1)
            changed = True
            moved = True
            break
        if not moved:
            break
    return changed
