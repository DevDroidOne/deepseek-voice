"""Client for the local OpenCode v2 HTTP API.

All language-model traffic goes through OpenCode's own service: discovery,
auth, sessions, model switching, streaming events, interruption and cleanup.
"""
from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import requests

from .config import TIER_MODELS


class OpenCodeError(RuntimeError):
    """A human-readable failure from the OpenCode service."""


@dataclass
class StreamEvent:
    kind: str                 # delta | reasoning | tool | tool_done | tool_failed | started | done | error | interrupted | cancelled
    text: str = ""
    error: str = ""
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class ServiceInfo:
    url: str
    password: str
    username: str = "opencode"

    @property
    def auth(self) -> tuple[str, str]:
        return (self.username, self.password)


def _home() -> Path:
    return Path(os.path.expanduser("~"))


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def discover_service() -> ServiceInfo:
    """Find the local OpenCode service URL and password.

    The background service writes ~/.local/state/opencode/service.json with
    its URL and password. If that is missing, fall back to `opencode service
    status` and the shared password in ~/.config/opencode/service.json.
    """
    state_file = _home() / ".local/state/opencode/service.json"
    config_file = _home() / ".config/opencode/service.json"
    state = _read_json(state_file)
    config = _read_json(config_file)

    url = os.environ.get("DSV_OPENCODE_URL") or state.get("url") or ""
    password = os.environ.get("DSV_OPENCODE_PASSWORD") or state.get("password") or config.get("password") or ""

    if not url:
        try:
            out = subprocess.check_output(["opencode", "service", "status"], text=True, timeout=5)
            m = re.search(r"https?://[^\s]+", out)
            if m:
                url = m.group(0).strip()
        except Exception:
            pass
    if not url:
        raise OpenCodeError(
            "OpenCode's background service is not running. Start OpenCode, then press Retry."
        )
    if not password:
        raise OpenCodeError("Could not read the OpenCode service password from your user config.")

    return ServiceInfo(url=url.rstrip("/"), password=password)


# Events the assistant cares about. (`types` must be sent as repeated query params.)
_WATCHED_EVENTS = [
    "session.text.delta",
    "session.reasoning.delta",
    "session.execution.started",
    "session.execution.succeeded",
    "session.execution.failed",
    "session.execution.interrupted",
    "session.step.started",
    "session.step.failed",
    "session.tool.called",
    "session.tool.success",
    "session.tool.failed",
    "session.tool.progress",
    "session.inbox.cancelled",
]


def _short_error(err: Any) -> str:
    if isinstance(err, dict):
        msg = err.get("message") or err.get("error") or ""
        typ = err.get("type") or ""
        resp = err.get("response")
        if not msg and isinstance(resp, dict):
            body = resp.get("body")
            if isinstance(body, str):
                try:
                    body = json.loads(body)
                except Exception:
                    pass
                if isinstance(body, dict):
                    msg = body.get("error", {}).get("message") if isinstance(body.get("error"), dict) else body.get("message")
                    if not msg:
                        msg = str(body)[:300]
                else:
                    msg = str(body)[:300]
        text = str(msg or typ or err)
    elif err is None:
        text = "unknown error"
    else:
        text = str(err)
    text = " ".join(text.split())
    return text[:320]


class _TurnCollector:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.q: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self.closed = False
        self.saw_started = False

    def feed(self, ev: dict[str, Any]) -> None:
        if not self.closed:
            self.q.put(ev)

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.q.put(None)


