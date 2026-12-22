"""Study library: import PDFs/notes, chunk them, and retrieve relevant passages (BM25)."""
from __future__ import annotations

import json
import math
import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from rank_bm25 import BM25Plus

from .config import DATA_DIR, DOC_FILES_DIR

SUPPORTED_EXTS = {".pdf", ".txt", ".md", ".markdown", ".tex", ".rst", ".org"}

_STOP = {
    "a", "an", "the", "and", "or", "but", "if", "then", "else", "of", "to", "in", "on", "at", "by",
    "for", "with", "from", "as", "is", "are", "was", "were", "be", "been", "being", "am", "do", "does",
    "did", "have", "has", "had", "i", "you", "he", "she", "it", "we", "they", "me", "him", "her", "us",
    "them", "my", "your", "his", "its", "our", "their", "this", "that", "these", "those", "what",
    "which", "who", "whom", "whose", "when", "where", "why", "how", "can", "could", "would", "should",
    "will", "shall", "may", "might", "must", "not", "no", "yes", "so", "than", "too", "very", "just",
    "about", "into", "over", "under", "again", "there", "here", "all", "any", "both", "each", "few",
    "more", "most", "other", "some", "such", "only", "own", "same", "also", "up", "down", "out", "off",
}


class DocError(RuntimeError):
    pass


@dataclass
class RetrievedChunk:
    doc_id: str
    doc_title: str
    page: int | None
    text: str
    score: float = 0.0
    chunk_idx: int = 0


def _tokenize(text: str) -> list[str]:
    toks = re.findall(r"[a-z0-9]+", text.lower())
    return [t for t in toks if len(t) >= 2 and t not in _STOP and not t.isdigit()]


