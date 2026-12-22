import json

from app.assistant import Assistant, Turn
from app.config import Settings
from app.events import EventBus
from app.opencode import StreamEvent
from app.router import RouteDecision, is_drawing_edit_request, parse_board_command, parse_chat_command, route
from app.visual import BoardStore


class FakeClient:
    def __init__(self, stream_events=None):
        self.stream_events = list(stream_events or [])
        self.created = []
        self.prompts = []
        self.prompt_texts = []
        self.deleted = []
        self.cancelled = []
        self._sid = 0

    def create_session(self, title, agent, tier, *, parent_id=None, variant=None):
        self._sid += 1
        sid = f"ses_{self._sid}"
        self.created.append({"sid": sid, "title": title, "agent": agent, "tier": tier})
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
        self.cancelled.append(sid)

    def interrupt(self, sid):
        return True


class FakeTTS:
    def begin(self, **kw):
        pass

    def feed(self, text):
        pass

    def end(self):
        pass

    def stop(self):
        pass


class FakeTTS:
    def __init__(self):
        self.fed = []

    def begin(self, **kw):
        pass

    def feed(self, text):
        self.fed.append(text)

    def end(self):
        pass

    def stop(self):
        pass


def _page(pid, title, query, cards):
    return {"id": pid, "title": title, "query": query, "created": 1.0, "version": 1, "cards": cards}


def _diagram_page(pid="vis_d", title="Forces", query="draw forces"):
    return _page(pid, title, query, [{
        "type": "diagram", "title": "Block", "width": 800, "height": 500,
        "elements": [
            {"kind": "box", "shape": "rectangle", "x": 300, "y": 190, "w": 150, "h": 80,
             "text": "m", "color": "blue"},
            {"kind": "arrow", "from": [100, 100], "to": [300, 220], "label": "N", "color": "red"},
            {"kind": "text", "x": 80, "y": 60, "text": "Weight", "size": "m", "color": "black"},
        ],
    }])


def _formula_page(pid="vis_f", title="Kinetic energy", query="kinetic energy formula"):
    return _page(pid, title, query, [{
        "type": "formula", "title": "Kinetic energy",
        "latex": ["K = \\frac{1}{2} m v^2"], "caption": "Depends on speed squared.",
    }])


def _assistant(tmp_path, pages=None, client=None, *, real_transcript=False):
    bus = EventBus()
    bus.keep_log = True
    a = Assistant(bus, Settings())
    a.board = BoardStore(path=tmp_path / "board.json")
    if pages:
        a.board.restore(pages)
    a.opencode = client or FakeClient()
    a._valid_board_active()
    a.ready = True
    a._store_state = lambda: None
    if real_transcript:
        a._transcript_path = lambda sid=None: tmp_path / "transcripts" / f"{sid or a.session_id or 'none'}.json"
    else:
        a._save_transcript = lambda: None
    return a, bus


def _kinds(bus):
    return [e[1] for e in bus.log]


def _last_assistant(a):
    for m in reversed(a.history):
        if m.get("role") == "assistant":
            return m.get("text", "")
    return ""


def test_open_close_board_local_commands(tmp_path):
    a, bus = _assistant(tmp_path)
    a._handle_user_utterance("can you open the board", source="typed")
    assert "board_show" in _kinds(bus)
    assert not a.opencode.prompts
    assert "Opening" in _last_assistant(a)
    a._handle_user_utterance("hide the board", source="typed")
    assert "board_hide" in _kinds(bus)
    assert not a.opencode.prompts
    assert "Closing" in _last_assistant(a)


def test_clear_board_local_and_undo_restores(tmp_path):
    pages = [_diagram_page("p3"), _formula_page("p2")]
    a, bus = _assistant(tmp_path, pages)
    a._handle_user_utterance("wipe it", source="typed")
    assert a.board.pages == []
    assert not a.opencode.prompts
    assert "Cleared the board" in _last_assistant(a)
    assert a.history[-1]["text"] == _last_assistant(a)
    a._handle_user_utterance("undo", source="typed")
    assert [p["id"] for p in a.board.pages] == ["p3", "p2"]
    assert "Restored the board" in _last_assistant(a)


