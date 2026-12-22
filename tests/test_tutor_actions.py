import json
import time

import pytest

from app.actions import ActionMarkerFilter, parse_marker_token, strip_action_markers
from app.assistant import Assistant, Turn
from app.config import Settings
from app.events import EventBus
from app.opencode import StreamEvent
from app.router import (
    RouteDecision, parse_board_command, parse_chat_command, parse_memory_command,
)
from app.visual import BoardStore


class FakeClient:
    def __init__(self, stream_events=None):
        self.stream_events = list(stream_events or [])
        self.prompts = []
        self.created = []
        self.deleted = []
        self.prompt_texts = []
        self._sid = 0

    def create_session(self, title, agent, tier, *, parent_id=None, variant=None):
        self._sid += 1
        sid = f"ses_{self._sid}"
        self.created.append(sid)
        return sid

    def delete_session(self, sid):
        self.deleted.append(sid)

    def switch_model(self, sid, tier, *, variant=None):
        pass

    def prompt_stream(self, sid, text, *, files=None, idle_timeout=150):
        self.prompts.append((sid, text))
        yield from self.stream_events

    def prompt_text(self, sid, text, *, files=None, idle_timeout=150):
        self.prompt_texts.append((sid, text))
        return "", ""

    def cancel(self, sid):
        pass

    def interrupt(self, sid):
        return True


class FakeTTS:
    def __init__(self):
        self.fed = []

    def begin(self, **kw):
        self.on_done = kw.get("on_done")
        self.fed = []

    def feed(self, text):
        self.fed.append(text)

    def end(self):
        cb = getattr(self, "on_done", None)
        self.on_done = None
        if cb:
            cb(1)

    def stop(self):
        self.on_done = None


def _page(pid, title, cards=None):
    return {"id": pid, "title": title, "query": title, "created": 1.0, "version": 1,
            "cards": cards or [{"type": "diagram", "title": title, "width": 800, "height": 500,
                                "elements": [{"kind": "box", "shape": "rectangle", "x": 10, "y": 10,
                                              "w": 20, "h": 20, "text": "m"}]}]}


def _assistant(tmp_path, text="", pages=None, *, kind="main", internal_prompt=None, visual=False):
    bus = EventBus()
    bus.keep_log = True
    a = Assistant(bus, Settings())
    a.board = BoardStore(path=tmp_path / "board.json")
    if pages:
        a.board.restore(pages)
    client = FakeClient([StreamEvent("delta", text=text), StreamEvent("done")])
    a.opencode = client
    a.session_id = "ses_main"
    a.tts_player = FakeTTS()
    a._valid_board_active()
    a._store_state = lambda: None
    a._save_transcript = lambda: None
    a.ready = True
    decision = RouteDecision(tier="balanced", reason="test", text="user asked",
                             original="user asked", visual=visual)
    turn = Turn(id=7, kind=kind, tier="balanced", reason="test", meta="test", decision=decision,
                session_id="ses_main", internal_prompt=internal_prompt)
    a.current_turn = turn
    a._run_main_turn(turn)
    return a, bus, turn, client


def _last_assistant(a):
    for m in reversed(a.history):
        if m.get("role") == "assistant":
            return m["text"]
    return ""


# ------------------------------------------------------------------ filter/parser
def test_filter_strips_marker_split_across_deltas():
    f = ActionMarkerFilter()
    out = f.feed("Opening the board. [[act")
    out += f.feed('ion:{"do":"board_open"}]]')
    out += f.flush()
    assert out.strip() == "Opening the board."
    assert f.found == [{"do": "board_open"}]


def test_filter_keeps_ordinary_brackets_and_unknown_actions():
    f = ActionMarkerFilter()
    out = f.feed("Matrix [[1, 2], [3, 4]] and [[action:{\"do\":\"rm_rf\"}]] done")
    out += f.flush()
    assert "[[1, 2], [3, 4]]" in out
    assert f.found == []
    assert "rm_rf" in out  # unknown action is not swallowed as a valid action


def test_parse_marker_validates_and_clips():
    assert parse_marker_token('[[action:{"do":"board_goto","topic":"Momentum"}]]') == {
        "do": "board_goto", "topic": "Momentum"}
    assert parse_marker_token('[[action:{"do":"nope"}]]') is None
    assert parse_marker_token('[[action:{bad json}]]') is None
    assert strip_action_markers('Hi [[action:{"do":"board_close"}]]') == "Hi "


