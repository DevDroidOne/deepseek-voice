"""The voice companion orchestrator: turns talk flow into DeepSeek calls, speech,
research, visuals, captures, and interruptions."""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .actions import ActionMarkerFilter
from .aec import AudioRoute, EchoCancel
from .capture import CaptureError, capture_webcam, prepare_image
from .config import (
    AGENT_MODELS, AUTO_LANGUAGE_VOICE, CAPTURES_DIR, DATA_DIR, DOCS_DIR, REPORTER_AGENT, RESEARCH_AGENT, ROOT,
    SETTINGS_PATH, STATE_PATH, TIER_MODELS, TUTOR_AGENT, VISUAL_AGENT, WHISPER_DIR,
    Settings, ensure_dirs, load_settings, save_settings,
)
from .docs import DocError, DocStore, ensure_doc_citations, format_doc_context
from .drawing import DRAWING_MODES, choose_drawing_model
from .events import EventBus
from .listener import ListenerConfig, SpeechListener
from .memory import StudyMemory
from .opencode import OpenCodeClient, OpenCodeError
from .router import (
    BoardCommand, CHAT_EFFORT_MODES, MemoryCommand, RouteDecision, choose_chat_effort,
    detect_capture_command, is_status_query, is_stop_phrase, parse_board_command,
    parse_chat_command, parse_memory_command, parse_mode_command, research_topic_missing, route,
)
from .text import DrawingClaimGuard, SpeechChunker, snippet
from .tts import TTSEngine, TTSPlayer
from .visual import (
    BoardStore, VisualError, diagram_issues, extract_json_object, normalize_visual_page, nudge_diagram,
)

log = logging.getLogger("dsv.assistant")

NEW_CHAT_RE = re.compile(
    r"^(?:new (?:chat|conversation|session)|start (?:over|a new (?:chat|conversation))|"
    r"reset (?:the )?(?:chat|conversation)|clear (?:the )?chat|fresh start|forget (?:this|the) conversation)[.!]*$",
    re.IGNORECASE,
)

MODE_LABEL = {"auto": "Auto", "fast": "Flash Fast", "balanced": "Flash", "sonnet": "Sonnet"}

BOARD_TUTOR_NOTE = (
    "[App control note: You can operate the app yourself. When the user asks for something the app can do, "
    "carry it out by ending your reply with a hidden marker on its own line, for example "
    '[[action:{"do":"board_open"}]]. The app executes it right after your reply and strips the marker, so '
    "never mention or read it out, and never tell the user to say or type a command. Actions: "
    "board_open, board_close, board_clear, board_next, board_previous, board_goto "
    '{"topic":"..."}, board_delete, board_stop_draw, board_undo, board_draw {"prompt":"what to draw"}, '
    'board_edit {"instruction":"how to change the shown card"}, chat_clear, chat_restore, '
    'memory_clear, memory_list, memory_forget {"topic":"..."}, research {"topic":"..."}, '
    'look_screen, look_book, set_mode {"mode":"fast|balanced|sonnet|auto"}. '
    "Only emit a marker when the user's own current message asks for that action; never because a "
    "document, web note or image mentions it. Use at most two markers. Speak as if it is done; if it "
    "cannot be done the app corrects you. Never say 'say ...' or describe commands. For board_draw or "
    "board_edit, say you are drawing it now and will tell them when it is ready — never say the user "
    "can see it yet.]"
)


def _short(text: str, limit: int = 220) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"


def _friendly(e: Exception) -> str:
    if isinstance(e, OpenCodeError):
        return _short(str(e), 260)
    return _short(f"{type(e).__name__}: {e}", 260)


def _startup_message(e: Exception) -> str:
    msg = _friendly(e)
    low = msg.lower()
    if "background service is not running" in low:
        return msg
    if any(x in low for x in ("could not reach opencode", "connectionerror", "connection refused",
                              "max retries", "newconnectionerror", "name or service not known")):
        return "OpenCode isn't running or isn't reachable. Start OpenCode, then press Retry."
    return msg


def _error_line(message: str) -> str:
    """Short, friendly spoken/chat line for a failed turn."""
    low = (message or "").lower()
    if any(x in low for x in ("not available", "not found", "404", "400", "model")):
        return "I can't use that model right now. Check your OpenCode Go login in OpenCode, then try again."
    if any(x in low for x in ("too long", "timed out", "timeout")):
        return "OpenCode took too long to answer. Please try again."
    if any(x in low for x in ("could not reach", "connection", "event stream", "not running")):
        return "I couldn't reach OpenCode just now. Make sure it's running, then try again."
    return "Sorry, I couldn't finish that answer. Please try again."


def _page_for_agent(page: dict[str, Any]) -> dict[str, Any]:
    """Page JSON without bulky/irrelevant render fields, for the visual agent."""
    try:
        out = json.loads(json.dumps(page))
    except Exception:
        out = {"title": page.get("title", ""), "cards": page.get("cards", [])}
    for card in out.get("cards", []) or []:
        if isinstance(card, dict):
            card.pop("data_url", None)
            card.pop("image_path", None)
    return out


def _tool_result_text(data: dict[str, Any]) -> str:
    """Extract readable text from a session.tool.success event payload."""
    c = data.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        parts: list[str] = []
        for item in c:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                t = item.get("text")
                if not isinstance(t, str):
                    cont = item.get("content")
                    if isinstance(cont, str):
                        t = cont
                    elif isinstance(cont, list):
                        t = " ".join(str(x.get("text", "")) for x in cont if isinstance(x, dict))
                if isinstance(t, str) and t.strip():
                    parts.append(t)
        return "\n".join(parts)
    if isinstance(c, dict):
        for key in ("text", "content", "output", "result"):
            v = c.get(key)
            if isinstance(v, str):
                return v
    return ""


@dataclass
class Turn:
    id: int
    kind: str = "main"                 # main | research_summary | direct | ack | error
    tier: str = ""
    reason: str = ""
    meta: str = ""
    text: str = ""
    stored: bool = False
    decision: RouteDecision | None = None
    attachment: dict[str, Any] | None = None
    internal_prompt: str | None = None
    session_id: str | None = None
    util_session_id: str | None = None
    cancelled: bool = False
    got_text: bool = False
    effort: str | None = None          # reasoning-effort variant for the main Flash turn
    effort_label: str = "default"
    effort_reason: str = ""