def test_page_control_goto_delete_and_undo(tmp_path):
    pages = [_diagram_page("p3", "Forces", "draw forces"),
             _formula_page("p2", "Kinetic energy", "kinetic energy formula"),
             _diagram_page("p1", "Triangle", "draw a triangle")]
    a, bus = _assistant(tmp_path, pages)
    assert a.board_active_id == "p3"
    a._handle_user_utterance("next page", source="typed")
    assert a.board_active_id == "p1"
    a._handle_user_utterance("previous page", source="typed")
    assert a.board_active_id == "p3"
    a._handle_user_utterance("go back to the kinetic energy drawing", source="typed")
    assert a.board_active_id == "p2"
    assert "Kinetic energy" in _last_assistant(a)
    a._handle_user_utterance("delete this page", source="typed")
    assert [p["id"] for p in a.board.pages] == ["p3", "p1"]
    assert "Deleted that page" in _last_assistant(a)
    a._handle_user_utterance("undo", source="typed")
    assert [p["id"] for p in a.board.pages] == ["p3", "p2", "p1"]
    assert a.board_active_id == "p2"
    a._handle_user_utterance("delete this page", source="typed")
    a._handle_user_utterance("bring it back", source="typed")
    assert [p["id"] for p in a.board.pages] == ["p3", "p2", "p1"]


def test_edit_targets_active_page_and_undo_restores_previous_version(tmp_path):
    newest = _formula_page("p_new", "Newest", "newest")
    active = _diagram_page("p_old", "Forces", "draw forces")
    updated = json.dumps({
        "title": "Forces",
        "cards": [{
            "type": "diagram", "title": "Block", "width": 800, "height": 500,
            "elements": [
                {"kind": "box", "shape": "rectangle", "x": 300, "y": 190, "w": 150, "h": 80,
                 "text": "m", "color": "blue"},
                {"kind": "arrow", "from": [180, 60], "to": [300, 220], "label": "N", "color": "red"},
                {"kind": "text", "x": 80, "y": 60, "text": "Weight", "size": "m", "color": "black"},
            ],
        }],
    })
    client = FakeClient([StreamEvent("delta", text=updated), StreamEvent("done")])
    a, _ = _assistant(tmp_path, [newest, active], client)
    a.board_active_id = "p_old"
    target = a._current_editable_target()
    assert target is not None and target[0] == "p_old"
    a.visual_jobs[1] = {
        "id": 1, "kind": "visual", "query": "move that arrow on the board", "status": "working",
        "activity": "", "error": "", "created": 1.0, "announced": False, "cancelled": False,
        "session_id": None, "attachment": None, "effort": "low", "tier": "sonnet",
        "model_label": "Sonnet low effort", "drawing_reason": "test", "drawing_best": False,
        "edit": True, "edit_page_id": "p_old", "edit_page": active, "layout_warning": False,
    }
    a._visual_worker(1)
    assert a.visual_jobs[1]["status"] == "done"
    pages = {p["id"]: p for p in a.board.pages}
    assert pages["p_old"]["version"] == 2
    assert pages["p_new"]["version"] == 1
    assert a.board_active_id == "p_old"
    assert "[Existing page JSON]" in client.prompts[0][1]
    a._handle_user_utterance("undo", source="typed")
    pages = {p["id"]: p for p in a.board.pages}
    assert pages["p_old"]["version"] == 1
    arrow = [e for e in pages["p_old"]["cards"][0]["elements"] if e["kind"] == "arrow"][0]
    assert arrow["from"] == [100.0, 100.0]
    assert pages["p_new"]["version"] == 1


def test_edit_formula_card_and_rename_title(tmp_path):
    formula = _formula_page("p_f")
    updated = json.dumps({
        "title": "Energy renamed",
        "cards": [{
            "type": "formula", "title": "Kinetic energy",
            "latex": ["K = m c^2"], "caption": "Updated caption.",
        }],
    })
    client = FakeClient([StreamEvent("delta", text=updated), StreamEvent("done")])
    a, _ = _assistant(tmp_path, [formula], client)
    a.board_active_id = "p_f"
    target = a._current_editable_target()
    assert target is not None and target[0] == "p_f"
    a.visual_jobs[1] = {
        "id": 1, "kind": "visual", "query": "on the board change the formula to m c squared",
        "status": "working", "activity": "", "error": "", "created": 1.0, "announced": False,
        "cancelled": False, "session_id": None, "attachment": None, "effort": "low",
        "tier": "sonnet", "model_label": "Sonnet low effort", "drawing_reason": "test",
        "drawing_best": False, "edit": True, "edit_page_id": "p_f",
        "edit_page": formula, "layout_warning": False,
    }
    a._visual_worker(1)
    assert a.visual_jobs[1]["status"] == "done"
    page = a.board.pages[0]
    assert page["id"] == "p_f" and page["version"] == 2
    assert page["title"] == "Energy renamed"
    assert page["cards"][0]["latex"] == ["K = m c^2"]
    assert "formula cards" in client.prompts[0][1]


