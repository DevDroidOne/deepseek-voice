import time

from app.actions import ActionMarkerFilter, strip_action_markers
from app.assistant import Assistant, Turn, _startup_message
from app.config import Settings
from app.docs import DocStore
from app.events import EventBus
from app.memory import StudyMemory
from app.opencode import OpenCodeError, StreamEvent
from app.router import RouteDecision, is_status_query
from app.text import DRAWING_PENDING_LINE, DrawingClaimGuard
from app.visual import BoardStore


class FakeClient:
    def __init__(self, events=None):
        self.events = list(events or [])
        self.prompts = []

    def switch_model(self, sid, tier, *, variant=None):
        pass

    def prompt_stream(self, sid, text, *, files=None, idle_timeout=150):
        self.prompts.append((sid, text))
        yield from self.events

    def cancel(self, sid):
        pass

    def interrupt(self, sid):
        return True


class FakeTTS:
    def __init__(self):
        self.fed = []
        self.on_done = None

    def begin(self, **kw):
        self.fed = []
        self.on_done = kw.get("on_done")

    def feed(self, text):
        self.fed.append(text)

    def end(self):
        cb = self.on_done
        self.on_done = None
        if cb:
            cb(1)

    def stop(self):
        self.on_done = None


def _assistant(tmp_path, client=None):
    bus = EventBus()
    bus.keep_log = True
    a = Assistant(bus, Settings())
    a.board = BoardStore(path=tmp_path / "board.json")
    a.docs = DocStore(library_path=tmp_path / "library.json", files_dir=tmp_path / "files")
    a.memory = StudyMemory(path=tmp_path / "memory.json")
    a.opencode = client or FakeClient()
    a.session_id = "ses_main"
    a.tts_player = FakeTTS()
    a.ready = True
    a.phase = "listening"
    a._store_state = lambda: None
    a._save_transcript = lambda: None
    return a, bus


def _working_visual(a, jid=1, query="two plates on a balance"):
    job = {
        "id": jid, "kind": "visual", "query": query, "status": "working",
        "activity": "Composing the board page", "error": "", "created": time.time(),
        "announced": False, "cancelled": False, "session_id": None, "attachment": None,
        "effort": "low", "tier": "balanced", "model_label": "Flash", "drawing_reason": "",
        "drawing_best": False, "edit": False, "edit_page_id": None, "edit_page": None,
        "layout_warning": False, "context": "",
    }
    a.visual_jobs[jid] = job
    return job


# ------------------------------------------------------------------ blank lines around markers
def test_stripped_markers_leave_no_blank_lines():
    assert strip_action_markers('Hello.\n[[action:{"do":"board_open"}]]\nBye.') == "Hello.\nBye."
    assert strip_action_markers('Hello.\n\n[[action:{"do":"board_open"}]]\n\nBye.') == "Hello.\n\nBye."
    assert strip_action_markers('Hello. [[action:{"do":"board_open"}]] Bye.') == "Hello. Bye."
    assert strip_action_markers(
        'Hello.\n[[action:{"do":"board_open"}]]\n[[action:{"do":"memory_clear"}]]\nBye.'
    ) == "Hello.\nBye."
    assert strip_action_markers('[[action:{"do":"board_open"}]]\nDone.') == "Done."
    # marker split across deltas while streaming
    f = ActionMarkerFilter()
    out = f.feed("Hello.\n\n[[action:") + f.feed('{"do":"board_open"}]]\n\nBye.') + f.flush()
    assert out == "Hello.\n\nBye."
    assert f.found == [{"do": "board_open"}]


# ------------------------------------------------------------------ drawing claim guard
def test_drawing_claim_guard_rewrites_claims_but_not_explanations():
    g = DrawingClaimGuard()
    out = g.feed("You should see two plates on a balance. ") + g.flush()
    assert out.strip() == DRAWING_PENDING_LINE
    g2 = DrawingClaimGuard()
    text = "You can see from the equation that torque is force times distance."
    assert g2.feed(text) + g2.flush() == text
    g3 = DrawingClaimGuard()
    out3 = g3.feed("I've drawn the circuit for you.") + g3.flush()
    assert "drawn" not in out3
    assert DRAWING_PENDING_LINE in out3
    g4 = DrawingClaimGuard()
    out4 = g4.feed("Look at the board now. ") + g4.flush()
    assert "look at the board" not in out4.lower()
    assert DRAWING_PENDING_LINE in out4


