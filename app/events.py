"""Tiny thread-safe event bus between the assistant backend and the desktop UI."""
from __future__ import annotations

import threading
import time
from typing import Any, Callable


class EventBus:
    def __init__(self) -> None:
        self._subs: list[Callable[[str, dict[str, Any]], None]] = []
        self._lock = threading.Lock()
        self.log: list[tuple[float, str, dict[str, Any]]] = []  # handy for tests
        self.keep_log = False

    def subscribe(self, fn: Callable[[str, dict[str, Any]], None]) -> None:
        with self._lock:
            self._subs.append(fn)

    def emit(self, event: str, **payload: Any) -> None:
        if self.keep_log:
            self.log.append((time.monotonic(), event, payload))
        with self._lock:
            subs = list(self._subs)
        for fn in subs:
            try:
                fn(event, payload)
            except Exception as e:  # never let a UI callback break the backend
                print(f"[bus] subscriber error for {event}: {type(e).__name__}: {e}")