class OpenCodeClient:
    def __init__(self, service: ServiceInfo | None = None, workspace: str | None = None) -> None:
        self.service = service or discover_service()
        self.workspace = workspace or str(Path.cwd())
        self._collectors: dict[str, _TurnCollector] = {}
        self._lock = threading.Lock()
        self._running: set[str] = set()
        self._listener_lock = threading.Lock()
        self._stop = threading.Event()
        self._sse_thread: threading.Thread | None = None
        self._sse_resp: requests.Response | None = None
        self.connected = False

    # ------------------------------------------------------------------ HTTP
    def _url(self, path: str) -> str:
        return self.service.url + path

    def _request(self, method: str, path: str, *, params: Any = None, json_body: Any = None,
                 timeout: float = 20.0) -> requests.Response:
        try:
            return requests.request(
                method, self._url(path), params=params, json=json_body,
                auth=self.service.auth, timeout=timeout,
            )
        except requests.RequestException as e:
            raise OpenCodeError(f"Could not reach OpenCode: {type(e).__name__}: {e}") from e

    def _unwrap(self, r: requests.Response, what: str) -> Any:
        if r.status_code >= 400:
            detail = ""
            try:
                body = r.json()
                detail = _short_error(body)
            except Exception:
                detail = (r.text or "").strip()[:240]
            raise OpenCodeError(f"{what} failed (HTTP {r.status_code}): {detail or 'no details'}")
        if r.status_code == 204 or not r.content:
            return {}
        try:
            return r.json()
        except Exception:
            return {}

    def info(self) -> dict[str, Any]:
        return self._unwrap(self._request("GET", "/api/info", timeout=5), "OpenCode info")

    def model_available(self, provider_id: str, model_id: str | None = None) -> bool:
        """True when the local OpenCode service knows this provider (and model).

        Returns True when availability cannot be determined, so an unusual API
        shape never disables a model that might work.
        """
        try:
            data = self._unwrap(
                self._request("GET", "/api/provider", timeout=8), "Listing providers"
            ).get("data", [])
        except Exception:
            return True
        ids = {str(p.get("id")) for p in data if isinstance(p, dict) and p.get("id")}
        if provider_id not in ids:
            return False
        if not model_id:
            return True
        try:
            models = self._unwrap(
                self._request("GET", "/api/model", timeout=8), "Listing models"
            ).get("data", [])
        except Exception:
            return True
        if not models:
            return True
        return any(
            isinstance(m, dict) and str(m.get("providerID")) == provider_id
            and str(m.get("id") or m.get("modelID")) == model_id
            for m in models
        )

    def websearch_providers(self) -> list[str]:
        """IDs of web-search providers registered in OpenCode (exa, firecrawl, ...)."""
        r = self._request("GET", "/api/websearch/provider", params={"location[directory]": self.workspace}, timeout=8)
        data = self._unwrap(r, "Checking web search providers")
        return [str(p.get("id")) for p in data.get("data", [])
                if isinstance(p, dict) and p.get("id")]

    def ensure_agents(self, required: tuple[str, ...], *, timeout: float = 8.0) -> list[str]:
        """Wait for the workspace's custom agents to be registered and verify them."""
        deadline = time.monotonic() + timeout
        last: list[str] = []
        while time.monotonic() < deadline:
            try:
                r = self._request("GET", "/api/agent", params={"location[directory]": self.workspace}, timeout=8)
                data = self._unwrap(r, "Listing agents").get("data", [])
                ids = [a.get("id") for a in data if isinstance(a, dict)]
                last = [x for x in ids if x]
                if all(a in last for a in required):
                    return last
            except OpenCodeError:
                pass
            time.sleep(0.35)
        missing = [a for a in required if a not in last]
        raise OpenCodeError(
            "OpenCode loaded, but these workspace agents are missing: "
            f"{', '.join(missing)}. Expected in {Path(self.workspace) / '.opencode' / 'agents'}."
        )

    # --------------------------------------------------------------- sessions
    def create_session(self, title: str, agent: str, tier: str, *, parent_id: str | None = None,
                       variant: str | None = None) -> str:
        model = TIER_MODELS[tier]
        model_ref: dict[str, Any] = {"providerID": model["providerID"], "id": model["id"]}
        if variant:
            model_ref["variant"] = variant
        body: dict[str, Any] = {
            "title": title,
            "agent": agent,
            "model": model_ref,
        }
        if parent_id:
            body["parentID"] = parent_id
        else:
            body["location"] = {"directory": self.workspace}
        r = self._request("POST", "/api/session", json_body=body, timeout=20)
        data = self._unwrap(r, "Creating an OpenCode session")
        data = data.get("data", data)
        sid = data.get("id")
        if not sid:
            raise OpenCodeError("OpenCode returned no session id.")
        return sid

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        r = self._request("GET", f"/api/session/{session_id}", timeout=10)
        if r.status_code == 404:
            return None
        data = self._unwrap(r, "Reading the OpenCode session")
        return data.get("data", data)

    def delete_session(self, session_id: str) -> None:
        try:
            self._request("DELETE", f"/api/session/{session_id}", timeout=8)
        except Exception:
            pass

    def switch_model(self, session_id: str, tier: str, *, variant: str | None = None) -> None:
        model = TIER_MODELS[tier]
        ref: dict[str, Any] = {"providerID": model["providerID"], "id": model["id"]}
        if variant:
            ref["variant"] = variant
        r = self._request(
            "POST", f"/api/session/{session_id}/model",
            json_body={"model": ref},
            timeout=15,
        )
        self._unwrap(r, f"Switching to {model['label']}" + (f" ({variant} effort)" if variant else ""))

    def interrupt(self, session_id: str) -> bool:
        """Ask OpenCode to stop the session's current run. Safe to call anytime."""
        try:
            r = self._request("POST", f"/api/session/{session_id}/interrupt", timeout=6)
            if r.status_code >= 400:
                return False
            try:
                return bool(r.json().get("interrupted", True))
            except Exception:
                return True
        except Exception:
            return False

    # ------------------------------------------------------------- SSE stream
    def start(self) -> None:
        """Start the SSE listener thread (idempotent)."""
        with self._listener_lock:
            if self._sse_thread and self._sse_thread.is_alive():
                return
            self._stop.clear()
            self._sse_thread = threading.Thread(target=self._sse_loop, name="opencode-sse", daemon=True)
            self._sse_thread.start()

    def close(self) -> None:
        self._stop.set()
        try:
            if self._sse_resp is not None:
                self._sse_resp.close()
        except Exception:
            pass
        with self._lock:
            for col in list(self._collectors.values()):
                col.feed({"type": "sse.disconnected", "data": {}})
                col.close()
            self._collectors.clear()
        t = self._sse_thread
        if t and t.is_alive():
            t.join(timeout=1.5)

    def _sse_loop(self) -> None:
        params = [("types", t) for t in _WATCHED_EVENTS]
        while not self._stop.is_set():
            try:
                resp = requests.get(
                    self._url("/api/event"), params=params, auth=self.service.auth,
                    stream=True, timeout=(5, 120),
                )
                if resp.status_code != 200:
                    resp.close()
                    raise OpenCodeError(f"Event stream refused (HTTP {resp.status_code})")
                self._sse_resp = resp
                self.connected = True
                last_data = time.monotonic()
                for raw_bytes in resp.iter_lines(decode_unicode=False):
                    if self._stop.is_set():
                        break
                    if raw_bytes is None:
                        continue
                    raw = raw_bytes.decode("utf-8", errors="replace") if isinstance(raw_bytes, (bytes, bytearray)) else str(raw_bytes)
                    if raw.startswith("data:"):
                        last_data = time.monotonic()
                        payload = raw[5:].strip()
                        if not payload:
                            continue
                        try:
                            ev = json.loads(payload)
                        except Exception:
                            continue
                        self._dispatch(ev)
                    elif raw.startswith(":") or raw == "":
                        # heartbeat/comment; guard against a dead silent connection
                        if time.monotonic() - last_data > 180:
                            raise OpenCodeError("Event stream went silent")
                        continue
                if not self._stop.is_set():
                    raise OpenCodeError("Event stream closed")
            except Exception:
                self.connected = False
                self._fail_active_collectors()
                if not self._stop.is_set():
                    time.sleep(0.4)
            finally:
                try:
                    if self._sse_resp is not None:
                        self._sse_resp.close()
                except Exception:
                    pass
                self._sse_resp = None

    def _fail_active_collectors(self) -> None:
        with self._lock:
            cols = list(self._collectors.values())
        for col in cols:
            col.feed({"type": "sse.disconnected", "data": {}})

    def _dispatch(self, ev: dict[str, Any]) -> None:
        typ = ev.get("type") or ""
        data = ev.get("data") or {}
        if not isinstance(data, dict):
            return
        sid = data.get("sessionID")
        if not sid or sid == "server":
            return
        if typ == "session.execution.started":
            with self._lock:
                self._running.add(sid)
        elif typ in ("session.execution.succeeded", "session.execution.failed", "session.execution.interrupted"):
            with self._lock:
                self._running.discard(sid)
        with self._lock:
            col = self._collectors.get(sid)
        if col is not None:
            # Don't let stale terminal events from an older run end a new turn.
            if typ == "session.execution.started":
                col.saw_started = True
                col.feed(ev)
            elif typ in ("session.execution.succeeded", "session.execution.failed", "session.execution.interrupted"):
                if getattr(col, "saw_started", False):
                    col.feed(ev)
            else:
                col.feed(ev)

    # --------------------------------------------------------------- prompting
    def prompt_stream(self, session_id: str, text: str, *, files: list[dict[str, Any]] | None = None,
                      idle_timeout: float = 150.0) -> Iterator[StreamEvent]:
        """Send a user message and yield StreamEvent objects as OpenCode streams.

        The generator finishes on done / error / interrupted / cancelled.
        Cancelling from another thread: call cancel(sid) and/or interrupt(sid).
        """
        self.start()
        # If an older run is still active on this session, stop it before queuing ours.
        with self._lock:
            running = session_id in self._running
        if running:
            self.interrupt(session_id)
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                with self._lock:
                    if session_id not in self._running:
                        break
                time.sleep(0.04)

        col = _TurnCollector(session_id)
        with self._lock:
            old = self._collectors.get(session_id)
            if old is not None:
                old.close()
            self._collectors[session_id] = col

        body: dict[str, Any] = {"text": text}
        if files:
            body["files"] = files
        saw_started = False
        text_out = ""
        try:
            r = self._request("POST", f"/api/session/{session_id}/prompt", json_body=body, timeout=20)
            if r.status_code >= 400:
                self._unwrap(r, "Sending a message to OpenCode")
            yield StreamEvent("started")

            while True:
                try:
                    ev = col.q.get(timeout=idle_timeout)
                except queue.Empty:
                    yield StreamEvent("error", error="OpenCode is taking too long to respond.", text=text_out)
                    return
                if ev is None:
                    yield StreamEvent("cancelled", text=text_out)
                    return
                typ = ev.get("type", "")
                data = ev.get("data") or {}
                if typ == "sse.disconnected":
                    yield StreamEvent("error", error="Lost connection to the OpenCode event stream.", text=text_out)
                    return
                if typ == "session.execution.started":
                    saw_started = True
                    col.saw_started = True
                    continue
                if typ == "session.text.delta":
                    delta = data.get("delta", "")
                    if delta:
                        text_out += delta
                        yield StreamEvent("delta", text=delta, data=data)
                elif typ == "session.reasoning.delta":
                    delta = data.get("delta", "")
                    if delta:
                        yield StreamEvent("reasoning", text=delta, data=data)
                elif typ == "session.tool.called":
                    yield StreamEvent("tool", data=data)
                elif typ == "session.tool.success":
                    yield StreamEvent("tool_done", data=data)
                elif typ == "session.tool.failed":
                    yield StreamEvent("tool_failed", data=data)
                elif typ == "session.execution.succeeded":
                    yield StreamEvent("done", text=text_out, data=data)
                    return
                elif typ == "session.execution.failed":
                    yield StreamEvent("error", error=_short_error(data.get("error")), text=text_out, data=data)
                    return
                elif typ == "session.execution.interrupted":
                    yield StreamEvent("interrupted", text=text_out, data=data)
                    return
        finally:
            with self._lock:
                if self._collectors.get(session_id) is col:
                    self._collectors.pop(session_id, None)
            col.close()

    def cancel(self, session_id: str) -> None:
        """Unblock a local prompt_stream immediately (does not stop OpenCode by itself)."""
        with self._lock:
            col = self._collectors.pop(session_id, None)
        if col is not None:
            col.close()

    def prompt_text(self, session_id: str, text: str, *, files: list[dict[str, Any]] | None = None,
                    idle_timeout: float = 150.0) -> tuple[str, str]:
        """Convenience wrapper: returns (final_text, error_or_empty)."""
        out = ""
        err = ""
        for ev in self.prompt_stream(session_id, text, files=files, idle_timeout=idle_timeout):
            if ev.kind == "delta":
                out += ev.text
            elif ev.kind == "error":
                err = ev.error
            elif ev.kind == "cancelled":
                err = "cancelled"
            elif ev.kind == "interrupted":
                err = "interrupted"
        return out, err