def test_working_drawing_reply_never_claims_it_is_visible(tmp_path):
    client = FakeClient([
        StreamEvent("delta", text="You should see two plates balanced on a pivot. The left one is heavier."),
        StreamEvent("done"),
    ])
    a, bus = _assistant(tmp_path, client)
    _working_visual(a)
    decision = RouteDecision(tier="balanced", reason="test", text="draw two plates", original="draw two plates",
                             visual=True)
    turn = Turn(id=1, kind="main", tier="balanced", reason="test", meta="test", decision=decision,
                session_id="ses_main")
    a.current_turn = turn
    a._run_main_turn(turn)
    assert "should see" not in turn.text.lower()
    assert DRAWING_PENDING_LINE in turn.text
    assert any(DRAWING_PENDING_LINE in x for x in a.tts_player.fed)
    prompt = client.prompts[0][1]
    assert "NOT ready yet" in prompt and "never say 'you should see'" in prompt.lower()


# ------------------------------------------------------------------ status while drawing
def test_status_question_while_drawing_is_answered_locally(tmp_path):
    assert is_status_query("What's taking so long?")
    assert is_status_query("Is it done yet?")
    assert is_status_query("How's the drawing going?")
    a, bus = _assistant(tmp_path)
    _working_visual(a)
    assert a._has_jobs_for_status() is True
    a._handle_user_utterance("Are you done yet?", source="typed")
    assert a.opencode.prompts == []
    assert "Still drawing it" in a.history[-1]["text"]


# ------------------------------------------------------------------ spoken, friendly failures
def test_failed_turn_is_spoken_and_hides_technical_detail(tmp_path):
    a, bus = _assistant(tmp_path)
    turn = Turn(id=5, kind="main", tier="balanced", reason="test", meta="test", decision=None)
    a.current_turn = turn
    a._fail_turn(turn, "Switching to Flash (high effort) failed (HTTP 400): model not available")
    spoken = " ".join(a.tts_player.fed)
    assert "model" in spoken.lower() and "try again" in spoken.lower()
    assert "HTTP" not in spoken and "deepseek" not in spoken.lower()
    assert any(e == "assistant_error" for _, e, _ in bus.log)

    a2, _ = _assistant(tmp_path / "b")
    turn2 = Turn(id=6, kind="main", tier="balanced", reason="test", meta="test", decision=None)
    a2.current_turn = turn2
    a2._fail_turn(turn2, "Could not reach OpenCode: ConnectionError: refused")
    assert "OpenCode" in " ".join(a2.tts_player.fed) and "make sure it's running" in " ".join(a2.tts_player.fed).lower()


def test_startup_messages_are_actionable():
    msg = _startup_message(OpenCodeError(
        "Could not reach OpenCode: ConnectionError: HTTPConnectionPool refused"))
    assert msg == "OpenCode isn't running or isn't reachable. Start OpenCode, then press Retry."


def test_startup_rejects_missing_flash_model(tmp_path, monkeypatch):
    class NoFlashClient:
        def __init__(self, workspace=None):
            pass

        def info(self):
            return {}

        def ensure_agents(self, required):
            return list(required)

        def model_available(self, provider_id, model_id=None):
            return provider_id != "opencode-go"

        def start(self):
            raise AssertionError("startup should fail before starting the stream")

        def close(self):
            pass

    class UnreachableClient(NoFlashClient):
        def info(self):
            raise OpenCodeError("Could not reach OpenCode: ConnectionError: refused")

    monkeypatch.setattr("app.assistant.OpenCodeClient", NoFlashClient)
    a, bus = _assistant(tmp_path)
    a.ready = False
    a._initialize()
    fatal = [p.get("message", "") for _, e, p in bus.log if e == "fatal"]
    assert any("DeepSeek V4.1 Flash" in m and "Retry" in m for m in fatal)
    assert not a.ready

    monkeypatch.setattr("app.assistant.OpenCodeClient", UnreachableClient)
    a2, bus2 = _assistant(tmp_path / "b")
    a2.ready = False
    a2._initialize()
    fatal2 = [p.get("message", "") for _, e, p in bus2.log if e == "fatal"]
    assert any("OpenCode isn't running" in m for m in fatal2)