# ------------------------------------------------------------------ tutor actions
def test_marker_opens_board_hidden_from_speech_and_history(tmp_path):
    a, bus, turn, _ = _assistant(
        tmp_path, 'Opening it for you.\n[[action:{"do":"board_open"}]]')
    assert any(e[1] == "board_show" for e in bus.log)
    text = _last_assistant(a)
    assert text == "Opening it for you."
    assert "action" not in text
    deltas = "".join(e[2].get("delta", "") for e in bus.log if e[1] == "assistant_delta")
    assert "[[action" not in deltas
    assert any("Opening it for you." in c for c in a.tts_player.fed)


def test_marker_goto_and_truthful_correction(tmp_path):
    pages = [_page("p1", "Forces"), _page("p2", "Momentum and collisions")]
    a, bus, turn, _ = _assistant(
        tmp_path,
        'Showing the Momentum page.\n[[action:{"do":"board_goto","topic":"Momentum"}]]',
        pages=pages)
    assert a.board_active_id == "p2"
    assert "action" not in _last_assistant(a)
    # Unknown topic -> correction appended, page unchanged
    a2, bus2, _, _ = _assistant(
        tmp_path / "b",
        'Showing the quantum page.\n[[action:{"do":"board_goto","topic":"quantum"}]]',
        pages=pages)
    assert a2.board_active_id in (None, "p1", "p2")
    assert "couldn't find a page" in _last_assistant(a2).lower()


def test_marker_clear_board_and_undo_still_work(tmp_path):
    pages = [_page("p1", "Forces"), _page("p2", "Momentum")]
    a, bus, _, _ = _assistant(
        tmp_path, 'Clearing it.\n[[action:{"do":"board_clear"}]]', pages=pages)
    assert a.board.pages == []
    a._handle_user_utterance("undo", source="typed")
    assert [p["id"] for p in a.board.pages] == ["p1", "p2"]


def test_marker_chat_clear_runs_after_speech_and_restores(tmp_path):
    a, bus, _, client = _assistant(tmp_path, 'Clearing the chat.\n[[action:{"do":"chat_clear"}]]')
    assert len(client.created) == 1
    assert a.history == []
    assert a.session_id == "ses_1"
    # undo brings the chat back
    a._handle_user_utterance("bring the chat back", source="typed")
    assert any(m.get("text") == "Clearing the chat." for m in a.history)


def test_marker_edit_without_target_reports_truthfully(tmp_path):
    a, bus, _, _ = _assistant(
        tmp_path, 'Editing it.\n[[action:{"do":"board_edit","instruction":"move the arrow"}]]')
    text = _last_assistant(a)
    assert "Editing it." in text
    assert "no diagram or formula" in text.lower()


def test_marker_set_mode_and_memory_and_draw_and_research(tmp_path):
    a, bus, _, _ = _assistant(
        tmp_path,
        'Okay.\n[[action:{"do":"set_mode","mode":"sonnet"}]]'
        '\n[[action:{"do":"memory_clear"}]]')
    assert a.mode_override == "sonnet"
    assert a.memory.items == []

    a2, bus2, _, _ = _assistant(
        tmp_path / "d",
        'Drawing it.\n[[action:{"do":"board_draw","prompt":"simple circuit"}]]')
    assert len(a2.visual_jobs) == 1
    job = next(iter(a2.visual_jobs.values()))
    assert job["query"] == "simple circuit"
    a2._cancel_all_jobs(silent=True)

    a3, bus3, _, _ = _assistant(
        tmp_path / "r",
        "Looking that up.\n[[action:{\"do\":\"research\",\"topic\":\"Kepler's laws\"}]]")
    assert len(a3.research_jobs) == 1
    rjob = next(iter(a3.research_jobs.values()))
    assert rjob["query"] == "Kepler's laws"
    a3._cancel_all_jobs(silent=True)


def test_markers_ignored_for_internal_or_non_main_turns(tmp_path):
    a, bus, _, _ = _assistant(
        tmp_path, 'Done.\n[[action:{"do":"board_open"}]]', kind="research_summary")
    assert not any(e[1] == "board_show" for e in bus.log)
    a2, bus2, _, _ = _assistant(
        tmp_path / "b", 'Done.\n[[action:{"do":"board_open"}]]',
        kind="main", internal_prompt="internal")
    assert not any(e[1] == "board_show" for e in bus2.log)


def _working_job(a, jid=1, query="capacitor sketch"):
    job = {
        "id": jid, "kind": "visual", "query": query, "status": "working",
        "activity": "Composing the board page", "error": "", "created": time.time(),
        "announced": False, "cancelled": False, "session_id": None, "attachment": None,
        "effort": "low", "tier": "balanced", "model_label": "Flash",
        "drawing_reason": "", "drawing_best": False, "edit": False,
        "edit_page_id": None, "edit_page": None, "layout_warning": False, "context": "",
    }
    a.visual_jobs[jid] = job
    return job


