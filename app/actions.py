"""Hidden app-action markers emitted by the tutor at the end of its reply.

The tutor is tool-less, so instead of a second model call it can append a
small marker line such as:

    [[action:{"do":"board_open"}]]

The marker is stripped from everything the user sees or hears and is executed
by the Assistant after the reply. Only markers from the tutor's own answer to
the user's request are honoured (never text quoted from documents, research
notes or images), and every action is validated against a small allowlist.
"""
from __future__ import annotations

import json
import re
from typing import Any

MAX_ACTIONS = 3
MARKER_KEY = "action"

# Canonical actions and accepted friendly aliases.
ACTIONS: dict[str, str] = {
    "board_open": "board_open",
    "open_board": "board_open",
    "board_close": "board_close",
    "close_board": "board_close",
    "board_clear": "board_clear",
    "clear_board": "board_clear",
    "board_next": "board_next",
    "next_page": "board_next",
    "board_previous": "board_previous",
    "board_prev": "board_previous",
    "previous_page": "board_previous",
    "board_goto": "board_goto",
    "goto_page": "board_goto",
    "board_delete": "board_delete",
    "delete_page": "board_delete",
    "board_stop_draw": "board_stop_draw",
    "stop_draw": "board_stop_draw",
    "stop_drawing": "board_stop_draw",
    "cancel_drawing": "board_stop_draw",
    "board_undo": "board_undo",
    "undo": "board_undo",
    "board_status": "board_status",
    "board_draw": "board_draw",
    "draw": "board_draw",
    "board_edit": "board_edit",
    "edit_board": "board_edit",
    "chat_clear": "chat_clear",
    "clear_chat": "chat_clear",
    "chat_restore": "chat_restore",
    "restore_chat": "chat_restore",
    "memory_clear": "memory_clear",
    "memory_list": "memory_list",
    "memory_forget": "memory_forget",
    "research": "research",
    "look_screen": "look_screen",
    "look_book": "look_book",
    "set_mode": "set_mode",
}

_STR_FIELDS = {"topic": 200, "prompt": 600, "instruction": 400, "query": 200, "mode": 20}

_MARKER_TOKEN_RE = re.compile(
    r"^\[\[\s*action\s*:\s*(\{.*\})\s*\]\]$", re.IGNORECASE | re.DOTALL,
)


def parse_marker_token(token: str) -> dict[str, Any] | None:
    """Parse one full '[[action:{...}]]' token into a validated action dict."""
    m = _MARKER_TOKEN_RE.match((token or "").strip())
    if not m:
        return None
    try:
        raw = json.loads(m.group(1))
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    do = str(raw.get("do") or raw.get("action") or "").strip().lower()
    canon = ACTIONS.get(do)
    if not canon:
        return None
    act: dict[str, Any] = {"do": canon}
    for key, limit in _STR_FIELDS.items():
        val = raw.get(key)
        if isinstance(val, (str, int, float)) and str(val).strip():
            act[key] = " ".join(str(val).split())[:limit]
    if canon == "board_goto" and not act.get("topic") and raw.get("page"):
        act["topic"] = " ".join(str(raw["page"]).split())[:200]
    if canon == "board_draw" and not act.get("prompt") and raw.get("topic"):
        act["prompt"] = " ".join(str(raw["topic"]).split())[:600]
    return act


def is_action_token(token: str) -> bool:
    return parse_marker_token(token) is not None


class ActionMarkerFilter:
    """Stream filter that holds back hidden markers from text shown or spoken."""

    def __init__(self) -> None:
        self._buf = ""
        self.found: list[dict[str, Any]] = []
        self._raw_found: list[str] = []
        self._ws = ""              # trailing whitespace not emitted yet
        self._emitted = False      # any visible non-whitespace emitted
        self._after_marker = False
        self._before_ws = ""

    @staticmethod
    def _gap(before: str, after: str) -> str:
        """Whitespace left between text on both sides of removed markers."""
        if "\n" in before or "\n" in after:
            return "\n\n" if ("\n\n" in before or "\n\n" in after) else "\n"
        return " " if (before or after) else ""

    def _plain(self, text: str, out: list[str]) -> None:
        if not text:
            return
        core = text.strip()
        if not core:
            self._ws += text
            return
        i = text.find(core)
        lead, trail = text[:i], text[i + len(core):]
        if self._after_marker:
            gap = ""
            if self._emitted:
                gap = self._gap(self._before_ws, self._ws + lead)
            self._before_ws = ""
            self._after_marker = False
            self._ws = ""
            out.append(gap)
            self._emitted = True
            out.append(core)
            self._ws = trail
        else:
            out.append(self._ws)
            out.append(lead)
            out.append(core)
            self._emitted = True
            self._ws = trail

    def _marker_removed(self) -> None:
        if not self._after_marker:
            self._before_ws = self._ws
            self._after_marker = True
        self._ws = ""

    def feed(self, text: str) -> str:
        if not text:
            return ""
        self._buf += text
        out: list[str] = []
        while self._buf:
            idx = self._buf.find("[[")
            if idx == -1:
                # Hold a trailing '[' that may be the start of a split marker.
                hold = 1 if self._buf.endswith("[") else 0
                if hold:
                    self._plain(self._buf[:-1], out)
                    self._buf = "["
                else:
                    self._plain(self._buf, out)
                    self._buf = ""
                break
            if idx:
                self._plain(self._buf[:idx], out)
                self._buf = self._buf[idx:]
            end = self._buf.find("]]", 2)
            if end == -1:
                if len(self._buf) > 800 or "\n\n" in self._buf:
                    # Not a marker: release the bracket and keep scanning.
                    self._plain(self._buf[:1], out)
                    self._buf = self._buf[1:]
                    continue
                break
            token = self._buf[: end + 2]
            self._buf = self._buf[end + 2:]
            parsed = parse_marker_token(token)
            if parsed is not None and len(self.found) < MAX_ACTIONS:
                self.found.append(parsed)
                self._raw_found.append(token)
                self._marker_removed()
            else:
                self._plain(token, out)
        return "".join(out)

    def flush(self) -> str:
        rest = self._buf
        self._buf = ""
        out: list[str] = []
        if rest:
            if is_action_token(rest):
                if len(self.found) < MAX_ACTIONS:
                    parsed = parse_marker_token(rest)
                    if parsed is not None:
                        self.found.append(parsed)
                        self._raw_found.append(rest)
                self._marker_removed()
            else:
                self._plain(rest, out)
        if self._after_marker:
            out.append(self._before_ws + self._ws)
            self._before_ws = ""
            self._ws = ""
            self._after_marker = False
        else:
            out.append(self._ws)
            self._ws = ""
        return "".join(out)


def strip_action_markers(text: str) -> str:
    """Remove all valid action markers from a finished string (defensive)."""
    f = ActionMarkerFilter()
    out = f.feed(text) + f.flush()
    return out