def _norm_ws(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _extract_pdf(path: Path) -> tuple[str, list[tuple[int, str]], int]:
    try:
        import pymupdf  # type: ignore
    except Exception as e:  # pragma: no cover
        raise DocError("PDF support needs PyMuPDF (pip install pymupdf).") from e
    try:
        doc = pymupdf.open(str(path))
    except Exception as e:
        raise DocError(f"Could not open PDF: {e}") from e
    pages: list[tuple[int, str]] = []
    empty = 0
    try:
        meta_title = (doc.metadata or {}).get("title") or ""
        for i, page in enumerate(doc, start=1):
            try:
                txt = page.get_text("text", sort=True) or ""
            except Exception:
                txt = page.get_text("text") or ""
            txt = _norm_ws(txt)
            if len(txt) < 20:
                empty += 1
            else:
                pages.append((i, txt))
    finally:
        try:
            doc.close()
        except Exception:
            pass
    title = _norm_ws(meta_title) if 2 <= len(meta_title.strip()) <= 160 else path.stem.replace("_", " ").strip()
    return title or path.stem, pages, empty


def _extract_text(path: Path) -> tuple[str, list[tuple[int, str]], int]:
    raw = path.read_bytes()
    text = None
    for enc in ("utf-8", "utf-16", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except Exception:
            continue
    if text is None:
        raise DocError("Could not decode this text file.")
    parts = text.split("\f") if "\f" in text else [text]
    pages = [(i + 1, _norm_ws(part)) for i, part in enumerate(parts) if _norm_ws(part)]
    return path.stem.replace("_", " ").strip(), pages, 0


def extract_pages(path: str | Path) -> tuple[str, list[tuple[int, str]], int]:
    path = Path(path)
    if not path.is_file():
        raise DocError(f"File not found: {path}")
    ext = path.suffix.lower()
    if ext == ".pdf":
        return _extract_pdf(path)
    if ext in SUPPORTED_EXTS:
        return _extract_text(path)
    raise DocError(f"Unsupported file type {ext or '(none)'} — add a PDF, .txt, .md, .tex, .rst, or .org file.")


def _split_long(text: str, limit: int) -> list[str]:
    """Split a too-long paragraph at sentence boundaries, then whitespace."""
    out: list[str] = []
    while len(text) > limit:
        window = text[:limit]
        cut = -1
        for sep in (". ", "? ", "! ", "; ", ": ", ", "):
            p = window.rfind(sep)
            if p > limit * 0.45:
                cut = p + len(sep)
                break
        if cut <= 0:
            cut = window.rfind(" ")
        if cut <= limit * 0.3:
            cut = limit
        piece, text = text[:cut].strip(), text[cut:].strip()
        if piece:
            out.append(piece)
    if text.strip():
        out.append(text.strip())
    return out


def chunk_pages(pages: Iterable[tuple[int | None, str]], *, chunk_chars: int = 1150, overlap_chars: int = 140) -> list[dict[str, Any]]:
    """Pack paragraphs into page-tagged chunks; chunks never span pages."""
    chunks: list[dict[str, Any]] = []
    for page_no, text in pages:
        buf = ""
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        for para in paragraphs:
            para = re.sub(r"\s*\n\s*", " ", para).strip()
            if not para:
                continue
            for piece in _split_long(para, chunk_chars):
                if not buf:
                    buf = piece
                elif len(buf) + 2 + len(piece) <= chunk_chars:
                    buf = buf + "\n\n" + piece
                else:
                    chunks.append({"text": buf, "page": page_no, "idx": len(chunks)})
                    tail = buf[-overlap_chars:] if overlap_chars > 0 else ""
                    if tail and " " in tail:
                        tail = tail[tail.find(" ") + 1:]
                    else:
                        tail = ""
                    buf = (tail + "\n\n" if tail else "") + piece
        if buf.strip():
            chunks.append({"text": buf, "page": page_no, "idx": len(chunks)})
    return chunks


def _chunk_page(chunk: dict[str, Any]) -> int | None:
    """Page metadata from a stored chunk; None when an older import has none."""
    raw = chunk.get("page")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        page = int(raw)
    except Exception:
        return None
    return page if page > 0 else None


class DocStore:
    def __init__(self, library_path: Path | None = None, files_dir: Path | None = None) -> None:
        self.library_path = Path(library_path) if library_path else DATA_DIR / "docs" / "library.json"
        self.files_dir = Path(files_dir) if files_dir else DOC_FILES_DIR
        self.files_dir.mkdir(parents=True, exist_ok=True)
        self.library_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._docs: list[dict[str, Any]] = []
        self._bm25: BM25Plus | None = None
        self._bm25_chunks: list[tuple[dict[str, Any], int, dict[str, Any]]] = []
        self._load()

    # ------------------------------------------------------------------ persistence
    def _load(self) -> None:
        try:
            raw = json.loads(self.library_path.read_text(encoding="utf-8"))
            self._docs = list(raw.get("docs", []))
        except Exception:
            self._docs = []
        self._rebuild_index()

    def _save(self) -> None:
        tmp = self.library_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"docs": self._docs}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.library_path)

    def _rebuild_index(self) -> None:
        corpus: list[list[str]] = []
        entries: list[tuple[dict[str, Any], int, dict[str, Any]]] = []
        for doc in self._docs:
            for chunk in doc.get("chunks", []):
                toks = _tokenize(chunk.get("text", "") + " " + doc.get("title", ""))
                if not toks:
                    toks = ["empty"]
                corpus.append(toks)
                entries.append((doc, int(chunk.get("idx", len(entries))), chunk))
        self._bm25_chunks = entries
        self._bm25 = BM25Plus(corpus) if corpus else None

    # ------------------------------------------------------------------ library ops
    def list_docs(self) -> list[dict[str, Any]]:
        with self._lock:
            out = []
            for d in self._docs:
                out.append({
                    "id": d["id"], "title": d["title"], "source_name": d.get("source_name", ""),
                    "ext": d.get("ext", ""), "pages": d.get("pages", 0), "chunks": len(d.get("chunks", [])),
                    "chars": d.get("chars", 0), "added": d.get("added", 0), "empty_pages": d.get("empty_pages", 0),
                })
            return out

    @property
    def has_docs(self) -> bool:
        with self._lock:
            return bool(self._docs)

    def add_document(self, path: str | Path, *, copy: bool = True) -> dict[str, Any]:
        path = Path(path).expanduser()
        ext = path.suffix.lower()
        if ext not in SUPPORTED_EXTS:
            raise DocError(f"{path.name}: only PDF, .txt, .md, .tex, .rst, and .org files are supported.")
        title, pages, empty_pages = extract_pages(path)
        if not pages:
            if ext == ".pdf":
                raise DocError(f"{path.name}: no selectable text found (looks like a scanned PDF). Try the Book camera for a page instead.")
            raise DocError(f"{path.name}: the file appears to be empty.")
        chars = sum(len(t) for _, t in pages)
        chunks = chunk_pages(pages)
        if not chunks:
            raise DocError(f"{path.name}: no readable text found.")
        doc_id = "doc_" + uuid.uuid4().hex[:10]
        stored_path = ""
        if copy:
            dest = self.files_dir / f"{doc_id}{ext}"
            try:
                shutil.copy2(path, dest)
                stored_path = str(dest)
            except Exception:
                stored_path = ""
        meta = {
            "id": doc_id, "title": title, "source_name": path.name, "ext": ext,
            "pages": len(pages), "empty_pages": empty_pages, "chars": chars,
            "added": time.time(), "file": stored_path, "chunks": chunks,
        }
        with self._lock:
            self._docs.append(meta)
            self._save()
            self._rebuild_index()
        return {
            "id": doc_id, "title": title, "source_name": path.name, "ext": ext,
            "pages": len(pages), "chunks": len(chunks), "chars": chars,
            "added": meta["added"], "empty_pages": empty_pages,
        }

    def remove_doc(self, doc_id: str) -> bool:
        with self._lock:
            found = None
            for d in self._docs:
                if d["id"] == doc_id:
                    found = d
                    break
            if found is None:
                return False
            self._docs = [d for d in self._docs if d["id"] != doc_id]
            f = found.get("file")
            if f:
                try:
                    Path(f).unlink(missing_ok=True)
                except Exception:
                    pass
            self._save()
            self._rebuild_index()
            return True

    def clear(self) -> None:
        with self._lock:
            for d in self._docs:
                f = d.get("file")
                if f:
                    try:
                        Path(f).unlink(missing_ok=True)
                    except Exception:
                        pass
            self._docs = []
            self._save()
            self._rebuild_index()

    # ------------------------------------------------------------------ retrieval
    def retrieve(self, query: str, top_k: int = 4) -> list[RetrievedChunk]:
        with self._lock:
            if not self._docs or self._bm25 is None or not self._bm25_chunks:
                return []
            q_tokens = _tokenize(query)
            scores = self._bm25.get_scores(q_tokens) if q_tokens else [0.0] * len(self._bm25_chunks)
            # title bonus
            qset = set(q_tokens)
            ranked: list[tuple[float, int]] = []
            for i, ((doc, idx, chunk), sc) in enumerate(zip(self._bm25_chunks, scores)):
                s = float(sc)
                ttoks = set(_tokenize(doc.get("title", "")))
                if qset and ttoks:
                    ov = len(qset & ttoks)
                    if ov:
                        s += 0.35 * min(3, ov) * (1.0 + max(0.0, float(sc)))
                if s > 0.08:
                    ranked.append((s, i))
            ranked.sort(key=lambda t: t[0], reverse=True)
            picked: list[RetrievedChunk] = []
            seen: set[tuple[str, int]] = set()
            for s, i in ranked:
                doc, idx, chunk = self._bm25_chunks[i]
                key = (doc["id"], idx)
                if key in seen:
                    continue
                seen.add(key)
                picked.append(RetrievedChunk(doc["id"], doc["title"], _chunk_page(chunk),
                                             chunk.get("text", ""), s, idx))
                if len(picked) >= top_k:
                    break
            if not picked:
                # generic question with attached material: give the start of the newest doc
                if re.search(r"\b(book|chapter|page|text|passage|reading|notes?|document|this|it)\b", query, re.IGNORECASE):
                    newest = max(self._docs, key=lambda d: d.get("added", 0))
                    for chunk in newest.get("chunks", [])[: min(2, top_k)]:
                        picked.append(RetrievedChunk(newest["id"], newest["title"], _chunk_page(chunk),
                                                     chunk.get("text", ""), 0.1, int(chunk.get("idx", 0))))
            return picked