def test_clear_chat_local_keeps_board_and_restores(tmp_path):
    a, bus = _assistant(tmp_path, [_formula_page("p_f")], real_transcript=True)
    a.session_id = "ses_old"
    a.history = [
        {"role": "user", "text": "Hi", "meta": "", "stopped": False},
        {"role": "assistant", "text": "Hello", "meta": "", "stopped": False},
    ]
    old_file = tmp_path / "transcripts" / "ses_old.json"
    old_file.parent.mkdir(parents=True, exist_ok=True)
    old_file.write_text(json.dumps(a.history), encoding="utf-8")
    a.current_turn = Turn(id=1, kind="main", session_id="ses_old")
    a.phase = "speaking"
    a._handle_user_utterance("can you clear the chat", source="voice")
    assert a.current_turn is None
    assert a.session_id != "ses_old"
    assert not any(m.get("text") in ("Hi", "Hello") for m in a.history)
    assert old_file.exists()
    assert [p["id"] for p in a.board.pages] == ["p_f"]
    assert not a.opencode.prompts
    assert "Cleared the chat" in _last_assistant(a)
    assert "history_reset" in _kinds(bus)

    a._handle_user_utterance("undo", source="typed")
    assert a.session_id == "ses_old"
    assert any(m.get("text") == "Hi" for m in a.history)
    assert any(m.get("text") == "Hello" for m in a.history)

    a._handle_user_utterance("clear the conversation", source="typed")
    assert a.session_id != "ses_old"
    a._handle_user_utterance("bring the chat back", source="typed")
    assert a.session_id == "ses_old"
    assert any(m.get("text") == "Hi" for m in a.history)


def test_clear_board_does_not_clear_chat(tmp_path):
    a, bus = _assistant(tmp_path, [_formula_page("p_f")])
    a.session_id = "ses_old"
    a.history = [{"role": "user", "text": "Keep me", "meta": "", "stopped": False}]
    a._handle_user_utterance("clear the board", source="typed")
    assert a.board.pages == []
    assert a.session_id == "ses_old"
    assert any(m.get("text") == "Keep me" for m in a.history)
    assert "history_reset" not in _kinds(bus)


def test_tutor_prompt_knows_board_is_controllable(tmp_path):
    client = FakeClient([StreamEvent("delta", text="Yes, I can control the board."), StreamEvent("done")])
    a, _ = _assistant(tmp_path, client=client)
    a.session_id = "ses_main"
    a.tts_player = FakeTTS()
    decision = RouteDecision(tier="balanced", reason="test", text="can you control the board?",
                             original="can you control the board?")
    turn = Turn(id=7, kind="main", tier="balanced", reason="test", meta="test", decision=decision,
                session_id="ses_main")
    a.current_turn = turn
    a._run_main_turn(turn)
    prompt = client.prompts[0][1]
    assert "App control note" in prompt
    assert "hidden marker" in prompt
    assert "never tell the user to say" in prompt.lower()
    assert "Never say you cannot" not in prompt