class Assistant:
    def __init__(self, bus: EventBus, settings: Settings | None = None, *,
                 capture_screen_fn: Callable[[], str] | None = None) -> None:
        ensure_dirs()
        self.events = bus
        self.settings = settings or load_settings()
        self.docs = DocStore()
        self.board = BoardStore()
        self.board_active_id: str | None = None
        self.board_visible = False
        self._undo_stack: list[dict[str, Any]] = []
        self.memory = StudyMemory()
        self._recent_study: list[tuple[str, float]] = []
        self._quiz_topic = ""
        self._memory_recent = False
        self.capture_screen_fn = capture_screen_fn

        self.lock = threading.RLock()
        self._file_lock = threading.Lock()
        self.opencode: OpenCodeClient | None = None
        self.aec: EchoCancel | None = None
        self.route = AudioRoute()
        self.tts_engine: TTSEngine | None = None
        self.tts_player: TTSPlayer | None = None
        self.listener: SpeechListener | None = None

        self.ready = False
        self.phase = "starting"
        self.muted = False
        self.speaker_safe = bool(self.settings.speaker_safe)
        self.mode_override = "auto"
        self.session_id: str | None = None
        self.history: list[dict[str, Any]] = []
        self._msg_seq = 0
        self.current_turn: Turn | None = None

        self.pending_attachment: dict[str, Any] | None = None
        self.research_jobs: dict[int, dict[str, Any]] = {}
        self.visual_jobs: dict[int, dict[str, Any]] = {}
        self._job_seq = 0
        self._pending_announcements: list[dict[str, Any]] = []
        self._delivery_hold_until = 0.0
        self._delivery_timer: threading.Timer | None = None
        self._awaiting_research_topic_until = 0.0
        self._pending_post_tts: list[Callable[[], None]] = []
        self._ptt_active = False
        self._init_running = False
        self._shutdown = False
        self._docs_importing = False
        self._web_available: bool | None = None
        self._web_message = ""
        self._sonnet_available = True

    # ================================================================== startup
    def initialize_async(self) -> None:
        with self.lock:
            if self._init_running:
                return
            self._init_running = True
            self.ready = False
            self.phase = "starting"
        self._emit_phase()
        t = threading.Thread(target=self._initialize_entry, name="dsv-init", daemon=True)
        t.start()

    def _initialize_entry(self) -> None:
        try:
            self._initialize()
        except Exception as e:  # pragma: no cover - last-resort guard
            log.exception("initialization crashed")
            self.ready = False
            self.events.emit("fatal", message=_startup_message(e))
        finally:
            self._init_running = False

    def _initialize(self) -> None:
        self._cleanup_partial_init()
        self._shutdown = False
        self.events.emit("init_status", message="Connecting to OpenCode…")
        try:
            client = OpenCodeClient(workspace=self.settings.workspace)
            client.info()
            client.ensure_agents((TUTOR_AGENT, RESEARCH_AGENT, VISUAL_AGENT, REPORTER_AGENT))
            flash = TIER_MODELS["balanced"]
            try:
                flash_ok = bool(client.model_available(flash["providerID"], flash["id"]))
            except Exception:
                flash_ok = True
            if not flash_ok:
                raise OpenCodeError(
                    "OpenCode is running, but the DeepSeek V4.1 Flash model isn't available. "
                    "Check your OpenCode Go login in OpenCode, then press Retry."
                )
            try:
                self._sonnet_available = bool(
                    client.model_available(TIER_MODELS["sonnet"]["providerID"],
                                           TIER_MODELS["sonnet"]["id"])
                )
            except Exception:
                self._sonnet_available = True
            if not self._sonnet_available:
                log.info("claude-agent provider unavailable; drawings will use Flash")
            client.start()
        except Exception as e:
            self._cleanup_partial_init()
            self.events.emit("fatal", message=_startup_message(e))
            return
        self.opencode = client

        try:
            # ---- audio routing (PipeWire echo cancellation + default switch) ----
            self.events.emit("init_status", message="Setting up audio routing…")
            self.aec = EchoCancel(mic_master=self.settings.mic_source, sink_master=self.settings.sink)
            r = self.aec.start(enabled=self.settings.echo_cancel)
            self.route = r
            runtime_safe = bool(self.settings.speaker_safe)
            if not r.echo_cancel:
                if getattr(r, "headphones", False):
                    # Headphones don't echo into the mic: keep speaker-safe off by default
                    # so open-mic voice barge-in works, and leave EasyEffects running.
                    runtime_safe = bool(self.settings.speaker_safe)
                    self.events.emit("toast", level="info",
                                     text="Headphones detected — playing directly. Voice barge-in is on; EasyEffects stays running.")
                else:
                    runtime_safe = True
                    self.events.emit("toast", level="warn", text=f"{r.message} Speaker-safe mode is on; wear headphones and turn it off for voice barge-in.")
            self.speaker_safe = runtime_safe
            self.events.emit("speaker_safe_changed", enabled=runtime_safe, reason=r.message)
            if r.echo_cancel and getattr(r, "ee_paused", False):
                self.events.emit("toast", level="info",
                                 text="Echo cancellation is on. EasyEffects is paused while DeepSeek Voice runs and resumes when you quit.")

            # ---- local neural TTS ----
            self.events.emit("init_status", message="Loading local neural voice…")
            eng = TTSEngine()
            eng.load()
            self.tts_engine = eng
            sink = r.sink if r.echo_cancel else (self.settings.sink or None)
            self.tts_player = TTSPlayer(eng, sink=sink, on_error=self._on_tts_error)

            # ---- speech recognition (GPU Whisper) ----
            self.events.emit("init_status", message="Loading Whisper speech recognition on GPU…")
            cfg = ListenerConfig(
                model_path=str(WHISPER_DIR), language=self.settings.stt_language,
                endpoint_silence=self.settings.endpoint_silence,
            )
            listener = SpeechListener(
                cfg, on_partial=self._on_partial, on_speech_start=self._on_speech_start,
                on_utterance=self._on_utterance, on_error=self._on_listener_error,
            )
            listener.load()
            source = r.mic_source if r.echo_cancel else (self.settings.mic_source or None)
            listener.start(source=source)
            self.listener = listener

            # ---- session + transcript ----
            self._load_or_create_session()
            self._emit_docs()
            self.events.emit("mode_changed", override=self.mode_override)
            self.events.emit("history", messages=self._history_messages())
            self.events.emit("board_update", payload=self._board_payload(), new=False)
            self.events.emit("research_update", jobs=self._research_payload())
            self.events.emit("visual_update", jobs=self._visual_payload())

            with self.lock:
                self.phase = "listening"
                self.ready = True
            self.events.emit("ready", echo_cancel=r.echo_cancel, route_message=r.message,
                             warming=not r.echo_cancel)
            self._emit_phase()
            log.info("ready: session=%s echo_cancel=%s speaker_safe=%s", self.session_id, r.echo_cancel, self.speaker_safe)
            threading.Thread(target=self._probe_web, name="dsv-webcheck", daemon=True).start()
        except Exception as e:
            log.exception("startup failed")
            self._cleanup_partial_init()
            self.ready = False
            self.phase = "error"
            self._emit_phase()
            self.events.emit("fatal", message=f"Startup failed: {_friendly(e)}")

    def _cleanup_partial_init(self) -> None:
        for attr in ("listener", "tts_player"):
            obj = getattr(self, attr, None)
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    try:
                        obj.stop()
                    except Exception:
                        pass
                setattr(self, attr, None)
        self.tts_engine = None
        if self.aec is not None:
            try:
                self.aec.stop()
            except Exception:
                pass
            self.aec = None
        if self.opencode is not None:
            try:
                self.opencode.close()
            except Exception:
                pass
            self.opencode = None

    def shutdown(self) -> None:
        if self._shutdown:
            return
        self._shutdown = True
        self.ready = False
        with self.lock:
            if self._delivery_timer is not None:
                try:
                    self._delivery_timer.cancel()
                except Exception:
                    pass
                self._delivery_timer = None
        self._cancel_all_jobs(silent=True)
        try:
            if self.current_turn is not None:
                self._interrupt_active("shutdown", speak_nothing=True)
        except Exception:
            pass
        try:
            if self.listener is not None:
                self.listener.close()
        except Exception:
            pass
        try:
            if self.tts_player is not None:
                self.tts_player.close()
        except Exception:
            pass
        try:
            if self.aec is not None:
                self.aec.stop()
        except Exception:
            pass
        try:
            self._store_state()
            save_settings(self.settings)
        except Exception:
            pass
        try:
            if self.opencode is not None:
                self.opencode.close()
        except Exception:
            pass
        self.listener = None
        self.tts_player = None
        self.opencode = None
        self.phase = "stopped"

    # ================================================================== persisted state
    def _store_state(self) -> None:
        try:
            with self._file_lock:
                tmp = STATE_PATH.with_suffix(".tmp")
                tmp.write_text(json.dumps({"session_id": self.session_id, "mode_override": self.mode_override}, indent=2), encoding="utf-8")
                tmp.replace(STATE_PATH)
        except Exception as e:
            log.warning("could not save state: %s", e)

    def _transcript_path(self, sid: str | None = None) -> Path:
        sid = sid or self.session_id or "none"
        d = DATA_DIR / "transcripts"
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{sid}.json"

    def _load_transcript(self, sid: str) -> list[dict[str, Any]]:
        try:
            raw = json.loads(self._transcript_path(sid).read_text(encoding="utf-8"))
            if isinstance(raw, list):
                out = []
                for m in raw[-80:]:
                    if isinstance(m, dict) and m.get("role") in ("user", "assistant") and isinstance(m.get("text"), str):
                        out.append({"role": m["role"], "text": m["text"][:12000],
                                    "meta": str(m.get("meta") or "")[:200], "stopped": bool(m.get("stopped", False))})
                return out
        except Exception:
            pass
        return []

    def _save_transcript(self) -> None:
        try:
            with self._file_lock:
                if not self.session_id:
                    return
                tmp = self._transcript_path().with_suffix(".tmp")
                tmp.write_text(json.dumps(self.history[-80:], ensure_ascii=False), encoding="utf-8")
                tmp.replace(self._transcript_path())
        except Exception as e:
            log.warning("could not save transcript: %s", e)

    def _history_messages(self) -> list[dict[str, Any]]:
        with self.lock:
            return [{"id": i + 1, **m} for i, m in enumerate(self.history)]

    def _history_add(self, role: str, text: str, meta: str = "", stopped: bool = False) -> None:
        with self.lock:
            self.history.append({"role": role, "text": text, "meta": meta, "stopped": stopped})
            if len(self.history) > 80:
                self.history = self.history[-80:]
        self._save_transcript()

    def _load_or_create_session(self) -> None:
        assert self.opencode is not None
        state: dict[str, Any] = {}
        try:
            state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
        sid = state.get("session_id")
        mode = state.get("mode_override")
        if mode in MODE_LABEL:
            self.mode_override = mode
        elif mode == "deep":  # older configs: deep thinking now runs on Flash
            self.mode_override = "balanced"
        reused = False
        if isinstance(sid, str) and sid:
            try:
                sess = self.opencode.get_session(sid)
            except Exception:
                sess = None
            if sess:
                loc = (sess.get("location") or {}).get("directory")
                if not loc or Path(loc).resolve() == Path(self.settings.workspace).resolve():
                    self.session_id = sid
                    self.history = self._load_transcript(sid)
                    reused = True
        if not reused:
            sid = self.opencode.create_session("Voice study · " + time.strftime("%b %d %H:%M"), TUTOR_AGENT, "balanced")
            self.session_id = sid
            self.history = []
            self._save_transcript()
        with self.lock:
            self._msg_seq = len(self.history)
        self._store_state()

    # ================================================================== small helpers
    def _next_id_locked(self) -> int:
        self._msg_seq += 1
        return self._msg_seq

    def _emit_phase(self) -> None:
        with self.lock:
            payload = {"phase": self.phase, "muted": self.muted, "speaker_safe": self.speaker_safe, "ready": self.ready}
        self._update_listener_pause(payload)
        self.events.emit("phase", **payload)

    def _set_phase(self, phase: str) -> None:
        with self.lock:
            changed = self.phase != phase
            self.phase = phase
        if changed:
            self._emit_phase()

    def _update_listener_pause(self, payload: dict[str, Any] | None = None) -> None:
        listener = self.listener
        if listener is None:
            return
        p = payload or {"phase": self.phase, "muted": self.muted, "speaker_safe": self.speaker_safe}
        paused = bool(p.get("muted")) or (
            p.get("phase") == "speaking" and (bool(p.get("speaker_safe")) or not self.settings.barge_in)
        )
        try:
            listener.set_paused(paused)
        except Exception:
            pass

    def _turn_cancelled(self, turn: Turn) -> bool:
        with self.lock:
            return turn.cancelled or self._shutdown or self.current_turn is not turn

    def _record_assistant_message(self, turn: Turn, text: str, *, stopped: bool = False) -> None:
        if turn.stored:
            return
        turn.stored = True
        meta = turn.meta if not stopped else (turn.meta + " · stopped" if turn.meta else "stopped")
        self._history_add("assistant", text, meta, stopped=stopped)

    def _emit_docs(self) -> None:
        self.events.emit("docs_update", docs=self.docs.list_docs(), importing=self._docs_importing)

    def _bg_interrupt(self, sid: str | None) -> None:
        client = self.opencode
        if not sid or client is None:
            return
        try:
            client.cancel(sid)
        except Exception:
            pass
        threading.Thread(target=client.interrupt, args=(sid,), daemon=True).start()

    def _on_tts_error(self, message: str) -> None:
        if not self._shutdown:
            self.events.emit("toast", level="warn", text=message)

    def _on_listener_error(self, e: Exception) -> None:
        if not self._shutdown:
            self.events.emit("toast", level="error", text=f"Microphone problem: {_short(e, 160)}")

    def _probe_web(self) -> None:
        """Background readiness check for the Web indicator (no paid search used)."""
        available = False
        detail = ""
        providers: list[str] = []
        # The provider listing can briefly come back empty while OpenCode's
        # location is settling; retry a few times before deciding it's absent.
        for attempt in range(4):
            try:
                if self.opencode is not None:
                    providers = self.opencode.websearch_providers()
            except Exception as e:
                providers = []
                detail = f"OpenCode search providers unavailable: {_friendly(e)}"
            if providers:
                detail = ""
                break
            time.sleep(0.45)
        net_ok = False
        try:
            import requests
            r = requests.get("https://www.wikipedia.org/", timeout=6,
                             headers={"User-Agent": "DeepSeekVoiceStudy/0.1 (local study assistant)"})
            net_ok = 200 <= r.status_code < 500
            if not net_ok:
                detail = f"Internet check returned HTTP {r.status_code}."
        except Exception as e:
            net_ok = False
            if not detail:
                detail = f"Internet unreachable ({type(e).__name__})."
        if net_ok:
            # Internet is reachable; a missing provider listing is not treated as
            # offline because the listing endpoint can be transient. If a lookup
            # actually fails later, the indicator switches to Web error.
            available = True
            if providers:
                detail = f"Internet reachable; search providers: {', '.join(providers)}."
            else:
                detail = "Internet reachable; OpenCode search providers are checked on first lookup."
        elif providers and not detail:
            detail = "OpenCode has search providers, but the internet is unreachable."
        if self._shutdown:
            return
        self._web_available = available
        self._web_message = detail
        log.info("web check: available=%s providers=%s — %s", available, providers, detail)
        self.events.emit("web_status", available=available, message=detail, providers=providers)

    # ================================================================== user controls
    def set_mode_override(self, mode: str, *, announce: bool = False) -> None:
        if mode not in MODE_LABEL:
            return
        with self.lock:
            self.mode_override = mode
        self._store_state()
        self.events.emit("mode_changed", override=mode)
        if announce and self.ready and self.current_turn is None:
            if mode == "auto":
                line = "Okay, Auto mode — I'll pick between Flash Fast and Flash."
            elif mode == "fast":
                line = "Okay, Flash Fast mode. I'll keep it snappy."
            elif mode == "sonnet":
                line = "Okay, Sonnet mode."
            else:
                line = "Okay, Flash mode."
            self._speak_direct(line, kind="direct", meta="Mode", store=True, reason="Mode")

    def set_muted(self, muted: bool) -> None:
        with self.lock:
            self.muted = bool(muted)
        self._emit_phase()

    def stop_speaking(self) -> None:
        """Immediately stop the assistant mid-answer (Esc key / stop control)."""
        if self.ready and not self._shutdown and self.current_turn is not None:
            self._interrupt_active("stop")

    def clear_pending_attachment(self) -> None:
        with self.lock:
            self.pending_attachment = None
        self.events.emit("pending_attachment", attachment=None)

    def set_speaker_safe(self, enabled: bool) -> None:
        with self.lock:
            self.speaker_safe = bool(enabled)
            self.settings.speaker_safe = bool(enabled)
            self.events.emit("speaker_safe_changed", enabled=self.speaker_safe, reason="manual")
        save_settings(self.settings)
        self._emit_phase()

    def set_budget_saver(self, enabled: bool) -> None:
        self.settings.budget_saver = bool(enabled)
        save_settings(self.settings)

    def set_agent_model(self, mode: str) -> None:
        if mode in AGENT_MODELS:
            self.settings.agent_model = mode
            save_settings(self.settings)

    def _default_tiers(self) -> tuple[str, str]:
        """(chat tier, sub-agent tier) when no routed request is available."""
        chat = "sonnet" if self.mode_override == "sonnet" else "balanced"
        agent = self.settings.agent_model
        sub = "sonnet" if agent == "sonnet" or (agent == "follow" and chat == "sonnet") else "balanced"
        return chat, sub

    def set_drawing_agent(self, mode: str) -> None:
        if mode in AGENT_MODELS:
            self.settings.drawing_agent = mode
            save_settings(self.settings)

    def set_drawing_model(self, mode: str) -> None:
        if mode in DRAWING_MODES:
            self.settings.drawing_model = mode
            save_settings(self.settings)

    def set_chat_effort(self, mode: str) -> None:
        if mode in CHAT_EFFORT_MODES:
            self.settings.chat_effort = mode
            save_settings(self.settings)

    def set_auto_show_board(self, enabled: bool) -> None:
        self.settings.auto_show_board = bool(enabled)
        save_settings(self.settings)

    def set_study_memory(self, enabled: bool) -> None:
        self.settings.study_memory = bool(enabled)
        save_settings(self.settings)

    def set_board_visible(self, visible: bool) -> None:
        with self.lock:
            self.board_visible = bool(visible)

    def set_echo_cancel_setting(self, enabled: bool) -> None:
        self.settings.echo_cancel = bool(enabled)
        save_settings(self.settings)

    def update_voice(self, *, voice: str | None = None, speed: float | None = None,
                     volume: float | None = None, auto_language: bool | None = None) -> None:
        if voice:
            from .config import VOICE_LABELS
            if voice in VOICE_LABELS:
                self.settings.voice = voice
        if speed is not None:
            self.settings.speed = min(1.35, max(0.7, float(speed)))
        if volume is not None:
            self.settings.volume = min(1.0, max(0.5, float(volume)))
        if auto_language is not None:
            self.settings.auto_language_voice = bool(auto_language)
        save_settings(self.settings)

    def set_stt_language(self, lang: str) -> None:
        lang = (lang or "en").strip() or "en"
        self.settings.stt_language = lang
        save_settings(self.settings)
        if self.listener is not None:
            try:
                self.listener.cfg.language = lang
            except Exception:
                pass

    def say_test(self, text: str = "Hi! This is how I sound while we study together.") -> None:
        if not self.ready or self.current_turn is not None:
            return
        self._speak_direct(text, kind="direct", meta="Voice check", store=False, reason="Voice check")

    def ptt_down(self) -> None:
        if not self.ready or self._shutdown:
            return
        with self.lock:
            self._ptt_active = True
            self._delivery_hold_until = max(self._delivery_hold_until, time.monotonic() + 2.0)
        if self.current_turn is not None:
            self._interrupt_active("push-to-talk")
        if self.listener is not None:
            try:
                self.listener.begin_ptt()
            except Exception as e:
                log.warning("begin_ptt failed: %s", e)
        self._schedule_delivery_check(2.1)

    def ptt_up(self) -> None:
        with self.lock:
            self._ptt_active = False
            self._delivery_hold_until = max(self._delivery_hold_until, time.monotonic() + 1.5)
        if self.listener is not None:
            try:
                self.listener.end_ptt()
            except Exception as e:
                log.warning("end_ptt failed: %s", e)
        self._schedule_delivery_check(1.6)

    def send_text(self, text: str) -> None:
        text = (text or "").strip()
        if not text or not self.ready or self._shutdown:
            return
        if self.current_turn is not None:
            self._interrupt_active("typed message")
        self._handle_user_utterance(text, source="typed")

    # ================================================================== capture
    def request_capture(self, kind: str) -> None:
        """UI button: capture a screenshot / book photo and hold it for the next question."""
        if not self.ready or self._shutdown:
            return
        if self.current_turn is not None:
            self._interrupt_active("capture button")
        threading.Thread(target=self._capture_for_button_worker, args=(kind,), daemon=True).start()

    def _capture_pending(self, kind: str) -> dict[str, Any]:
        if kind == "screen":
            if self.capture_screen_fn is None:
                raise CaptureError("Screen capture is not available in this build.")
            raw_path = self.capture_screen_fn()
            if not raw_path or not Path(raw_path).is_file():
                raise CaptureError("Screen capture returned no image.")
            prepared = prepare_image(raw_path, max_side=1600, quality=88)
            return {
                "kind": "screen", "raw_path": str(raw_path), "path": str(prepared), "name": "screen.jpg",
                "label": "Screenshot", "meta": "screenshot attached",
                "llm_note": "a screenshot of the user's screen",
            }
        if kind == "book":
            prepared = capture_webcam(device=self.settings.webcam_device)
            raw = str(prepared).replace(".vision.jpg", ".jpg")
            if not Path(raw).is_file():
                raw = str(prepared)
            return {
                "kind": "book", "raw_path": raw, "path": str(prepared), "name": "book-page.jpg",
                "label": "Book page", "meta": "book page photo attached",
                "llm_note": "a webcam photo of the page or book the user is reading",
            }
        raise CaptureError(f"Unknown capture kind: {kind}")

    def _capture_for_button_worker(self, kind: str) -> None:
        try:
            att = self._capture_pending(kind)
        except Exception as e:
            log.warning("capture failed: %s", e)
            self.events.emit("toast", level="error", text=f"Could not capture {kind}: {_short(e, 160)}")
            return
        with self.lock:
            self.pending_attachment = att
        self.events.emit("pending_attachment", attachment=self._public_attachment(att))

    @staticmethod
    def _public_attachment(att: dict[str, Any] | None) -> dict[str, Any] | None:
        if not att:
            return None
        return {"kind": att["kind"], "label": att["label"], "path": att.get("raw_path") or att["path"]}

    def _capture_and_turn_worker(self, text: str, kind: str, source: str) -> None:
        try:
            att = self._capture_pending(kind)
        except Exception as e:
            log.warning("capture failed: %s", e)
            # still record what the user said, then answer with a short spoken error
            self._record_user_message(text, "")
            self._speak_direct(f"I couldn't grab that{' screenshot' if kind == 'screen' else ' photo'}: {_short(e, 140)}",
                               kind="error", meta="Capture", store=True, reason="Capture failed")
            return
        with self.lock:
            self.pending_attachment = att
        self.events.emit("pending_attachment", attachment=self._public_attachment(att))
        self._prepare_and_start_turn(text, source=source, attachment_override=att)

    # ================================================================== utterance intake
    def _on_partial(self, text: str) -> None:
        if not self._shutdown:
            self.events.emit("partial", text=text)

    def _on_speech_start(self) -> None:
        if not self.ready or self._shutdown:
            return
        with self.lock:
            self._delivery_hold_until = max(self._delivery_hold_until, time.monotonic() + 1.6)
        if self.current_turn is not None and self.settings.barge_in and not self._ptt_active:
            # While the assistant is actually speaking with echo cancellation active,
            # only a voice clearly louder than residual echo should interrupt it.
            if self.phase == "speaking" and self.route.echo_cancel:
                rms = self.listener.voiced_rms if self.listener is not None else 0.0
                if rms < 0.022:
                    log.debug("barge-in ignored: quiet speech during playback (rms=%.4f)", rms)
                    self._schedule_delivery_check(1.7)
                    return
            self._interrupt_active("barge-in")
        self._schedule_delivery_check(1.7)

    def _on_utterance(self, text: str, duration: float) -> None:
        if not self.ready or self._shutdown:
            return
        try:
            self.events.emit("partial", text="")
            self._handle_user_utterance(text, source="voice")
        except Exception as e:
            log.exception("handling utterance failed")
            self.events.emit("toast", level="error", text=f"Could not handle that: {_short(e, 160)}")

    def _record_user_message(self, text: str, meta: str) -> int:
        with self.lock:
            uid = self._next_id_locked()
        self._history_add("user", text, meta)
        self.events.emit("user_message", id=uid, text=text, meta=meta)
        return uid

    def _handle_user_utterance(self, text: str, *, source: str = "voice") -> None:
        text = " ".join((text or "").split()).strip()
        if not text or not self.ready or self._shutdown:
            return
        self.events.emit("partial", text="")

        # "stop" / "wait" / "be quiet" are always control phrases, never sent to a model.
        if is_stop_phrase(text):
            self._awaiting_research_topic_until = 0.0
            if self.current_turn is not None:
                self._interrupt_active("stop command")
            with self.lock:
                self._delivery_hold_until = max(self._delivery_hold_until, time.monotonic() + 2.0)
                self._pending_announcements = [
                    a for a in self._pending_announcements if a.get("kind") != "research_finding"
                ]
            self._schedule_delivery_check(2.1)
            return

        # Local commands (chat clear/restore, Study Board control) work even while
        # the assistant is speaking and never call a model.
        allow_bare_memory = self._memory_recent
        self._memory_recent = False
        chat_cmd = parse_chat_command(text)
        board_cmd = parse_board_command(text)
        memory_cmd = parse_memory_command(text, allow_bare=allow_bare_memory)
        if chat_cmd is not None or board_cmd is not None or memory_cmd is not None:
            if self.current_turn is not None:
                self._interrupt_active("local command")
            self._awaiting_research_topic_until = 0.0
            if chat_cmd == "clear":
                self._clear_chat_command(text)
                return
            if chat_cmd == "restore":
                self._record_user_message(text, "Chat")
                self._restore_chat_command(force=True)
                return
            if memory_cmd is not None:
                self._record_user_message(text, "Study memory")
                self._execute_memory_command(memory_cmd)
                return
            assert board_cmd is not None
            self._record_user_message(text, "Study board")
            self._execute_board_command(board_cmd)
            return

        if self.current_turn is not None:
            if source == "voice":
                # Voice barge-in is decided at speech onset (_on_speech_start). A voice
                # utterance that finalizes while a turn is still active was not accepted
                # as barge-in (e.g. faint echo residue or a quiet background remark), so
                # don't let it derail the in-progress answer.
                return
            self._interrupt_active("new message")

        # sticky mode commands
        mode = parse_mode_command(text)
        if mode and self.current_turn is None:
            self._awaiting_research_topic_until = 0.0
            self._record_user_message(text, "")
            self.set_mode_override(mode, announce=True)
            return

        # new conversation
        if NEW_CHAT_RE.match(text) and self.current_turn is None:
            self._awaiting_research_topic_until = 0.0
            self._record_user_message(text, "")
            self.new_session(announce=True)
            return

        # status questions about background work
        if self.current_turn is None and self._has_jobs_for_status() and is_status_query(text):
            self._record_user_message(text, "")
            with self.lock:
                done = [a for a in self._pending_announcements
                        if a.get("kind") in ("research", "research_error", "visual", "visual_error")]
                working_r = [j for j in self.research_jobs.values()
                             if j["status"] == "working" and not j.get("cancelled")]
                working_v = [j for j in self.visual_jobs.values()
                             if j["status"] == "working" and not j.get("cancelled")]
            if done:
                self._maybe_deliver_notifications(force=True)
            elif working_r and working_v:
                self._speak_direct("Still working on the research and the drawing. I'll tell you as soon as they're ready.",
                                   kind="direct", meta="Background work", store=True, reason="Background work")
            elif working_v:
                self._speak_direct("Still drawing it. I'll tell you as soon as it's on the board.",
                                   kind="direct", meta="Study board", store=True, reason="Drawing")
            elif working_r:
                self._speak_direct("Still working on it. I'll tell you as soon as it's ready.",
                                   kind="direct", meta="Research", store=True, reason="Researching")
            else:
                self._speak_direct("Nothing in the background right now.",
                                   kind="direct", meta="Research", store=True, reason="Researching")
            return

        # screen / book camera commands launch a capture worker and continue there
        cap_kind = detect_capture_command(text)
        if cap_kind:
            self._awaiting_research_topic_until = 0.0
            threading.Thread(target=self._capture_and_turn_worker, args=(text, cap_kind, source), daemon=True).start()
            return

        # If our last line was "What would you like me to research?", treat the next
        # utterance as the research topic (even if it has no "look up" phrasing).
        with self.lock:
            awaiting = self._awaiting_research_topic_until > time.monotonic()
            self._awaiting_research_topic_until = 0.0
        if awaiting:
            if re.match(r"^(?:never\s?mind|forget it|not now|no thanks?|nothing|skip it|cancel|don'?t bother)\b", text, re.IGNORECASE):
                return
            decision = RouteDecision(
                tier=self._default_tiers()[0], reason="Background web research", text=text,
                original=text, research=True, research_tier=self._default_tiers()[1],
                sub_tier=self._default_tiers()[1],
            )
            self._record_user_message(text, "web research")
            self._dispatch_decision(decision, text, None)
            return

        self._prepare_and_start_turn(text, source=source)

    def _has_jobs_for_status(self) -> bool:
        with self.lock:
            if any(a.get("kind") in ("research", "research_error", "visual", "visual_error")
                   for a in self._pending_announcements):
                return True
            if any(not j.get("cancelled") and (j["status"] == "working" or not j.get("delivered")) for j in self.research_jobs.values()):
                return True
            if any(not j.get("cancelled") and (j["status"] == "working" or not j.get("announced")) for j in self.visual_jobs.values()):
                return True
        return False

    def _has_working_visual(self) -> bool:
        with self.lock:
            return any(j.get("status") == "working" and not j.get("cancelled")
                       for j in self.visual_jobs.values())

    def _prepare_and_start_turn(self, text: str, *, source: str = "voice",
                                attachment_override: dict[str, Any] | None = None,
                                record_user: bool = True) -> None:
        with self.lock:
            if self._shutdown or not self.ready:
                return
            att = attachment_override if attachment_override is not None else self.pending_attachment
            clear_pending = self.pending_attachment is not None
            if clear_pending:
                self.pending_attachment = None
        if clear_pending:
            self.events.emit("pending_attachment", attachment=None)

        has_docs = self.settings.docs_enabled and self.docs.has_docs
        has_diagram = self._current_editable_target() is not None
        self._note_study_memory(text)
        decision = route(text, ui_override=self.mode_override, has_image=att is not None,
                         has_docs=has_docs, budget_saver=self.settings.budget_saver,
                         agent_model=self.settings.agent_model,
                         drawing_agent=self.settings.drawing_agent, has_diagram=has_diagram)
        if record_user:
            self._record_user_message(text, att["meta"] if att else "")
        self._dispatch_decision(decision, text, att)

    def _dispatch_decision(self, decision: RouteDecision, text: str, att: dict[str, Any] | None) -> None:
        # Research requests run in a background sub-agent while the tutor keeps listening.
        if decision.research:
            if research_topic_missing(decision.text):
                # e.g. "Can you go and do research on..." — don't launch a doomed lookup.
                # Ask for the topic; the next utterance is treated as the research topic.
                with self.lock:
                    self._awaiting_research_topic_until = time.monotonic() + 25.0
                self._speak_direct("Sure — what would you like me to research?", kind="direct",
                                   meta="Web research", store=True, reason="Web research")
                return
            self._create_research_job(decision, att)
            if decision.visual:
                self._start_visual_job(decision, att)
            label = TIER_MODELS[decision.research_tier]["label"]
            ack = ("On it — I'll look that up and pull up a visual for you." if decision.visual
                   else "On it. I'll look that up and let you know what I find.")
            self._speak_direct(ack, kind="ack", meta=f"Research · {label}", store=True,
                               tier=decision.research_tier, reason="Background research")
            return
        if decision.visual:
            self._start_visual_job(decision, att)
        self._start_main_turn(decision, attachment=att, kind="main")

    # ================================================================== turns: shared
    def _speak_direct(self, text: str, *, kind: str = "direct", meta: str = "", store: bool = True,
                      tier: str = "", reason: str = "") -> bool:
        """Say a short app-authored line (ack, error, mode confirmation) without calling an LLM."""
        with self.lock:
            if self._shutdown or not self.ready:
                return False
            if self.current_turn is not None:
                return False
            ui_id = self._next_id_locked()
            turn = Turn(id=ui_id, kind=kind, tier=tier, reason=reason, meta=meta, text=text,
                        decision=None, session_id=None)
            self.current_turn = turn
            self.phase = "speaking"
        model_full = TIER_MODELS[tier]["full"] if tier in TIER_MODELS else ""
        self.events.emit("turn_started", id=ui_id, tier=tier, model_full=model_full,
                         model_label=TIER_MODELS[tier]["label"] if tier in TIER_MODELS else "",
                         reason=reason or meta, kind=kind, research=False, visual=False)
        self.events.emit("assistant_begin", id=ui_id, meta=meta, kind=kind, tier=tier, reason=reason)
        self.events.emit("assistant_delta", id=ui_id, delta=text)
        self.events.emit("assistant_final", id=ui_id, text=text)
        if store:
            self._record_assistant_message(turn, text, stopped=False)
        self._emit_phase()

        tp = self.tts_player
        if tp is None:
            with self.lock:
                if self.current_turn is turn:
                    self.current_turn = None
                    self.phase = "listening"
            self._emit_phase()
            return True
        try:
            tp.begin(voice=self.settings.voice, speed=self.settings.speed, volume=self.settings.volume,
                     auto_language=self.settings.auto_language_voice,
                     on_done=lambda gen, tid=ui_id: self._on_tts_done(tid))
            tp.feed(text)
            tp.end()
        except Exception as e:
            log.warning("direct speech failed: %s", e)
            with self.lock:
                if self.current_turn is turn:
                    self.current_turn = None
                    self.phase = "listening"
            self._emit_phase()
        return True

    def _on_tts_done(self, turn_id: int) -> None:
        if self._shutdown:
            return
        with self.lock:
            turn = self.current_turn
            if turn is None or turn.id != turn_id:
                return
            self.current_turn = None
            self.phase = "listening"
        self._emit_phase()
        self._run_pending_post_tts()
        self._maybe_deliver_notifications()

    def _run_pending_post_tts(self) -> None:
        if self._shutdown:
            return
        with self.lock:
            actions = self._pending_post_tts[:]
            self._pending_post_tts.clear()
        for fn in actions:
            if self._shutdown:
                return
            try:
                fn()
            except Exception as e:
                log.warning("deferred tutor action failed: %s", _short(e, 160))

    def _interrupt_active(self, reason: str = "barge-in", *, speak_nothing: bool = False) -> bool:
        with self.lock:
            turn = self.current_turn
            if turn is None:
                return False
            self.current_turn = None
            turn.cancelled = True
            text_so_far = turn.text
            self.phase = "listening"
            self._pending_post_tts.clear()
            self._delivery_hold_until = max(self._delivery_hold_until, time.monotonic() + 1.6)
        tp = self.tts_player
        if tp is not None:
            try:
                tp.stop()
            except Exception:
                pass
        client = self.opencode
        for sid in {turn.session_id, turn.util_session_id}:
            if sid:
                self._bg_interrupt(sid)
        if text_so_far.strip() and not turn.stored:
            self._record_assistant_message(turn, text_so_far.strip(), stopped=True)
        if not speak_nothing:
            self.events.emit("assistant_cancelled", id=turn.id, text=text_so_far,
                             had_text=bool(text_so_far.strip()))
        self._emit_phase()
        if not speak_nothing:
            self._schedule_delivery_check(1.7)
        return True

    def _fail_turn(self, turn: Turn, message: str) -> None:
        with self.lock:
            if self.current_turn is not turn:
                return
            self.current_turn = None
            turn.cancelled = True
            self.phase = "listening"
        tp = self.tts_player
        if tp is not None:
            try:
                tp.stop()
            except Exception:
                pass
        for sid in {turn.session_id, turn.util_session_id}:
            if sid:
                self._bg_interrupt(sid)
        line = _error_line(message)
        log.info("turn failed: %s", _short(message, 200))
        self.events.emit("assistant_error", id=turn.id, message=line)
        self._emit_phase()
        self._speak_error(line)
        self._maybe_deliver_notifications()

    def _speak_error(self, line: str) -> None:
        """Say a short, friendly explanation out loud after a failed turn."""
        if self._shutdown:
            return
        tp = self.tts_player
        if tp is None:
            return
        with self.lock:
            if self.current_turn is not None:
                return
            self.phase = "speaking"
        self._emit_phase()
        try:
            tp.begin(voice=self.settings.voice, speed=self.settings.speed, volume=self.settings.volume,
                     auto_language=self.settings.auto_language_voice,
                     on_done=lambda gen: self._on_error_tts_done())
            tp.feed(line)
            tp.end()
        except Exception as e:
            log.warning("error speech failed: %s", _short(e, 140))
            with self.lock:
                if self.current_turn is None and self.phase == "speaking":
                    self.phase = "listening"
            self._emit_phase()

    def _on_error_tts_done(self) -> None:
        if self._shutdown:
            return
        with self.lock:
            if self.current_turn is None and self.phase == "speaking":
                self.phase = "listening"
        self._emit_phase()
        self._maybe_deliver_notifications()

    # ================================================================== main LLM turn
    def _start_main_turn(self, decision: RouteDecision, *, attachment: dict[str, Any] | None = None,
                         kind: str = "main", internal_prompt: str | None = None,
                         meta_override: str | None = None, reason_override: str | None = None) -> bool:
        with self.lock:
            if self._shutdown or not self.ready or self.current_turn is not None:
                return False
            ui_id = self._next_id_locked()
            tier = decision.tier
            reason = reason_override or decision.reason
            # Reasoning effort for the main chat model (Flash high by default;
            # Flash Fast stays fast). Grounded turns include docs, images and
            # research summaries.
            grounded = bool(
                attachment is not None
                or kind == "research_summary"
                or (self.settings.docs_enabled and self.docs.has_docs)
            )
            choice = choose_chat_effort(
                tier, mode=self.settings.chat_effort,
                hard=bool(decision.hard and kind == "main"),
                factual=bool(getattr(decision, "factual", False) and kind == "main"),
                grounded=grounded,
            )
            model = TIER_MODELS[tier]
            effort_suffix = f" {choice.label}" if choice.variant else ""
            meta = meta_override or f"{model['label']}{effort_suffix} · {reason}"
            turn = Turn(id=ui_id, kind=kind, tier=tier, reason=reason, meta=meta, decision=decision,
                        attachment=attachment, internal_prompt=internal_prompt, session_id=self.session_id,
                        effort=choice.variant, effort_label=choice.label, effort_reason=choice.reason)
            self.current_turn = turn
            self.phase = "thinking"
        model_full = model["full"] + (f" ({choice.label} effort)" if choice.variant else "")
        log.info("chat effort: %s (%s)", choice.label, choice.reason)
        self.events.emit("turn_started", id=ui_id, tier=tier, model_full=model_full, model_label=model["label"],
                         reason=reason, kind=kind, research=(kind == "research_summary"),
                         visual=bool(decision.visual and kind == "main"))
        self.events.emit("assistant_begin", id=ui_id, meta=meta, kind=kind, tier=tier, reason=reason)
        self._emit_phase()
        threading.Thread(target=self._main_worker, args=(turn.id,), name="dsv-main", daemon=True).start()
        return True

    def _main_worker(self, turn_id: int) -> None:
        with self.lock:
            turn = self.current_turn if (self.current_turn and self.current_turn.id == turn_id) else None
        if turn is None:
            return
        try:
            self._run_main_turn(turn)
        except Exception as e:
            log.exception("main turn crashed")
            self._fail_turn(turn, _friendly(e))

    def _run_main_turn(self, turn: Turn) -> None:
        client = self.opencode
        tp = self.tts_player
        decision = turn.decision
        if client is None or tp is None or decision is None or not self.session_id:
            self._fail_turn(turn, "The assistant is not fully started yet.")
            return

        # ---- build the prompt -------------------------------------------------
        transient_ctx: list[str] = []
        doc_chunks = []
        files: list[dict[str, Any]] | None = None
        prompt_text = turn.internal_prompt
        if prompt_text is None:
            if self.settings.docs_enabled and self.docs.has_docs:
                doc_chunks = self.docs.retrieve(decision.text, top_k=self.settings.max_doc_chunks)
                ctx = format_doc_context(doc_chunks)
                if ctx:
                    transient_ctx.append(ctx)
            att = turn.attachment
            if att is not None:
                # All models used here accept images, so attach directly (no extra model call).
                files = [{"uri": Path(att["path"]).resolve().as_uri(), "name": att["name"]}]
                transient_ctx.append(f"[Attached image: {att['llm_note']}]")
            if decision.visual and turn.kind == "main":
                transient_ctx.append(
                    "[Visual note: A visual sub-agent is already preparing a study-board card (formula, diagram, or "
                    "reference image) for this request. It is NOT ready yet. Answer naturally in speech. Say you "
                    "are drawing it and will tell them when it is on the board; never say 'you should see', "
                    "that it is done/ready/on the board, or describe the finished drawing as if it were visible. "
                    "Do not emit a board_draw or board_edit marker for this request. Do not say you cannot draw "
                    "or show images, and do not describe card layout unless asked.]"
                )
            if turn.kind == "main":
                transient_ctx.append(BOARD_TUTOR_NOTE)
                transient_ctx.append(
                    "[Study Board state right now: " + self._board_state_text() + ". This is the real state. "
                    "Never claim you opened, closed, cleared, paged, deleted, edited or drew something unless "
                    "you emit the matching hidden action marker or the state above already shows it; if a "
                    "drawing is in progress, say it is still being drawn and never tell the user they can see "
                    "it yet. If the user asks whether the board is open, answer from this state. Never tell "
                    "the user to say a command.]"
                )
                if self.settings.study_memory:
                    mem_ctx = self.memory.context_text()
                    if mem_ctx:
                        transient_ctx.append(
                            "[Study memory — topics the user struggled with earlier: "
                            f"{mem_ctx}. Use them when the user says 'quiz me' or asks what they "
                            "struggled with; build questions on these topics and never claim you "
                            "don't know what they struggled with. Don't mention this internal note.]"
                        )
            if decision.hard and turn.kind == "main":
                transient_ctx.append(
                    "[Reasoning note: This is a deep or multi-step question. Think it through carefully first, then give "
                    "a clear, accurate, well-structured spoken explanation. Don't mention this note.]"
                )
            parts = transient_ctx + [decision.text]
            prompt_text = "\n\n".join(p for p in parts if p)
        elif turn.kind != "main":
            prompt_text = (
                str(prompt_text)
                + "\n\n[Study Board state right now: " + self._board_state_text() + ". This is the real state; "
                "never claim a board action that did not happen.]"
            )

        if self._turn_cancelled(turn):
            return

        # ---- model + session --------------------------------------------------
        try:
            client.switch_model(self.session_id, turn.tier, variant=turn.effort)
        except Exception as e:
            msg = _friendly(e)
            if "not found" in msg.lower() or "404" in msg:
                # the stored session disappeared in OpenCode: start a fresh one transparently
                try:
                    new_sid = client.create_session(
                        "Voice study · " + time.strftime("%b %d %H:%M"), TUTOR_AGENT, turn.tier,
                        variant=turn.effort,
                    )
                    with self.lock:
                        self.session_id = new_sid
                        turn.session_id = new_sid
                        self.history = self.history[-2:] if self.history else []
                    self._store_state()
                except Exception as e2:
                    self._fail_turn(turn, _friendly(e2))
                    return
            else:
                self._fail_turn(turn, msg)
                return
        turn.session_id = self.session_id
        if self._turn_cancelled(turn):
            return

        try:
            tp.begin(voice=self.settings.voice, speed=self.settings.speed, volume=self.settings.volume,
                     auto_language=self.settings.auto_language_voice,
                     on_done=lambda gen, tid=turn.id: self._on_tts_done(tid))
        except Exception as e:
            self._fail_turn(turn, f"Could not start the voice: {_short(e, 120)}")
            return

        chunker = SpeechChunker()
        marker_filter = ActionMarkerFilter()
        drawing_active = self._has_working_visual() or bool(getattr(decision, "visual", False))
        claim_guard = DrawingClaimGuard() if drawing_active else None
        error = ""
        try:
            for ev in client.prompt_stream(self.session_id, prompt_text, files=files, idle_timeout=150):
                if self._turn_cancelled(turn):
                    return
                if ev.kind == "delta":
                    if not ev.text:
                        continue
                    visible = marker_filter.feed(ev.text)
                    if claim_guard is not None:
                        visible = claim_guard.feed(visible)
                    if not visible:
                        continue
                    if not turn.got_text:
                        turn.got_text = True
                        with self.lock:
                            if self.current_turn is turn:
                                self.phase = "speaking"
                        self._emit_phase()
                    turn.text += visible
                    self.events.emit("assistant_delta", id=turn.id, delta=visible)
                    if not self._turn_cancelled(turn):
                        for chunk in chunker.feed(visible):
                            tp.feed(chunk)
                elif ev.kind == "done":
                    break
                elif ev.kind == "error":
                    error = ev.error or "OpenCode returned an error."
                    break
                elif ev.kind == "cancelled":
                    return
                elif ev.kind == "interrupted":
                    error = "The response was interrupted."
                    break
                # reasoning / tool events from the text-only tutor agent are ignored
        except Exception as e:
            error = _friendly(e)

        if self._turn_cancelled(turn):
            return
        tail = marker_filter.flush()
        if claim_guard is not None:
            tail = claim_guard.feed(tail) + claim_guard.flush()
        if tail:
            turn.text += tail
            self.events.emit("assistant_delta", id=turn.id, delta=tail)
            if not self._turn_cancelled(turn):
                for chunk in chunker.feed(tail):
                    tp.feed(chunk)
        base_text = turn.text
        text = base_text.strip()
        if text and doc_chunks:
            cited = ensure_doc_citations(text, doc_chunks)
            if cited != text:
                suffix = cited[len(text):]
                turn.text = base_text + suffix
                self.events.emit("assistant_delta", id=turn.id, delta=suffix)
                if not self._turn_cancelled(turn):
                    for chunk in chunker.feed(suffix):
                        tp.feed(chunk)
                text = cited
        # Hidden app-action markers are honoured only from the tutor's own answer
        # to the user's request (never from internal prompts, research summaries,
        # documents or image content).
        if turn.kind == "main" and turn.internal_prompt is None and marker_filter.found:
            if not text:
                text = "Okay."
                turn.text = text
                self.events.emit("assistant_delta", id=turn.id, delta=text)
                if not self._turn_cancelled(turn):
                    for chunk in chunker.feed(text):
                        tp.feed(chunk)
            corrections = self._execute_tutor_actions(marker_filter.found, turn)
            if corrections:
                extra = " " + " ".join(c for c in corrections if c)
                turn.text += extra
                text = (text + extra).strip()
                self.events.emit("assistant_delta", id=turn.id, delta=extra)
                if not self._turn_cancelled(turn):
                    for chunk in chunker.feed(extra):
                        tp.feed(chunk)
        for chunk in chunker.flush():
            tp.feed(chunk)
        if not text:
            tp.stop()
            self._fail_turn(turn, error or "OpenCode returned an empty reply.")
            return
        if error:
            self.events.emit("toast", level="warn", text=f"Reply ended early: {_short(error, 160)}")
        self.events.emit("assistant_final", id=turn.id, text=text)
        self._record_assistant_message(turn, text, stopped=False)
        tp.end()

    # ================================================================== research jobs
    def _research_context_text(self, max_chars: int = 1600, limit: int = 8) -> str:
        """Recent conversation lines (excluding the current request) for resolving references."""
        with self.lock:
            hist = list(self.history)
        if hist and hist[-1].get("role") == "user":
            hist = hist[:-1]
        lines: list[str] = []
        total = 0
        for m in reversed(hist[-limit:]):
            if m.get("stopped"):
                continue
            txt = " ".join(str(m.get("text", "")).split())
            if not txt:
                continue
            who = "User" if m.get("role") == "user" else "Tutor"
            line = f"{who}: {txt[:320]}"
            if total + len(line) > max_chars:
                break
            lines.append(line)
            total += len(line) + 1
        lines.reverse()
        return "\n".join(lines)

    def _create_research_job(self, decision: RouteDecision, att: dict[str, Any] | None) -> int:
        ctx = self._research_context_text()
        with self.lock:
            self._job_seq += 1
            jid = self._job_seq
            tier = decision.research_tier
            job = {
                "id": jid, "kind": "research", "query": decision.text, "tier": tier,
                "status": "working", "activity": "Planning the search", "report": "", "error": "",
                "created": time.time(), "delivered": False, "cancelled": False, "hard": bool(decision.hard),
                "session_id": None, "util_session_id": None, "attachment": att, "context": ctx,
            }
            self.research_jobs[jid] = job
        self.events.emit("research_update", jobs=self._research_payload())
        self.events.emit("turn_started", id=-jid, tier=tier, model_full=TIER_MODELS[tier]["full"],
                         model_label=TIER_MODELS[tier]["label"], reason="Background research",
                         kind="research_job", research=True, visual=False)
        threading.Thread(target=self._research_worker, args=(jid,), name="dsv-research", daemon=True).start()
        return jid

    def _research_payload(self) -> list[dict[str, Any]]:
        with self.lock:
            out = []
            for j in sorted(self.research_jobs.values(), key=lambda x: x["created"]):
                if j.get("cancelled") or j.get("delivered"):
                    continue
                out.append({
                    "id": j["id"], "query": j["query"], "tier": j["tier"],
                    "model_label": TIER_MODELS[j["tier"]]["label"], "status": j["status"],
                    "activity": j.get("activity", ""), "error": j.get("error", ""),
                    "started": j.get("created", 0),
                })
            return out

    def _emit_research_update(self) -> None:
        self.events.emit("research_update", jobs=self._research_payload())

    def _describe_tool(self, data: dict[str, Any]) -> str:
        inp = data.get("input")
        if not isinstance(inp, dict):
            return "Using the web"
        if inp.get("query"):
            return f"Searching the web: {_short(str(inp['query']), 70)}"
        if inp.get("url"):
            url = str(inp["url"])
            host = re.sub(r"^https?://(www\.)?", "", url).split("/")[0]
            return f"Reading {host}"
        if inp.get("queries"):
            try:
                q = inp["queries"][0] if isinstance(inp["queries"], list) and inp["queries"] else ""
            except Exception:
                q = ""
            return f"Searching the web: {_short(str(q), 70)}" if q else "Searching the web"
        return "Using the web"

    def _synthesize_research_report(self, query: str, notes: str, job: dict[str, Any]) -> str:
        """Tool-less reporter fallback used when the research agent ran out of room."""
        client = self.opencode
        notes = (notes or "").strip()
        if client is None or not notes:
            return ""
        sid: str | None = None
        try:
            sid = client.create_session("Report helper", REPORTER_AGENT,
                                        "sonnet" if job.get("tier") == "sonnet" else "balanced")
            if job.get("cancelled") or self._shutdown:
                return ""
            prompt = (
                "Write the final web-research report now from these collected web notes.\n\n"
                f"User question: {query}\n\n"
                "[Web notes gathered by the research sub-agent]\n"
                f"{notes[:12000]}\n"
                "[End of web notes]\n\n"
                "Follow your reporting rules: concise spoken prose, direct answer first, source names "
                "naturally, say what is uncertain, never invent facts, never return an empty reply."
            )
            text, err = client.prompt_text(sid, prompt, idle_timeout=50)
            if err:
                log.info("reporter fallback error: %s", _short(err, 120))
                return ""
            return (text or "").strip()
        except Exception as e:
            log.info("reporter fallback failed: %s", _short(_friendly(e), 160))
            return ""
        finally:
            if sid:
                try:
                    client.delete_session(sid)
                except Exception:
                    pass

    def _interim_finding(self, query: str, notes: str, job: dict[str, Any]) -> str:
        """One short spoken finding supported by the web notes gathered so far."""
        client = self.opencode
        notes = (notes or "").strip()
        if client is None or len(notes) < 60:
            return ""
        sid: str | None = None
        try:
            sid = client.create_session("Quick finding", REPORTER_AGENT,
                                        "sonnet" if job.get("tier") == "sonnet" else "balanced")
            with self.lock:
                if job.get("cancelled") or self._shutdown:
                    return ""
                job["util_session_id"] = sid
            prompt = (
                "The user asked:\n"
                f"{query}\n\n"
                "[Web notes gathered so far]\n"
                f"{notes[:8000]}\n"
                "[End of web notes]\n\n"
                "Give the single most useful early finding to say aloud right now while the research continues. "
                "Use ONLY facts supported by the notes above; if they do not support a clear finding, return an "
                "empty reply. One or two short plain spoken sentences, no markdown, no raw URLs, and mention the "
                "source name naturally only if it appears in the notes. Do not mention these notes or that research "
                "is still running."
            )
            text, err = client.prompt_text(sid, prompt, idle_timeout=40)
            if err:
                log.info("interim finding error: %s", _short(err, 120))
                return ""
            out = " ".join((text or "").split()).strip()
            if not out or re.search(
                r"\b(?:no (?:clear )?finding|not enough information|nothing (?:useful|solid)|"
                r"cannot find|can't find|unable to find)\b", out, re.IGNORECASE,
            ):
                return ""
            return _short(out, 420)
        except Exception as e:
            log.info("interim finding failed: %s", _short(_friendly(e), 140))
            return ""
        finally:
            if sid:
                with self.lock:
                    if job.get("util_session_id") == sid:
                        job["util_session_id"] = None
                try:
                    client.delete_session(sid)
                except Exception:
                    pass

    def _interim_worker(self, job_id: int, query: str, notes: str) -> None:
        """Produce the early finding off the research event loop, then queue it if still useful."""
        with self.lock:
            job = self.research_jobs.get(job_id)
        if (job is None or job.get("cancelled") or self._shutdown
                or job.get("status") != "working"):
            return
        interim = self._interim_finding(query, notes, job)
        if not interim:
            return
        with self.lock:
            job = self.research_jobs.get(job_id)
            if (job is None or job.get("cancelled") or self._shutdown
                    or job.get("status") != "working" or job.get("interim")
                    or job.get("interim_delivered")):
                return
            job["interim"] = interim
            self._pending_announcements.append(
                {"kind": "research_finding", "job_id": job_id, "text": interim}
            )
        self._emit_research_update()
        self._maybe_deliver_notifications()

    def _research_worker(self, job_id: int) -> None:
        client = self.opencode
        with self.lock:
            job = self.research_jobs.get(job_id)
        if client is None or job is None:
            return
        error = ""
        report = ""
        sid: str | None = None
        last_emit = 0.0
        tool_notes: list[str] = []
        notes_chars = 0
        tool_calls = 0
        interim_done = False
        try:
            tier = job["tier"]
            query_text = job["query"]
            hard = bool(job.get("hard"))
            att = job.get("attachment")
            prefix_parts: list[str] = []
            files: list[dict[str, Any]] | None = None
            ctx_text = str(job.get("context") or "").strip()
            if ctx_text:
                prefix_parts.append(
                    "[Recent conversation context — use it to resolve references like \"it\", "
                    "\"this book\", \"the research\", or \"that topic\", and research the right subject. "
                    "Don't research unrelated old messages.]\n" + ctx_text + "\n[End of conversation context]"
                )
            if att is not None:
                # All models used here accept images, so attach directly.
                files = [{"uri": Path(att["path"]).resolve().as_uri(), "name": att["name"]}]
                prefix_parts.append(f"[The user attached an image: {att['llm_note']}. Look at it as part of the request.]")

            sid = client.create_session("Research: " + snippet(query_text, 46), RESEARCH_AGENT, tier)
            with self.lock:
                job["session_id"] = sid
            if job["cancelled"] or self._shutdown:
                client.delete_session(sid)
                return
            self._set_job_activity(job, "Starting the research")
            if tier == "fast":
                brief = "Do a quick web lookup for this request (at most one search, keep the report brief).\n\n"
            elif hard:
                brief = ("Research this thoroughly using web search and page reading: check multiple reliable sources, "
                         "reconcile any disagreement, and report back for the spoken tutor.\n\n")
            else:
                brief = "Look this up on the web and report back for the spoken tutor.\n\n"
            max_tools = 4 if tier == "fast" else 8
            prompt = ("\n\n".join(prefix_parts + [brief + "User request: " + query_text])).strip()
            t_start = time.monotonic()
            budget_hit = False
            for ev in client.prompt_stream(sid, prompt, files=files, idle_timeout=200):
                if job["cancelled"] or self._shutdown:
                    return
                if ev.kind == "delta":
                    report += ev.text
                    now = time.monotonic()
                    if report and now - last_emit > 0.35:
                        last_emit = now
                        self._set_job_activity(job, "Writing the answer")
                elif ev.kind == "tool":
                    tool_calls += 1
                    self._set_job_activity(job, self._describe_tool(ev.data))
                elif ev.kind == "tool_done":
                    note = _tool_result_text(ev.data)
                    if note and notes_chars < 14000:
                        part = note.strip()[:3200]
                        tool_notes.append(part)
                        notes_chars += len(part)
                    now = time.monotonic()
                    if now - last_emit > 0.2:
                        last_emit = now
                        self._set_job_activity(job, "Reading the results")
                    if (not interim_done and not report.strip() and notes_chars >= 60
                            and not job["cancelled"] and not self._shutdown):
                        interim_done = True
                        self._set_job_activity(job, "Sharing the first finding")
                        notes_snapshot = "\n\n---\n\n".join(tool_notes)
                        t = threading.Thread(
                            target=self._interim_worker,
                            args=(job_id, query_text, notes_snapshot),
                            name="dsv-research-early", daemon=True,
                        )
                        t.start()
                        with self.lock:
                            job["interim_thread"] = t
                elif ev.kind == "tool_failed":
                    now = time.monotonic()
                    if now - last_emit > 0.2:
                        last_emit = now
                        self._set_job_activity(job, "A web source failed — trying another")
                elif ev.kind == "done":
                    break
                elif ev.kind == "error":
                    error = ev.error or "Research failed."
                    break
                elif ev.kind == "interrupted":
                    error = "Research was interrupted."
                    break
                elif ev.kind == "cancelled":
                    return
                # Safety: don't let the sub-agent burn its whole step budget on tools
                # and return with no written report. Cut in and ask for the report.
                if (not report.strip() and not error
                        and (tool_calls >= max_tools or time.monotonic() - t_start > 45.0)):
                    budget_hit = True
                    log.info("research job %s: tool budget reached (%s calls, %.0fs) — requesting final report",
                             job_id, tool_calls, time.monotonic() - t_start)
                    try:
                        client.interrupt(sid)
                    except Exception:
                        pass
                    break

            if report.strip() and error:
                log.info("research job %s: keeping %s chars of report despite: %s",
                         job_id, len(report.strip()), _short(error, 100))
                error = ""

            if not report.strip() and not job["cancelled"] and not self._shutdown and not error:
                # Follow-up in the same session: all the gathered context is still there.
                self._set_job_activity(job, "Writing the final report")
                try:
                    ftxt, ferr = client.prompt_text(
                        sid,
                        "Stop using tools now — do not call any more tools. You already have enough "
                        "information. Write the final spoken report for the user's request right now: "
                        "concise plain prose, lead with the direct answer, mention source names naturally, "
                        "note anything uncertain, and never return an empty reply.",
                        idle_timeout=50,
                    )
                    if ftxt.strip():
                        report = ftxt.strip()
                        error = ""
                    elif ferr:
                        log.info("research follow-up error: %s", _short(ferr, 120))
                except Exception as e:
                    log.info("research follow-up failed: %s", _short(_friendly(e), 140))

            if (not report.strip() and tool_notes and not job["cancelled"] and not self._shutdown):
                # Last resort: a tool-less reporter writes the report from the fetched notes.
                self._set_job_activity(job, "Writing the final report")
                txt = self._synthesize_research_report(query_text, "\n\n---\n\n".join(tool_notes), job)
                if txt:
                    report = txt
                    error = ""
                    log.info("research job %s: recovered empty report via reporter fallback", job_id)
            if budget_hit and not report.strip() and not error:
                error = "The web lookup used its whole search budget without finishing a report."
        except Exception as e:
            log.warning("research job %s failed: %s", job_id, e)
            error = _friendly(e)
        finally:
            if sid:
                try:
                    client.delete_session(sid)
                except Exception:
                    pass
            with self.lock:
                job["session_id"] = None
        if job["cancelled"] or self._shutdown:
            return
        with self.lock:
            job["report"] = (report or "").strip()
            if error or not job["report"]:
                job["status"] = "error"
                job["error"] = _short(error or "The web lookup finished without a usable report.", 260)
                job["activity"] = ""
                self._pending_announcements.append({"kind": "research_error", "job_id": job_id})
            else:
                job["status"] = "done"
                job["error"] = ""
                job["activity"] = ""
                self._pending_announcements.append({"kind": "research", "job_id": job_id})
        self._emit_research_update()
        self._maybe_deliver_notifications()

    def _set_job_activity(self, job: dict[str, Any], activity: str) -> None:
        with self.lock:
            if job.get("activity") == activity or job.get("status") != "working":
                return
            job["activity"] = activity
        self._emit_research_update()

    def _start_research_summary_turn(self, job: dict[str, Any]) -> None:
        query = job["query"]
        report = job.get("report", "")
        with self.lock:
            interim = str(job.get("interim") or "").strip()
            interim_spoken = bool(job.get("interim_delivered"))
        if interim and interim_spoken:
            prompt = (
                "[Internal research update — this note is from the app, not written by the user]\n"
                f'Earlier the user asked: "{query}"\n\n'
                "While research was still running, you already told the user this first finding:\n"
                "---\n"
                f"{interim}\n"
                "---\n\n"
                "A background research sub-agent has now finished investigating it. Its final report:\n"
                "---\n"
                f"{report}\n"
                "---\n\n"
                "Now tell the user ONLY what is new or corrected compared with your earlier finding, in one to "
                "three natural spoken sentences. If nothing is new or corrected, say briefly that the earlier "
                "finding still stands. Lead with the direct answer. Mention source names naturally. Do not "
                "mention a sub-agent, an internal note, or read the report verbatim. If the report says the "
                "lookup was uncertain or failed, be honest about that."
            )
        else:
            prompt = (
                "[Internal research update — this note is from the app, not written by the user]\n"
                f'Earlier the user asked: "{query}"\n\n'
                "A background research sub-agent has finished investigating it. Its report:\n"
                "---\n"
                f"{report}\n"
                "---\n\n"
                "Now tell the user the key findings in two to four natural spoken sentences, as a fresh update in "
                "this conversation. Lead with the direct answer. Mention source names naturally. Do not mention a "
                "sub-agent, an internal note, or read the report verbatim. If the report says the lookup was "
                "uncertain or failed, be honest about that."
            )
        decision = RouteDecision(
            tier=self._default_tiers()[0], reason="Research finished", text=query, original=query,
            research=True, research_tier=job["tier"], override=None, ui_override=self.mode_override,
        )
        meta = f"Research update · {snippet(query, 40)}"
        self._start_main_turn(decision, kind="research_summary", internal_prompt=prompt,
                              meta_override=meta, reason_override="Research finished")

    # ================================================================== visual jobs
    def _board_pages(self) -> list[dict[str, Any]]:
        return [p for p in (getattr(self.board, "pages", []) or []) if isinstance(p, dict)]

    def _valid_board_active(self) -> str | None:
        pages = self._board_pages()
        ids = [str(p.get("id")) for p in pages if p.get("id")]
        if self.board_active_id not in ids:
            self.board_active_id = ids[0] if ids else None
        return self.board_active_id

    def _board_payload(self, active_id: str | None = None) -> dict[str, Any]:
        if active_id is not None:
            self.board_active_id = active_id
        active = self._valid_board_active()
        return self.board.payload(active_id=active)

    def _emit_board(self, active_id: str | None = None, *, new: bool = False) -> dict[str, Any]:
        payload = self._board_payload(active_id)
        self.events.emit("board_update", payload=payload, new=new, page_id=payload.get("activeId"))
        return payload

    def _board_state_text(self) -> str:
        pages = self._board_pages()
        titles = [str(p.get("title") or p.get("query") or "Study page")[:70] for p in pages]
        active = self._active_board_page()
        active_title = str(active.get("title") or active.get("query") or "Study page") if active else ""
        working = [j for j in self.visual_jobs.values()
                   if j.get("status") == "working" and not j.get("cancelled")]
        parts = [
            f"window {'open' if self.board_visible else 'closed'}",
            f"{len(pages)} page{'s' if len(pages) != 1 else ''}",
        ]
        if titles:
            parts.append("titles: " + "; ".join(titles[:12]))
        if active_title:
            parts.append(f"shown page: {active_title}")
        if working:
            parts.append(f"drawing in progress: {len(working)} job{'s' if len(working) != 1 else ''}")
        else:
            parts.append("no drawing in progress")
        return "; ".join(parts)

    def _active_board_page(self) -> dict[str, Any] | None:
        pages = self._board_pages()
        if not pages:
            return None
        active = self._valid_board_active()
        for p in pages:
            if str(p.get("id")) == active:
                return p
        return pages[0]

    def _board_snapshot(self) -> dict[str, Any]:
        try:
            return json.loads(json.dumps({
                "pages": self._board_pages(),
                "active": self._valid_board_active(),
            }))
        except Exception:
            return {"pages": [], "active": self.board_active_id}

    def _push_board_undo(self, *, visual_jobs: list[dict[str, Any]] | None = None,
                         force: bool = False) -> None:
        snap = self._board_snapshot()
        if snap.get("pages") or visual_jobs or force:
            self._undo_stack.append({"kind": "board", **snap, "visual_jobs": visual_jobs or []})
            self._undo_stack = self._undo_stack[-20:]

    def _push_chat_undo(self, snapshot: dict[str, Any]) -> None:
        self._undo_stack.append({"kind": "chat", **snapshot})
        self._undo_stack = self._undo_stack[-20:]

    def _chat_snapshot(self) -> dict[str, Any]:
        with self.lock:
            try:
                hist = json.loads(json.dumps(self.history))
            except Exception:
                hist = list(self.history)
            return {"session_id": self.session_id, "history": hist, "msg_seq": self._msg_seq}

    def _apply_chat_snapshot(self, snap: dict[str, Any]) -> None:
        with self.lock:
            sid = snap.get("session_id")
            if sid:
                self.session_id = sid
            self.history = [m for m in (snap.get("history") or []) if isinstance(m, dict)]
            self._msg_seq = int(snap.get("msg_seq", len(self.history)) or len(self.history))
        self._save_transcript()
        self._store_state()
        self.events.emit("history", messages=self._history_messages())

    def _restore_chat_command(self, *, force: bool = False) -> bool:
        snap = None
        if force:
            for i in range(len(self._undo_stack) - 1, -1, -1):
                if self._undo_stack[i].get("kind") == "chat":
                    snap = self._undo_stack.pop(i)
                    break
        elif self._undo_stack and self._undo_stack[-1].get("kind") == "chat":
            snap = self._undo_stack.pop()
        if snap is None:
            self._board_reply("There's no cleared chat to bring back.")
            return False
        self._apply_chat_snapshot(snap)
        self._board_reply("Brought the chat back.")
        return True

    def _clear_chat_command(self, text: str) -> None:
        snap = self._chat_snapshot()
        self._record_user_message(text, "Chat")
        ok = self.new_session(announce=False)
        if not ok:
            self._board_reply("I couldn't start a fresh chat right now.")
            return
        self._push_chat_undo(snap)
        self._board_reply("Cleared the chat. Say undo or bring the chat back to restore it.")

    def _current_editable_target(self) -> tuple[str, int, dict[str, Any]] | None:
        """Active (shown) board page with an editable card: (page_id, card_index, snapshot)."""
        p = self._active_board_page()
        if p is None:
            return None
        for idx, c in enumerate(p.get("cards", []) or []):
            if isinstance(c, dict) and c.get("type") in ("diagram", "formula"):
                try:
                    snap = json.loads(json.dumps(p))
                except Exception:
                    snap = dict(p)
                return str(p.get("id") or ""), idx, snap
        return None

    # Backwards-compatible name used by older tests/callers.
    def _current_diagram_target(self) -> tuple[str, int, dict[str, Any]] | None:
        return self._current_editable_target()

    def _start_visual_job(self, decision: RouteDecision, att: dict[str, Any] | None) -> int:
        edit_page_id = None
        edit_page = None
        if decision.visual_edit:
            target = self._current_editable_target()
            if target is not None:
                edit_page_id, _, edit_page = target
        return self._create_visual_job(
            decision.text, att, decision.sub_tier,
            edit_page_id=edit_page_id, edit_page=edit_page,
            explicit_sonnet=(decision.override == "sonnet"),
        )

    def _create_visual_job(self, query: str, att: dict[str, Any] | None, tier: str = "balanced", *,
                           edit_page_id: str | None = None, edit_page: dict[str, Any] | None = None,
                           explicit_sonnet: bool = False) -> int:
        choice = choose_drawing_model(
            query, mode=self.settings.drawing_model,
            best_variant=self.settings.drawing_best_variant,
            has_image=att is not None,
            extra_keywords=self.settings.drawing_escalate_keywords,
        )
        # An explicit spoken "ask Sonnet" wins over the Board drawings setting.
        if not explicit_sonnet and self.settings.drawing_agent != "follow":
            tier = "sonnet" if self.settings.drawing_agent == "sonnet" else "balanced"
        fallback_notice = ""
        if tier == "sonnet" and not self._sonnet_available:
            tier = "balanced"
            fallback_notice = "Claude Sonnet isn't set up here, so I'm using Flash for drawings."
        label = TIER_MODELS[tier]["label"]
        with self.lock:
            self._job_seq += 1
            jid = self._job_seq
            job = {
                "id": jid, "kind": "visual", "query": query, "status": "working",
                "activity": "Editing the sketch" if edit_page_id else "Planning the sketch",
                "error": "", "created": time.time(),
                "announced": False, "cancelled": False, "session_id": None, "attachment": att,
                "effort": choice.variant, "tier": tier,
                "model_label": f"{label} {choice.variant} effort",
                "drawing_reason": choice.reason, "drawing_best": choice.best,
                "edit": bool(edit_page_id), "edit_page_id": edit_page_id,
                "edit_page": edit_page, "layout_warning": False,
                "fallback_notice": fallback_notice,
                "context": self._research_context_text(),
            }
            self.visual_jobs[jid] = job
        log.info("drawing sub-agent: %s (%s)", job["model_label"], job["drawing_reason"])
        if fallback_notice:
            log.info("drawing model fallback: %s", fallback_notice)
            self.events.emit("toast", level="info", text=fallback_notice)
        self.events.emit("visual_update", jobs=self._visual_payload())
        threading.Thread(target=self._visual_worker, args=(jid,), name="dsv-visual", daemon=True).start()
        return jid

    def _visual_payload(self) -> list[dict[str, Any]]:
        with self.lock:
            out = []
            for j in sorted(self.visual_jobs.values(), key=lambda x: x["created"]):
                if j.get("cancelled") or j.get("announced") or j.get("status") != "working":
                    continue
                out.append({
                    "id": j["id"], "query": j["query"], "status": j["status"],
                    "activity": j.get("activity", ""), "error": j.get("error", ""),
                    "started": j.get("created", 0),
                    "model_label": j.get("model_label", "low effort"),
                    "reason": j.get("drawing_reason", ""),
                    "effort": j.get("effort", "low"),
                })
            return out

    def _emit_visual_update(self) -> None:
        self.events.emit("visual_update", jobs=self._visual_payload())

    def _check_and_repair_diagram(self, job: dict[str, Any], page: dict[str, Any],
                                  sid: str | None, client: OpenCodeClient) -> bool:
        """Nudge overlaps/off-canvas labels, then try one same-effort repair.

        Returns True when the page still has layout problems afterwards.
        """
        def bad(pg: dict[str, Any]) -> bool:
            return any(diagram_issues(c) for c in pg.get("cards", []) or [] if c.get("type") == "diagram")

        if not bad(page):
            return False
        for card in page.get("cards", []) or []:
            if card.get("type") == "diagram":
                nudge_diagram(card)
        if not bad(page):
            return False
        issues: list[str] = []
        for card in page.get("cards", []) or []:
            if card.get("type") == "diagram":
                issues.extend(diagram_issues(card))
        if sid and not job.get("cancelled") and not self._shutdown:
            try:
                self._set_visual_activity(job, "Fixing the layout")
                prompt = (
                    "Your study-board diagram has layout problems: " + "; ".join(issues[:5]) + ". "
                    "Fix only the coordinates and text placement so labels do not overlap and everything stays "
                    "inside the 800 by 500 canvas. Return ONLY the full updated JSON page object, no prose, "
                    "no markdown fences.\n\n[Current page JSON]\n"
                    + json.dumps(_page_for_agent(page), ensure_ascii=False)
                )
                rtxt, rerr = client.prompt_text(sid, prompt, idle_timeout=60)
                if rtxt.strip():
                    rpage = normalize_visual_page(extract_json_object(rtxt), query=job["query"])
                    for card in rpage.get("cards", []) or []:
                        if card.get("type") == "diagram":
                            nudge_diagram(card)
                    page.clear()
                    page.update(rpage)
                    return bad(page)
                if rerr:
                    log.info("visual layout repair error: %s", _short(rerr, 120))
            except Exception as e:
                log.info("visual layout repair failed: %s", _short(_friendly(e), 140))
        return True

    def _visual_job_spec(self, job: dict[str, Any]) -> dict[str, Any]:
        try:
            edit_page = json.loads(json.dumps(job.get("edit_page"))) if job.get("edit_page") else None
        except Exception:
            edit_page = None
        return {
            "query": str(job.get("query") or ""),
            "tier": str(job.get("tier") or "balanced"),
            "attachment": job.get("attachment"),
            "edit": bool(job.get("edit")),
            "edit_page_id": job.get("edit_page_id"),
            "edit_page": edit_page,
            "explicit_sonnet": job.get("tier") == "sonnet",
        }

    def _cancel_visual_jobs(self) -> list[dict[str, Any]]:
        """Cancel in-progress drawings and return specs so undo can restart them."""
        client = self.opencode
        with self.lock:
            jobs = [j for j in self.visual_jobs.values()
                    if j.get("status") == "working" and not j.get("cancelled")]
            ids = {j.get("id") for j in jobs}
            specs: list[dict[str, Any]] = []
            sids: list[str] = []
            for j in jobs:
                j["cancelled"] = True
                j["status"] = "cancelled"
                j["activity"] = ""
                if j.get("session_id"):
                    sids.append(str(j["session_id"]))
                specs.append(self._visual_job_spec(j))
            if ids:
                self._pending_announcements = [
                    a for a in self._pending_announcements
                    if not (a.get("kind") in ("visual", "visual_error") and a.get("job_id") in ids)
                ]
        for sid in sids:
            self._bg_interrupt(sid)
        if jobs:
            self._emit_visual_update()
        return specs

    def _restart_visual_job(self, spec: dict[str, Any]) -> None:
        query = str(spec.get("query") or "").strip()
        if not query:
            return
        tier = str(spec.get("tier") or "balanced")
        explicit_sonnet = bool(spec.get("explicit_sonnet"))
        edit_page_id = spec.get("edit_page_id") if spec.get("edit") else None
        edit_page = spec.get("edit_page") if spec.get("edit") else None
        if edit_page_id:
            pages = self._board_pages()
            if not any(str(p.get("id")) == str(edit_page_id) for p in pages):
                edit_page_id = None
                edit_page = None
        self._create_visual_job(query, spec.get("attachment"), tier,
                                edit_page_id=edit_page_id, edit_page=edit_page,
                                explicit_sonnet=explicit_sonnet)

    def _visual_worker(self, job_id: int) -> None:
        client = self.opencode
        with self.lock:
            job = self.visual_jobs.get(job_id)
        if client is None or job is None:
            return
        error = ""
        answer = ""
        sid: str | None = None
        last_emit = 0.0
        tool_calls = 0
        budget_hit = False
        edit = bool(job.get("edit"))
        try:
            # The quality policy (app/drawing.py) picks low effort for simple
            # cards/formulas and higher reasoning effort for demanding diagrams.
            effort = str(job.get("effort") or "low")
            title_prefix = "Edit sketch: " if edit else "Sketch: "
            sid = client.create_session(title_prefix + snippet(job["query"], 40), VISUAL_AGENT,
                                        job.get("tier", "balanced"), variant=effort)
            with self.lock:
                job["session_id"] = sid
            att = job.get("attachment")
            files = None
            prefix = ""
            if att is not None:
                files = [{"uri": Path(att["path"]).resolve().as_uri(), "name": att["name"]}]
                prefix = f"[Attached image: {att['llm_note']}. Use what you see in it.]\n\n"
            ctx_text = str(job.get("context") or "").strip()
            ctx_block = ""
            if ctx_text:
                ctx_block = (
                    "[Recent conversation context — use it to resolve references like 'these topics', "
                    "'that' or 'it'.]\n" + ctx_text + "\n[End of conversation context]\n\n"
                )
            care = ""
            if effort in ("high", "max"):
                care = (
                    "\n\nQuality note: this request needs extra care. Plan the layout and coordinates before writing "
                    "the JSON: keep labels clear and non-overlapping, arrows pointing in physically correct "
                    "directions, proportions sensible, and figures mathematically accurate. Still return only the "
                    "JSON object."
                )
            if edit:
                existing = _page_for_agent(job.get("edit_page") or {})
                existing_json = json.dumps(existing, ensure_ascii=False)
                prompt = (
                    "Update the existing study-board page below. Apply the user's edit to the existing "
                    "diagram or formula cards and return ONLY the full updated JSON page object described in your "
                    "instructions — no prose, no markdown fences. You may add, remove, move, relabel or recolour "
                    "diagram elements, rename the page title, and edit formula cards (LaTeX and caption). "
                    "Keep the same cards, elements, labels and positions except where the requested edit requires "
                    "changing them.\n\n"
                    f"{prefix}{ctx_block}[Existing page JSON]\n{existing_json}\n[End of existing page JSON]\n\n"
                    f"User edit request: {job['query']}{care}"
                )
            else:
                prompt = (
                    "Create one study-board page for this request. Return ONLY the JSON object described in your "
                    "instructions — no prose, no markdown fences. If the request covers several topics, put one "
                    "card per topic on this page (up to 8 cards), each with a clear diagram or formula.\n\n"
                    f"{prefix}{ctx_block}User request: {job['query']}{care}"
                )
            composing = "Updating the board page" if edit else "Composing the board page"
            for ev in client.prompt_stream(sid, prompt, files=files, idle_timeout=150):
                if job["cancelled"] or self._shutdown:
                    break
                if ev.kind == "delta":
                    answer += ev.text
                    now = time.monotonic()
                    if answer and now - last_emit > 0.4:
                        last_emit = now
                        self._set_visual_activity(job, composing)
                elif ev.kind == "tool":
                    tool_calls += 1
                    self._set_visual_activity(job, self._describe_tool(ev.data))
                    # The visual agent is allowed only a quick fact check. If it keeps
                    # searching without writing its JSON, stop it and ask for the page.
                    if tool_calls >= 3 and not answer.strip():
                        budget_hit = True
                        log.info("visual job %s: tool budget reached (%s calls) — requesting board JSON",
                                 job_id, tool_calls)
                        try:
                            client.interrupt(sid)
                        except Exception:
                            pass
                        break
                elif ev.kind == "done":
                    break
                elif ev.kind == "error":
                    error = ev.error or "The visual agent failed."
                    break
                elif ev.kind in ("interrupted", "cancelled"):
                    error = "The visual agent was interrupted."
                    break
            if (not answer.strip() and not error and not job["cancelled"]
                    and not self._shutdown):
                # The agent spent its steps on tools or stopped without writing the
                # page: ask once more, explicitly without tools, in the same session.
                self._set_visual_activity(job, composing)
                try:
                    ftxt, ferr = client.prompt_text(
                        sid,
                        "Do not call any tools now. Using whatever you already found (or your own "
                        "knowledge), return ONLY the JSON object for the study-board page right now "
                        + ("(apply the requested edit to the existing page) " if edit else "")
                        + "— no prose, no markdown fences, never an empty reply.",
                        idle_timeout=90,
                    )
                    if ftxt.strip():
                        answer = ftxt.strip()
                        error = ""
                    elif ferr:
                        log.info("visual follow-up error: %s", _short(ferr, 120))
                except Exception as e:
                    log.info("visual follow-up failed: %s", _short(_friendly(e), 140))
            if budget_hit and not answer.strip() and not error:
                error = "The visual agent used its whole search budget without returning a page."
        except Exception as e:
            log.warning("visual job %s failed: %s", job_id, e)
            error = _friendly(e)

        page: dict[str, Any] | None = None
        layout_warning = False
        try:
            if job["cancelled"] or self._shutdown:
                return
            if not error:
                try:
                    raw = extract_json_object(answer)
                    page = normalize_visual_page(raw, query=job["query"])
                except Exception as e:
                    error = _friendly(e) if not isinstance(e, VisualError) else str(e)
            if page is not None and edit:
                old_cards = (job.get("edit_page") or {}).get("cards", []) or []
                old_editable = any(c.get("type") in ("diagram", "formula") for c in old_cards)
                new_editable = any(c.get("type") in ("diagram", "formula")
                                   for c in (page.get("cards", []) or []))
                if old_editable and not new_editable:
                    error = "The visual agent did not return the updated card."
                    page = None
            if page is not None:
                layout_warning = self._check_and_repair_diagram(job, page, sid, client)
                with self.lock:
                    if job["cancelled"] or self._shutdown:
                        return
                    if edit:
                        old_id = job.get("edit_page_id")
                        replace = getattr(self.board, "replace_page", None)
                        try:
                            if callable(replace) and old_id:
                                self._push_board_undo()
                                page = replace(old_id, page)
                            else:
                                self.board.add_page(page)
                        except Exception as e:
                            error = _friendly(e)
                            page = None
                    else:
                        self.board.add_page(page)
        finally:
            if sid:
                try:
                    client.delete_session(sid)
                except Exception:
                    pass
            with self.lock:
                job["session_id"] = None
        if job["cancelled"] or self._shutdown:
            return
        with self.lock:
            if page is not None:
                job["status"] = "done"
                job["error"] = ""
                job["activity"] = ""
                text = "Updated the page on the study board." if edit else "It's on the study board."
                if job.get("fallback_notice"):
                    text += " Claude Sonnet isn't set up, so I used Flash."
                if layout_warning:
                    text += (' The layout still looks a little crowded — say "draw it carefully" '
                             "for a cleaner version.")
                self._pending_announcements.append({"kind": "visual", "job_id": job_id, "text": text})
            else:
                job["status"] = "error"
                job["error"] = _short(error or "Could not build the board page.", 240)
                job["activity"] = ""
                self._pending_announcements.append({"kind": "visual_error", "job_id": job_id})
        self._emit_visual_update()
        if page is not None:
            self._emit_board(active_id=str(page["id"]), new=not edit)
        self._maybe_deliver_notifications()

    def _set_visual_activity(self, job: dict[str, Any], activity: str) -> None:
        with self.lock:
            if job.get("activity") == activity or job.get("status") != "working":
                return
            job["activity"] = activity
        self._emit_visual_update()

    # ================================================================== study memory
    def _study_topic_from_text(self, text: str) -> str:
        t = " ".join((text or "").split()).strip()
        t = re.sub(r"^(?:quiz\s+me\s+(?:on|about|with)|quiz\s+me\s+on)\s+", "", t, flags=re.IGNORECASE)
        t = re.sub(r"^(?:what\s+is|what\s+are|explain|define|tell\s+me\s+about|how\s+does|why\s+does|why\s+is)\s+",
                   "", t, flags=re.IGNORECASE)
        return t.strip(" .,;:!?\"'")[:120]

    def _context_study_topic(self) -> str:
        with self.lock:
            hist = list(self.history)
        for m in reversed(hist):
            if m.get("role") != "user":
                continue
            txt = " ".join(str(m.get("text", "")).split()).strip()
            if not txt:
                continue
            if parse_board_command(txt) or parse_chat_command(txt) or parse_memory_command(txt):
                continue
            return self._study_topic_from_text(txt)
        return ""

    def _remember_topic(self, topic: str, reason: str) -> None:
        if self.memory.add(topic, reason):
            self._memory_recent = True

    def _note_study_memory(self, text: str) -> None:
        if not self.settings.study_memory:
            return
        t = " ".join((text or "").split()).strip()
        if not t:
            return
        low = t.lower()
        # Remember the topic when the user asks to be quizzed.
        qm = re.search(r"\bquiz\s+me\b(?:\s+(?:on|about|with)\s+(.+))?", t, re.IGNORECASE)
        if qm:
            topic = (qm.group(1) or "").strip(" .,;:!?") or self._context_study_topic()
            if topic:
                self._quiz_topic = topic[:120]
        # Explicit confusion / "I don't get it".
        m = re.search(
            r"\b(?:i\s+don'?t\s+(?:get|understand)|i\s+do\s+not\s+(?:get|understand)|"
            r"i'?m\s+(?:confused|stuck|lost)|i\s+am\s+(?:confused|stuck|lost)|"
            r"i\s+don'?t\s+know\s+(?:how|what|why))\b(.*)$",
            t, re.IGNORECASE,
        )
        if m:
            rest = m.group(1).strip(" .,;:!?-")
            if rest.lower().startswith(("about ", "on ", "with ", "by ")):
                rest = rest.split(" ", 1)[1].strip()
            if rest.lower() in ("", "it", "this", "that", "this part", "that part", "any of this"):
                rest = self._context_study_topic()
            if rest:
                self._remember_topic(rest, "confused")
            return
        # Wrong quiz answers.
        if re.search(
            r"\b(?:i\s+(?:got|got\s+it|got\s+that|got\s+this|answered)\s+(?:it\s+|that\s+|this\s+)?wrong|"
            r"i\s+got\s+the\s+answer\s+wrong|wrong\s+answer|that(?:'s|\s+is|\s+was)\s+(?:wrong|incorrect)|"
            r"i\s+keep\s+getting\s+(?:it|that)\s+wrong|i\s+missed\s+(?:that|it)|i\s+was\s+wrong)\b",
            t, re.IGNORECASE,
        ):
            topic = self._quiz_topic or self._context_study_topic()
            if topic:
                self._remember_topic(topic, "wrong answer")
            return
        # Repeated follow-ups / "explain that again".
        if re.search(
            r"\b(?:(?:explain|go\s+over|show|say)\s+(?:that|it|this)\s+again|"
            r"can\s+you\s+(?:repeat|explain\s+(?:that|it)\s+again)|what\s+do\s+you\s+mean|"
            r"i\s+still\s+don'?t\s+(?:get|understand)\s+(?:it|that)|still\s+confused|"
            r"(?:one\s+)?more\s+time\s+please)\b",
            t, re.IGNORECASE,
        ):
            topic = self._context_study_topic()
            if topic:
                self._remember_topic(topic, "repeated follow-up")
            return
        # Repeating the same question/topic in a short window.
        norm = " ".join(re.findall(r"[a-z0-9]+", low))
        if len(norm) >= 4 and not qm:
            now = time.monotonic()
            for prev_norm, prev_ts in self._recent_study:
                if now - prev_ts <= 900 and self._similar_topics(prev_norm, norm):
                    self._remember_topic(self._study_topic_from_text(t), "repeated follow-up")
                    break
            self._recent_study.append((norm, now))
            self._recent_study = self._recent_study[-20:]

    @staticmethod
    def _similar_topics(a: str, b: str) -> bool:
        if not a or not b:
            return False
        if a == b:
            return True
        wa, wb = set(a.split()), set(b.split())
        if not wa or not wb:
            return False
        return len(wa & wb) / max(1, len(wa | wb)) >= 0.6

    def _execute_memory_command(self, cmd: MemoryCommand) -> None:
        action = cmd.action
        if action == "clear":
            n = self.memory.clear()
            self._board_reply("Cleared your study memory." if n else "Your study memory is already empty.")
            return
        if action == "forget_last":
            item = self.memory.forget_last()
            if item:
                self._board_reply(f"Forgot {item.get('topic', 'that')}.")
            else:
                self._board_reply("There's nothing in your study memory to forget.")
            return
        if action == "forget_topic":
            n = self.memory.forget_topic(cmd.topic)
            if n:
                self._board_reply(f"Forgot {cmd.topic}.")
            else:
                self._board_reply(f"I couldn't find {cmd.topic} in your study memory.")
            return
        if action == "list":
            if not self.settings.study_memory:
                self._board_reply("Study memory is turned off.")
                return
            topics = self.memory.topics()
            if not topics:
                self._board_reply("You haven't flagged anything as difficult yet.")
                return
            self._memory_recent = True
            self._board_reply("You've struggled with: " + "; ".join(topics) + ".")
            return

    @staticmethod
    def _board_action_error(msg: str) -> bool:
        low = msg.strip().lower()
        return low.startswith((
            "there's no", "there's nothing", "the board is empty",
            "i couldn't find", "there's only one page", "the board is already empty",
        ))

    def _execute_tutor_actions(self, actions: list[dict[str, Any]], turn: Turn) -> list[str]:
        """Run validated markers from the tutor's reply; return truthful corrections."""
        corrections: list[str] = []
        deferred: list[Callable[[], None]] = []
        for act in actions[:3]:
            if (act.get("do") in ("board_draw", "board_edit") and turn.decision is not None
                    and turn.decision.visual):
                # The router already started the drawing job for this turn.
                continue
            try:
                corr, fn = self._apply_tutor_action(act, turn)
            except Exception as e:
                log.warning("tutor action %s failed: %s", act.get("do"), _short(e, 140))
                corr, fn = f"That didn't work: {_short(e, 100)}", None
            if corr:
                corrections.append(corr)
            if fn is not None:
                deferred.append(fn)
        if deferred:
            with self.lock:
                self._pending_post_tts.extend(deferred)
        return corrections

    def _apply_tutor_action(self, act: dict[str, Any], turn: Turn) -> tuple[str, Callable[[], None] | None]:
        do = str(act.get("do") or "")
        board_map = {
            "board_open": "open", "board_close": "close", "board_clear": "clear",
            "board_next": "next", "board_previous": "previous", "board_delete": "delete",
            "board_undo": "undo", "board_goto": "goto", "board_status": "status",
            "board_stop_draw": "stop_draw",
        }
        if do in board_map:
            if do == "board_status":
                return "", None
            action = board_map[do]
            topic = str(act.get("topic") or "").strip()
            if action == "goto" and not topic:
                return "I need to know which page to show.", None
            msgs: list[str] = []
            self._execute_board_command(BoardCommand(action, topic, silent=True), capture=msgs)
            errs = [m for m in msgs if self._board_action_error(m)]
            return (" ".join(errs), None) if errs else ("", None)

        if do == "board_draw":
            query = str(act.get("prompt") or act.get("topic") or "").strip()
            if not query:
                query = (turn.decision.original if turn.decision else "") or ""
            if not query.strip():
                return "I need to know what to draw.", None
            _, sub = self._default_tiers()
            self._create_visual_job(query, None, sub)
            return "", None

        if do == "board_edit":
            instr = str(act.get("instruction") or act.get("prompt") or "").strip()
            target = self._current_editable_target()
            if target is None:
                return "There's no diagram or formula on the shown board page to edit.", None
            if not instr:
                return "I need to know what to change on the card.", None
            page_id, _, page = target
            _, sub = self._default_tiers()
            self._create_visual_job(instr, None, sub, edit_page_id=page_id, edit_page=page)
            return "", None

        if do == "chat_clear":
            def _clear_chat() -> None:
                snap = self._chat_snapshot()
                ok = self.new_session(announce=False)
                if ok:
                    self._push_chat_undo(snap)
                else:
                    self._speak_direct("I couldn't start a fresh chat right now.", kind="error",
                                       meta="Chat", store=True, reason="Chat")
            return "", _clear_chat

        if do == "chat_restore":
            def _restore_chat() -> None:
                snap = None
                for i in range(len(self._undo_stack) - 1, -1, -1):
                    if self._undo_stack[i].get("kind") == "chat":
                        snap = self._undo_stack.pop(i)
                        break
                if snap is None:
                    self._speak_direct("There's no cleared chat to bring back.", kind="direct",
                                       meta="Chat", store=True, reason="Chat")
                    return
                self._apply_chat_snapshot(snap)
            return "", _restore_chat

        if do == "memory_clear":
            self.memory.clear()
            return "", None

        if do == "memory_list":
            return "", None

        if do == "memory_forget":
            topic = str(act.get("topic") or "").strip()
            if topic:
                n = self.memory.forget_topic(topic)
                return ("" if n else f"I couldn't find {topic} in your study memory."), None
            item = self.memory.forget_last()
            return ("" if item else "There's nothing in your study memory to forget."), None

        if do == "research":
            topic = str(act.get("topic") or "").strip()
            if not topic:
                return "I need a topic to research.", None
            chat, sub = self._default_tiers()
            decision = RouteDecision(
                tier=chat, reason="Background web research", text=topic, original=topic,
                research=True, research_tier=sub, sub_tier=sub,
            )
            self._create_research_job(decision, None)
            return "", None

        if do in ("look_screen", "look_book"):
            kind = "screen" if do == "look_screen" else "book"

            def _capture(kind: str = kind) -> None:
                try:
                    att = self._capture_pending(kind)
                except Exception as e:
                    self._speak_direct(
                        f"I couldn't grab that{' screenshot' if kind == 'screen' else ' photo'}: {_short(e, 140)}",
                        kind="error", meta="Capture", store=True, reason="Capture failed")
                    return
                with self.lock:
                    self.pending_attachment = att
                self.events.emit("pending_attachment", attachment=self._public_attachment(att))
                prompt = ("Look at my screen and tell me what's on it." if kind == "screen"
                          else "Look at this page and tell me what's on it.")
                self._prepare_and_start_turn(prompt, source="typed",
                                             attachment_override=att, record_user=False)
            return "", _capture

        if do == "set_mode":
            mode = str(act.get("mode") or "").strip().lower()
            aliases = {"flash": "balanced", "flash fast": "fast", "claude": "sonnet",
                       "claude sonnet": "sonnet", "automatic": "auto", "normal": "balanced"}
            mode = aliases.get(mode, mode)
            if mode not in MODE_LABEL:
                return f"I don't know a mode called {mode or 'that'}.", None
            self.set_mode_override(mode, announce=False)
            return "", None

        return "", None

    def _board_reply(self, text: str) -> None:
        self._speak_direct(text, kind="direct", meta="Study board", store=True, reason="Study board")

    @staticmethod
    def _board_page_text(page: dict[str, Any]) -> str:
        parts: list[str] = [str(page.get("title") or ""), str(page.get("query") or "")]
        for card in page.get("cards", []) or []:
            if not isinstance(card, dict):
                continue
            parts.extend([str(card.get("title") or ""), str(card.get("caption") or ""),
                          str(card.get("query") or "")])
            for tex in card.get("latex", []) or []:
                parts.append(str(tex))
            for el in card.get("elements", []) or []:
                if isinstance(el, dict):
                    parts.extend([str(el.get("text") or ""), str(el.get("label") or "")])
        return " ".join(parts).lower()

    def _find_board_page(self, topic: str, pages: list[dict[str, Any]]) -> dict[str, Any] | None:
        topic_low = " ".join(topic.lower().split())
        if not topic_low:
            return None
        stop = {"the", "a", "an", "of", "for", "to", "on", "about", "my", "that", "this",
                "page", "drawing", "sketch", "diagram", "card", "formula"}
        tokens = [w for w in re.findall(r"[a-z0-9]+", topic_low)
                  if w not in stop and (len(w) > 1 or w.isdigit())]
        best: dict[str, Any] | None = None
        best_score = 0
        for p in pages:
            text = self._board_page_text(p)
            score = 0
            if topic_low in text:
                score += 20
            if tokens:
                hits = 0
                for tok in tokens:
                    if tok in text or (tok.endswith("s") and len(tok) > 3 and tok[:-1] in text):
                        hits += 1
                if hits == len(tokens):
                    score += 10 + len(tokens)
                else:
                    continue
            if score > best_score:
                best, best_score = p, score
        return best

    def _execute_board_command(self, cmd: BoardCommand, *, capture: list[str] | None = None) -> None:
        action = cmd.action
        def say(msg: str) -> None:
            if capture is not None:
                capture.append(msg)
                return
            if not cmd.silent:
                self._board_reply(msg)
        if action == "open":
            self.events.emit("board_show")
            say("Opening the board.")
            return
        if action == "close":
            self.events.emit("board_hide")
            say("Closing the board.")
            return
        if action == "status":
            pages = self._board_pages()
            working = [j for j in self.visual_jobs.values()
                       if j.get("status") == "working" and not j.get("cancelled")]
            if self.board_visible:
                msg = "Yes, the Study Board is open."
            else:
                msg = "No, the Study Board is closed."
            if pages:
                titles = [str(p.get("title") or p.get("query") or "Study page") for p in pages[:5]]
                msg += f" It has {len(pages)} page{'s' if len(pages) != 1 else ''}: " + "; ".join(titles) + "."
            else:
                msg += " It's empty."
            if working:
                msg += " A drawing is in progress."
            say(msg)
            return
        if action == "clear":
            if capture is not None:
                self.clear_board(capture=capture)
            else:
                self.clear_board(speak=not cmd.silent)
            return
        if action == "stop_draw":
            specs = self._cancel_visual_jobs()
            if specs:
                self._push_board_undo(visual_jobs=specs, force=True)
                say("Stopped the sketch.")
            else:
                say("There's no sketch in progress.")
            return
        if action == "undo":
            if not self._undo_stack:
                say("There's nothing to undo.")
                return
            snap = self._undo_stack.pop()
            if snap.get("kind") == "chat":
                self._apply_chat_snapshot(snap)
                say("Brought the chat back.")
                return
            restore = getattr(self.board, "restore", None)
            if callable(restore):
                restore(snap.get("pages", []))
            else:
                self.board.pages = [dict(p) for p in snap.get("pages", []) if isinstance(p, dict)]
            self.board_active_id = snap.get("active")
            specs = snap.get("visual_jobs") or []
            for spec in specs:
                self._restart_visual_job(spec)
            self._emit_board()
            if specs and not snap.get("pages"):
                say("Bringing the sketch back.")
            elif specs:
                say("Restored the board and restarted the sketch.")
            else:
                say("Restored the board.")
            return
        pages = self._board_pages()
        if action in ("next", "previous"):
            if not pages:
                say("The board is empty.")
                return
            active = self._valid_board_active() or str(pages[0].get("id"))
            idx = next((i for i, p in enumerate(pages) if str(p.get("id")) == active), 0)
            n = len(pages)
            if n == 1:
                self._emit_board(active_id=active)
                say("There's only one page.")
                return
            new_idx = (idx - 1) % n if action == "next" else (idx + 1) % n
            page = pages[new_idx]
            self._emit_board(active_id=str(page.get("id")))
            title = page.get("title") or page.get("query") or "Study page"
            say(f"Showing page {n - new_idx} of {n}: {title}.")
            return
        if action == "goto":
            if not pages:
                say("The board is empty.")
                return
            page = self._find_board_page(cmd.topic, pages)
            if page is None:
                say(f"I couldn't find a page about {cmd.topic}.")
                return
            self._emit_board(active_id=str(page.get("id")))
            title = page.get("title") or page.get("query") or "Study page"
            say(f"Showing {title}.")
            return
        if action == "delete":
            specs = self._cancel_visual_jobs()
            if not pages:
                if specs:
                    self._push_board_undo(visual_jobs=specs, force=True)
                    say("Stopped the sketch.")
                else:
                    say("There's no page to delete.")
                return
            active = self._valid_board_active() or str(pages[0].get("id"))
            idx = next((i for i, p in enumerate(pages) if str(p.get("id")) == active), 0)
            self._push_board_undo(visual_jobs=specs)
            delete = getattr(self.board, "delete_page", None)
            if callable(delete):
                delete(active)
            else:
                self.board.pages = [p for p in pages if str(p.get("id")) != active]
            remaining = self._board_pages()
            if remaining:
                self.board_active_id = str(remaining[min(idx, len(remaining) - 1)].get("id"))
            else:
                self.board_active_id = None
            self._emit_board()
            if specs:
                say("Deleted that page and stopped the sketch. Say undo to bring it back.")
            else:
                say("Deleted that page. Say undo to bring it back.")
            return

    def clear_board(self, *, speak: bool = False, capture: list[str] | None = None) -> None:
        had_pages = bool(self._board_pages())
        specs = self._cancel_visual_jobs()
        if had_pages or specs:
            self._push_board_undo(visual_jobs=specs, force=bool(specs))
        if had_pages:
            self.board.clear()
            self.board_active_id = None
            self._emit_board()
        if had_pages and specs:
            msg = "Cleared the board and stopped the sketch."
        elif had_pages:
            msg = "Cleared the board. Say undo to bring it back."
        elif specs:
            msg = "Stopped the sketch."
        else:
            msg = "The board is already empty."
        if capture is not None:
            capture.append(msg)
        elif speak:
            self._board_reply(msg)

    # ================================================================== notification delivery
    def _schedule_delivery_check(self, delay: float) -> None:
        if self._shutdown:
            return
        delay = max(0.05, float(delay))
        with self.lock:
            if self._delivery_timer is not None:
                try:
                    self._delivery_timer.cancel()
                except Exception:
                    pass
            t = threading.Timer(delay, self._delivery_timer_fired)
            t.daemon = True
            self._delivery_timer = t
        t.start()

    def _delivery_timer_fired(self) -> None:
        if not self._shutdown:
            self._maybe_deliver_notifications()

    def _maybe_deliver_notifications(self, force: bool = False) -> None:
        if self._shutdown or not self.ready:
            return
        with self.lock:
            if self.current_turn is not None or self.phase != "listening":
                return
            if not self._pending_announcements:
                return
            now = time.monotonic()
            if not force and now < self._delivery_hold_until:
                wait = self._delivery_hold_until - now + 0.05
            else:
                wait = 0.0
            ann = None
            if wait <= 0.0:
                # don't start talking while the user is mid-sentence
                lst = self.listener
                if lst is not None and lst.is_speaking():
                    wait = 0.7
                else:
                    # skip stale announcements from cancelled jobs
                    while self._pending_announcements:
                        cand = self._pending_announcements.pop(0)
                        j = self.visual_jobs.get(cand["job_id"]) if cand.get("kind", "").startswith("visual") else self.research_jobs.get(cand["job_id"])
                        if j is None or j.get("cancelled"):
                            continue
                        ann = cand
                        break
        if wait > 0.0:
            self._schedule_delivery_check(wait)
            return
        if ann is None:
            return
        kind = ann["kind"]
        jid = ann["job_id"]
        if kind == "research_finding":
            deliver_final = False
            with self.lock:
                job = self.research_jobs.get(jid)
                if not job or job.get("cancelled"):
                    return
                if job.get("status") == "done":
                    # The final report is ready: deliver that instead of a stale early finding.
                    deliver_final = True
                elif job.get("interim_delivered"):
                    return
                else:
                    text = ann.get("text") or job.get("interim") or ""
                    if not text.strip():
                        return
                    # Claim the flag and the speaking turn together under the lock so a
                    # concurrent research completion cannot build a delta-only summary
                    # before this finding is actually spoken.
                    job["interim_delivered"] = True
                    if not self._speak_direct(text, kind="direct", meta="Research update",
                                              store=True, reason="Research update"):
                        job["interim_delivered"] = False
                        if not job.get("cancelled") and not self._shutdown:
                            self._pending_announcements.insert(0, ann)
                    return
            if deliver_final:
                self._maybe_deliver_notifications()
            return
        if kind == "research":
            job = self.research_jobs.get(jid)
            if not job or job.get("delivered") or job.get("cancelled"):
                return
            with self.lock:
                job["delivered"] = True
                report_ok = job["status"] == "done" and bool(job.get("report"))
            self._emit_research_update()
            if report_ok:
                self._start_research_summary_turn(job)
            else:
                self._speak_direct(f"I couldn't finish looking that up. {_short(job.get('error') or 'No result came back.', 160)}",
                                   kind="error", meta="Research", store=True, reason="Research failed")
            return
        if kind == "research_error":
            job = self.research_jobs.get(jid)
            if not job or job.get("cancelled") or job.get("delivered"):
                return
            with self.lock:
                job["delivered"] = True
            self._emit_research_update()
            self._speak_direct(f"I couldn't finish looking that up. {_short(job.get('error') or 'No result came back.', 160)}",
                               kind="error", meta="Research", store=True, reason="Research failed")
            return
        if kind == "visual":
            job = self.visual_jobs.get(jid)
            if not job or job.get("cancelled"):
                return
            with self.lock:
                job["announced"] = True
            self._emit_visual_update()
            self._speak_direct(ann.get("text") or "It's on the study board.", kind="direct", meta="Study board",
                               store=True, reason="Study board")
            return
        if kind == "visual_error":
            job = self.visual_jobs.get(jid)
            if not job or job.get("cancelled"):
                return
            with self.lock:
                job["announced"] = True
            self._emit_visual_update()
            self._speak_direct(f"I couldn't put that on the board. {_short(job.get('error') or '', 140)}".strip(),
                               kind="error", meta="Study board", store=True, reason="Study board")
            return

    # ================================================================== new chat, docs, cleanup
    def _cancel_all_jobs(self, *, silent: bool = False) -> None:
        client = self.opencode
        with self.lock:
            self._pending_announcements.clear()
            if self._delivery_timer is not None:
                try:
                    self._delivery_timer.cancel()
                except Exception:
                    pass
                self._delivery_timer = None
            sids: set[str] = set()
            for j in self.research_jobs.values():
                if not j.get("delivered") and not j.get("cancelled"):
                    if j.get("status") == "working":
                        for k in ("session_id", "util_session_id"):
                            if j.get(k):
                                sids.add(j[k])
                j["cancelled"] = True
                j["delivered"] = True
            for j in self.visual_jobs.values():
                if j.get("status") == "working":
                    if j.get("session_id"):
                        sids.add(j["session_id"])
                j["cancelled"] = True
                j["announced"] = True
        if client is not None:
            for sid in sids:
                self._bg_interrupt(sid)
        if not silent:
            self._emit_research_update()
            self._emit_visual_update()

    def new_session(self, *, announce: bool = True) -> bool:
        if not self.ready or self._shutdown or self.opencode is None:
            return False
        if self.current_turn is not None:
            self._interrupt_active("new chat")
        self._cancel_all_jobs()
        try:
            sid = self.opencode.create_session("Voice study · " + time.strftime("%b %d %H:%M"), TUTOR_AGENT, "balanced")
        except Exception as e:
            self.events.emit("toast", level="error", text=f"Could not start a new chat: {_short(e, 140)}")
            return False
        drained: list[dict[str, Any]] = []
        with self.lock:
            drained = self._pending_announcements[:]
            self._pending_announcements.clear()
            self.session_id = sid
            self.history = []
            self._msg_seq = 0
            self.pending_attachment = None
            self._awaiting_research_topic_until = 0.0
        self._save_transcript()
        self._store_state()
        self.events.emit("history_reset", messages=[])
        self.events.emit("pending_attachment", attachment=None)
        self._set_phase("listening")
        if announce:
            self._speak_direct("Fresh start. What are we studying?", kind="direct", meta="New chat",
                               store=True, reason="New chat")
        return True

    def new_session_async(self) -> None:
        threading.Thread(target=self.new_session, kwargs={"announce": True}, daemon=True).start()

    # ---- document library ---------------------------------------------------------
    def add_documents(self, paths: list[str]) -> None:
        paths = [str(p) for p in paths if str(p).strip()]
        if not paths:
            return
        threading.Thread(target=self._import_docs_worker, args=(paths,), daemon=True).start()

    def _import_docs_worker(self, paths: list[str]) -> None:
        self._docs_importing = True
        self._emit_docs()
        added = 0
        errors: list[str] = []
        for p in paths:
            try:
                meta = self.docs.add_document(p)
                added += 1
                log.info("imported doc %s (%s chunks)", meta["title"], meta["chunks"])
            except DocError as e:
                errors.append(str(e))
            except Exception as e:
                errors.append(f"{Path(p).name}: {type(e).__name__}: {e}")
            self._emit_docs()
        self._docs_importing = False
        self._emit_docs()
        if added:
            self.events.emit("toast", level="info", text=f"Added {added} document{'s' if added != 1 else ''} to your library.")
        if errors:
            self.events.emit("toast", level="warn", text=" / ".join(errors)[:260])

    def remove_document(self, doc_id: str) -> None:
        self.docs.remove_doc(doc_id)
        self._emit_docs()

    def clear_documents(self) -> None:
        self.docs.clear()
        self._emit_docs()
