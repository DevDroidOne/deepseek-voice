"""Local study memory: topics the user struggled with, stored only in data/."""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any

from .config import DATA_DIR

MEMORY_PATH = DATA_DIR / "study_memory.json"
MAX_ITEMS = 40


def _clean_topic(text: str) -> str:
    t = " ".join(str(text or "").split()).strip(" .,;:!?\"'")
    t = re.sub(r"^(?:(?:the|a|an|about|with|on|by|how\s+to|what|why|how)\s+)+", "", t, flags=re.IGNORECASE)
    t = " ".join(t.split()).strip(" .,;:!?\"'")
    return t[:120]


def _key(topic: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", topic.lower()).strip()


class StudyMemory:
    """Persistent list of topics the user found difficult (no model calls)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else MEMORY_PATH
        self._lock = threading.RLock()
        self.items: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            items = raw.get("items", []) if isinstance(raw, dict) else []
            self.items = [x for x in items if isinstance(x, dict) and x.get("topic")][:MAX_ITEMS]
        except Exception:
            self.items = []

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"items": self.items}, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path)
        except Exception:
            pass

    def add(self, topic: str, reason: str = "") -> dict[str, Any] | None:
        topic = _clean_topic(topic)
        if not topic or len(_key(topic)) < 2:
            return None
        k = _key(topic)
        now = time.time()
        with self._lock:
            for item in self.items:
                ik = _key(str(item.get("topic", "")))
                if ik == k or (len(ik) > 3 and len(k) > 3 and (ik in k or k in ik)):
                    item["count"] = int(item.get("count", 1)) + 1
                    item["updated"] = now
                    if reason and reason not in item.get("reasons", []):
                        item.setdefault("reasons", []).append(reason)
                    self._save()
                    return item
            item = {"topic": topic, "count": 1, "reasons": [reason] if reason else [],
                    "created": now, "updated": now}
            self.items.insert(0, item)
            self.items = self.items[:MAX_ITEMS]
            self._save()
            return item

    def forget_last(self) -> dict[str, Any] | None:
        with self._lock:
            if not self.items:
                return None
            item = self.items.pop(0)
            self._save()
            return item

    def forget_topic(self, query: str) -> int:
        q = _key(query)
        if not q:
            return 0
        with self._lock:
            keep = []
            removed = 0
            for item in self.items:
                ik = _key(str(item.get("topic", "")))
                if q in ik or ik in q:
                    removed += 1
                else:
                    keep.append(item)
            if removed:
                self.items = keep
                self._save()
            return removed

    def clear(self) -> int:
        with self._lock:
            n = len(self.items)
            self.items = []
            self._save()
            return n

    def list_items(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(x) for x in self.items]

    def topics(self, limit: int = 8) -> list[str]:
        with self._lock:
            return [str(x.get("topic", "")) for x in self.items[:limit] if x.get("topic")]

    def context_text(self, limit: int = 8) -> str:
        topics = self.topics(limit)
        if not topics:
            return ""
        return "; ".join(topics)