def format_doc_context(chunks: list[RetrievedChunk], max_chars: int = 5600) -> str:
    if not chunks:
        return ""
    lines = [
        "[Reference material from the user's attached library — use it when relevant. When you use a passage, "
        "cite the document name and page exactly as shown in its passage label (for example 'University Physics, "
        "page 42'). Those page numbers are PDF pages: never invent a page number, and only call it a printed page "
        "if the passage explicitly gives one. If a passage label has no page number, cite the document name only. "
        "If it doesn't answer the question, say so naturally.]",
    ]
    used = 0
    for c in chunks:
        text = c.text.strip()
        if used + len(text) > max_chars:
            text = text[: max(0, max_chars - used)].rsplit(" ", 1)[0] + "…"
        if not text:
            continue
        label = f"{c.doc_title}, p. {c.page}" if c.page else c.doc_title
        lines.append(f"- ({label}): {text}")
        used += len(text)
        if used >= max_chars:
            break
    lines.append("[End of reference material]")
    return "\n".join(lines)


def ensure_doc_citations(text: str, chunks: list[RetrievedChunk], *, max_citations: int = 2) -> str:
    """Append a short citation sentence when a doc-based answer omits name/page."""
    if not text or not chunks:
        return text
    low = text.lower()
    scored = [c for c in chunks if c.score > 0]
    if scored:
        top = max(c.score for c in scored)
        relevant = [c for c in scored if c.score >= top * 0.6]
    else:
        relevant = chunks[:1]
    missing: list[str] = []
    for c in relevant:
        title = (c.doc_title or "").strip()
        if not title:
            continue
        title_present = title.lower() in low
        page_present = True
        if c.page:
            page_present = bool(re.search(rf"\b(?:p\.?|page)\s*{c.page}\b", low, re.IGNORECASE))
        if title_present and page_present:
            continue
        label = f"{title}, page {c.page}" if c.page else title
        if label not in missing:
            missing.append(label)
    if not missing:
        return text
    return text.rstrip() + " Source: " + "; ".join(missing[:max_citations]) + "."


def estimate_tokens(text: str) -> int:
    return int(math.ceil(len(text) / 4))