def test_board_and_chat_command_lists():
    for q in ["open the board", "show the board", "can you show me the board",
              "close the board", "hide the board", "can you close the board",
              "clear the board", "wipe it", "clear the board please", "undo", "bring it back",
              "next page", "previous page", "go back to the forces drawing",
              "delete this page", "delete the current page"]:
        assert parse_board_command(q) is not None, q
    for q in ["what does a school board do", "clear this up for me",
              "how do I open a file", "delete means what in SQL"]:
        assert parse_board_command(q) is None, q
    for q in ["clear the chat", "clear the conversation", "clear the history",
              "wipe the chat", "can you clear the chat", "bring the chat back"]:
        assert parse_chat_command(q) is not None, q
    for q in ["clear up this chat about entropy", "clear this up for me",
              "clear the board", "what does a school board do"]:
        assert parse_chat_command(q) is None, q
    for q in ["on the board add friction", "move that arrow on the board",
              "rename the title on the board", "recolour the arrow red",
              "relabel the arrow as N", "change the formula to x squared"]:
        assert is_drawing_edit_request(q), q
        d = route(q, has_diagram=True)
        assert d.visual and d.visual_edit


def test_exact_open_board_sentence_with_leadin_is_silent(tmp_path):
    a, bus = _assistant(tmp_path)
    text = "Alright, just open the study board and say nothing."
    cmd = parse_board_command(text)
    assert cmd is not None and cmd.action == "open" and cmd.silent
    a._handle_user_utterance(text, source="typed")
    assert "board_show" in _kinds(bus)
    assert not any(k in _kinds(bus) for k in ("assistant_begin", "assistant_final"))
    assert not a.history or all(m.get("role") == "user" for m in a.history)
    assert not a.opencode.prompts


def test_board_commands_allow_leadins_and_trailing_phrases():
    cases = {
        "Okay so close the study board for me please": ("close", False),
        "I said next page": ("next", False),
        "well, clear the board and don't say anything": ("clear", True),
        "I said, show me the board": ("open", False),
        "okay so is the study board open?": ("status", False),
    }
    for q, (action, silent) in cases.items():
        cmd = parse_board_command(q)
        assert cmd is not None and cmd.action == action and cmd.silent is silent, (q, cmd)
    for q in ["hey what does a school board do", "okay so clear this up for me",
              "I said how do I open a file", "delete means what in SQL",
              "well, clear the board and explain entropy"]:
        assert parse_board_command(q) is None, q


def test_visual_board_request_uses_recent_context_and_starts_job(tmp_path, monkeypatch):
    a, bus = _assistant(tmp_path)
    a.history = [
        {"role": "user", "text": "List the main ideas in plate tectonics.", "meta": "", "stopped": False},
        {"role": "assistant", "text": "Earth's crust is divided into plates that move over the mantle.",
         "meta": "", "stopped": False},
    ]
    monkeypatch.setattr("threading.Thread.start", lambda self: None)
    text = "Okay, put all of those ideas on our study board with diagrams."
    assert route(text).visual is True
    a._prepare_and_start_turn(text, source="typed")
    jobs = list(a.visual_jobs.values())
    assert len(jobs) == 1
    assert jobs[0]["query"] == text
    assert "Earth's crust" in jobs[0]["context"]
    assert "diagrams" in jobs[0]["query"].lower()


def test_board_status_question_and_prompt_state(tmp_path):
    pages = [_formula_page("p1", "Entropy", "entropy"), _diagram_page("p2", "Forces", "forces")]
    a, bus = _assistant(tmp_path, pages)
    a.board_visible = False
    a._handle_user_utterance("Is the board open right now?", source="typed")
    assert "closed" in _last_assistant(a).lower()
    a.board_visible = True
    a._handle_user_utterance("Is the board open right now?", source="typed")
    last = _last_assistant(a).lower()
    assert "open" in last and "2 pages" in last

    client = FakeClient([StreamEvent("delta", text="Okay."), StreamEvent("done")])
    a.opencode = client
    a.tts_player = FakeTTS()
    a.session_id = "ses_main"
    a.visual_jobs[1] = {"id": 1, "kind": "visual", "query": "draw", "status": "working",
                        "cancelled": False, "created": 1.0}
    decision = RouteDecision(tier="balanced", reason="test", text="Can you draw something?",
                             original="Can you draw something?")
    turn = Turn(id=3, kind="main", tier="balanced", reason="test", meta="test",
                decision=decision, session_id="ses_main")
    a.current_turn = turn
    a._run_main_turn(turn)
    prompt = client.prompts[0][1]
    assert "Study Board state right now" in prompt
    assert "window open" in prompt
    assert "Entropy" in prompt and "Forces" in prompt
    assert "drawing in progress" in prompt
    assert "Never claim you opened" in prompt