def test_cancel_in_progress_sketch_and_undo_restarts_once(tmp_path):
    a, bus, _, _ = _assistant(tmp_path, "ok")
    job = _working_job(a)
    created = []
    a._create_visual_job = lambda query, att, tier="balanced", **kw: created.append(
        (query, att, tier, kw)) or 99
    a._handle_user_utterance("get rid of it", source="typed")
    assert job["cancelled"] is True
    assert a.board.pages == []
    assert "Stopped the sketch" in _last_assistant(a)
    # bring it back restarts exactly that one sketch
    a._handle_user_utterance("bring that back", source="typed")
    assert len(created) == 1
    assert created[0][0] == "capacitor sketch"
    # a second undo does not duplicate it
    a._handle_user_utterance("bring that back", source="typed")
    assert len(created) == 1


def test_clear_when_nothing_does_not_claim_cleared(tmp_path):
    a, bus, _, _ = _assistant(tmp_path, "ok")
    a._handle_user_utterance("clear the board", source="typed")
    assert "already empty" in _last_assistant(a).lower()
    assert "cleared" not in _last_assistant(a).lower()
    assert a._undo_stack == []


def test_marker_clear_empty_is_corrected_and_marker_cancels_sketch(tmp_path):
    a, bus, _, _ = _assistant(
        tmp_path, 'Cleared it.\n[[action:{"do":"board_clear"}]]')
    assert "already empty" in _last_assistant(a).lower()
    a2, _, turn2, _ = _assistant(tmp_path / "b", "ok")
    job = _working_job(a2)

    def fake_create(query, att, tier="balanced", **kw):
        _working_job(a2, jid=99, query=query)
        return 99
    a2._create_visual_job = fake_create
    corr = a2._execute_tutor_actions([{"do": "board_clear"}], turn2)
    assert job["cancelled"] is True
    assert corr == []
    a2._handle_user_utterance("undo", source="typed")
    live = [j for j in a2.visual_jobs.values() if not j.get("cancelled")]
    assert len(live) == 1 and live[0]["query"] == "capacitor sketch"


def test_stop_drawing_local_command(tmp_path):
    a, bus, _, _ = _assistant(tmp_path, "ok")
    job = _working_job(a)
    a._handle_user_utterance("stop drawing", source="typed")
    assert job["cancelled"] is True
    assert "Stopped the sketch" in _last_assistant(a)


def test_cancelled_worker_never_adds_page(tmp_path, monkeypatch):
    a, bus, _, client = _assistant(tmp_path, "ok")
    client.stream_events = [
        StreamEvent("delta", text=(
            '{"title":"Capacitor","cards":[{"type":"formula","title":"C",'
            '"latex":["C = Q/V"],"caption":"cap"}]}')),
        StreamEvent("done"),
    ]
    job = _working_job(a, jid=5, query="capacitor")

    def fake_check(j, page, sid, c):
        a._cancel_visual_jobs()
        return False
    monkeypatch.setattr(a, "_check_and_repair_diagram", fake_check)
    a._visual_worker(5)
    assert job["cancelled"] is True
    assert a.board.pages == []
    assert a._pending_announcements == []


def test_new_local_command_phrasings():
    for q in [
        "could you clear the board now?",
        "Wait, could you clear the board first?",
        "please wipe the board of everything",
        "erase everything off the board",
        "Now show the board",
        "Just show the study board and say nothing.",
    ]:
        assert parse_board_command(q) is not None, q
    for q in [
        "Please clear the chat.",
        "Actually, clear our conversation and start over.",
        "wipe the chat too",
    ]:
        assert parse_chat_command(q) == "clear", q
    assert parse_board_command("Can I see that Momentum formula page?") is not None
    assert parse_board_command("Can you show me the Momentum formula page instead?") is not None
    from app.router import detect_capture_command
    assert detect_capture_command("Can you show me the Momentum formula page instead?") is None
    assert detect_capture_command("Read page 42.") == "book"
    assert parse_memory_command("what did I struggle with so far?").action == "list"


def test_visual_request_does_not_draw_twice(tmp_path):
    text = 'Drawing it now.\n[[action:{"do":"board_draw","prompt":"circuit"}]]'
    a, bus, _, _ = _assistant(tmp_path / "r", text, visual=True)
    assert a.visual_jobs == {}
    assert _last_assistant(a) == "Drawing it now."
    a2, bus2, _, _ = _assistant(tmp_path / "n", text, visual=False)
    assert len(a2.visual_jobs) == 1
    a2._cancel_all_jobs(silent=True)
