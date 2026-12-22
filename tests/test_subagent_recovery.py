import json
import threading
import time

from app.assistant import Assistant, _tool_result_text
from app.config import Settings
from app.events import EventBus
from app.opencode import StreamEvent


class FakeClient:
    """Tiny stand-in for OpenCodeClient covering the research/visual worker calls."""

    def __init__(self, stream_events, *, followup=("", ""), reporter=("", "")):
        self.stream_events = list(stream_events)
        self.followup = followup
        self.reporter = reporter
        self.created = []
        self.prompts = []
        self.followup_calls = []
        self.interrupted = []
        self.deleted = []
        self._sid = 0

    def create_session(self, title, agent, tier, *, parent_id=None, variant=None):
        self._sid += 1
        sid = f"ses_{self._sid}"
        self.created.append({"sid": sid, "title": title, "agent": agent, "tier": tier, "variant": variant})
        return sid

    def prompt_stream(self, sid, text, *, files=None, idle_timeout=150):
        self.prompts.append((sid, text))
        yield from self.stream_events

    def prompt_text(self, sid, text, *, files=None, idle_timeout=150):
        self.followup_calls.append((sid, text))
        if sid == "ses_1":
            return self.followup
        return self.reporter

    def interrupt(self, sid):
        self.interrupted.append(sid)
        return True

    def delete_session(self, sid):
        self.deleted.append(sid)


class FakeBoard:
    def __init__(self):
        self.pages = []

    def add_page(self, page):
        self.pages.append(page)
        return page

    def replace_page(self, page_id, page):
        for i, old in enumerate(self.pages):
            if old.get("id") == page_id:
                new = dict(page)
                new["id"] = page_id
                new["version"] = int(old.get("version", 1)) + 1
                self.pages[i] = new
                return new
        self.pages.insert(0, page)
        return page

    def payload(self, active_id=None):
        return {"pages": self.pages, "activeId": active_id}


def _assistant(client):
    a = Assistant(EventBus(), Settings())
    a.opencode = client
    a.board = FakeBoard()
    a.ready = False
    return a


def _research_job(query="What is the mass of an electron?", tier="balanced"):
    return {
        "id": 1, "kind": "research", "query": query, "tier": tier, "status": "working",
        "activity": "", "report": "", "error": "", "created": time.time(), "delivered": False,
        "cancelled": False, "hard": False, "session_id": None, "util_session_id": None,
        "attachment": None, "context": "",
    }


def _tool_done(text):
    return StreamEvent("tool_done", data={"content": [{"type": "text", "text": text}]})


def test_tool_result_text_extracts_websearch_content():
    data = {"content": [{"type": "text", "text": "CODATA electron mass: 9.109e-31 kg"}]}
    assert "9.109e-31" in _tool_result_text(data)
    assert _tool_result_text({"content": "plain"}) == "plain"
    assert _tool_result_text({}) == ""


def test_research_empty_final_asks_same_session_for_report():
    events = [
        StreamEvent("tool", data={"input": {"query": "electron mass"}}),
        _tool_done("NIST CODATA: electron mass 9.1093837e-31 kg"),
        StreamEvent("done"),
    ]
    fake = FakeClient(events, followup=("About 9.109e-31 kg, per NIST CODATA.", ""))
    a = _assistant(fake)
    a.research_jobs[1] = _research_job()
    a._research_worker(1)
    job = a.research_jobs[1]
    assert job["status"] == "done"
    assert job["error"] == ""
    assert "9.109e-31" in job["report"]
    # Follow-up went to the research session, not a fresh reporter session.
    assert len(fake.created) == 1 and fake.created[0]["agent"] == "voice-research"
    assert fake.followup_calls and fake.followup_calls[0][0] == "ses_1"
    assert "Stop using tools" in fake.followup_calls[0][1]
    assert any(x.get("kind") == "research" for x in a._pending_announcements)


def test_research_tool_budget_interrupts_and_reporter_saves_report():
    events = []
    for i in range(8):
        events.append(StreamEvent("tool", data={"input": {"query": f"query {i}"}}))
        events.append(_tool_done(f"result {i}: NIST reference data about electron mass"))
    fake = FakeClient(events, followup=("", "interrupted"), reporter=("Recovered report from NIST data.", ""))
    a = _assistant(fake)
    a.research_jobs[1] = _research_job()
    a._research_worker(1)
    job = a.research_jobs[1]
    assert fake.interrupted == ["ses_1"]  # stopped the search streak at the budget
    t = job.get("interim_thread")
    if t is not None:
        t.join(timeout=2)
    agents = [c["agent"] for c in fake.created]
    assert agents[0] == "voice-research" and agents[-1] == "voice-reporter"
    assert any(sid == "ses_1" for sid, _ in fake.followup_calls)  # same-session "write it now" first
    assert "Recovered report" in job["report"]
    assert job["status"] == "done" and job["error"] == ""


def test_research_error_after_tools_still_recovers_from_notes():
    events = [
        StreamEvent("tool", data={"input": {"query": "electron mass"}}),
        _tool_done("NIST CODATA value: 9.1093837e-31 kg"),
        StreamEvent("error", error="The agent ran out of steps."),
    ]
    fake = FakeClient(events, reporter=("The electron mass is 9.1093837e-31 kg, according to NIST CODATA.", ""))
    a = _assistant(fake)
    a.research_jobs[1] = _research_job()
    a._research_worker(1)
    job = a.research_jobs[1]
    assert job["status"] == "done"
    assert "9.1093837e-31" in job["report"]
    assert fake.created[-1]["agent"] == "voice-reporter"
    # With an explicit error the worker goes straight to the reporter fallback.
    assert [sid for sid, _ in fake.followup_calls] == ["ses_2"]


def test_research_reports_clear_error_when_nothing_recoverable():
    fake = FakeClient([StreamEvent("done")], followup=("", "interrupted"), reporter=("", ""))
    a = _assistant(fake)
    a.research_jobs[1] = _research_job()
    a._research_worker(1)
    job = a.research_jobs[1]
    assert job["status"] == "error"
    assert job["report"] == ""
    assert job["error"]
    assert any(x.get("kind") == "research_error" for x in a._pending_announcements)


def test_visual_empty_reply_follows_up_without_tools():
    page_json = json.dumps({
        "title": "Newton's second law",
        "cards": [{"type": "formula", "title": "Force", "latex": ["F = m a"], "caption": "Net force equals mass times acceleration."}],
    })
    fake = FakeClient([StreamEvent("done")], followup=(page_json, ""))
    a = _assistant(fake)
    a.visual_jobs[1] = {
        "id": 1, "kind": "visual", "query": "Show me Newton's second law", "status": "working",
        "activity": "", "error": "", "created": time.time(), "announced": False,
        "cancelled": False, "session_id": None, "attachment": None, "effort": "max",
        "model_label": "Flash max effort", "drawing_reason": "test", "drawing_best": True,
    }
    a._visual_worker(1)
    job = a.visual_jobs[1]
    assert job["status"] == "done" and job["error"] == ""
    assert fake.created[0]["variant"] == "max"
    assert len(a.board.pages) == 1
    assert "Do not call any tools" in fake.followup_calls[0][1]
    assert any(x.get("kind") == "visual" for x in a._pending_announcements)


def test_visual_tool_budget_interrupts_and_asks_for_json():
    events = [StreamEvent("tool", data={"input": {"query": f"q{i}"}}) for i in range(3)]
    page_json = json.dumps({
        "title": "Kinetic energy",
        "cards": [{"type": "formula", "title": "Energy", "latex": ["K = \\frac{1}{2} m v^2"], "caption": "Kinetic energy."}],
    })
    fake = FakeClient(events, followup=(page_json, ""))
    a = _assistant(fake)
    a.visual_jobs[1] = {
        "id": 1, "kind": "visual", "query": "Show the kinetic energy formula", "status": "working",
        "activity": "", "error": "", "created": time.time(), "announced": False,
        "cancelled": False, "session_id": None, "attachment": None, "effort": "max",
        "model_label": "Flash max effort", "drawing_reason": "test", "drawing_best": True,
    }
    a._visual_worker(1)
    job = a.visual_jobs[1]
    assert fake.interrupted == ["ses_1"]
    assert job["status"] == "done" and len(a.board.pages) == 1


def test_board_drawings_default_to_sonnet(monkeypatch):
    monkeypatch.setattr("threading.Thread.start", lambda self: None)
    a = _assistant(FakeClient([]))
    jid = a._create_visual_job("Draw a triangle", None, "balanced")
    assert a.visual_jobs[jid]["tier"] == "sonnet"
    assert a.visual_jobs[jid]["model_label"] == "Sonnet low effort"
    a.settings.drawing_agent = "flash"
    jid = a._create_visual_job("Draw a triangle", None, "sonnet")
    assert a.visual_jobs[jid]["tier"] == "balanced"


def _clean_diagram_page(arrow_from=(100, 100), label="N"):
    return json.dumps({
        "title": "Forces",
        "cards": [{
            "type": "diagram", "title": "Block", "caption": "Forces.",
            "elements": [
                {"kind": "box", "x": 300, "y": 190, "w": 150, "h": 80, "text": "m", "color": "blue"},
                {"kind": "arrow", "from": list(arrow_from), "to": [300, 220], "label": label, "color": "red"},
                {"kind": "text", "x": 80, "y": 60, "text": "Weight", "size": "m", "color": "red"},
            ],
        }],
    })


class GatedFakeClient(FakeClient):
    """Holds the research stream open until the early-finding thread has finished."""

    def __init__(self, reporter, *, report="Final report: CODATA 2022 confirms 9.1093837e-31 kg."):
        super().__init__([], reporter=reporter)
        self.report = report
        self.release = threading.Event()

    def prompt_stream(self, sid, text, *, files=None, idle_timeout=150):
        self.prompts.append((sid, text))
        yield StreamEvent("tool", data={"input": {"query": "electron mass"}})
        yield _tool_done("NIST CODATA: the electron mass is 9.1093837e-31 kg, measured precisely.")
        self.release.wait(5)
        yield StreamEvent("delta", text=self.report)
        yield StreamEvent("done")


class BlockingReporterClient(FakeClient):
    """Blocks the early-finding reporter until released."""

    def __init__(self, stream_events, *, followup=("", ""), reporter=("Early finding.", "")):
        super().__init__(stream_events, followup=followup, reporter=reporter)
        self.reporter_started = threading.Event()
        self.release_reporter = threading.Event()

    def prompt_text(self, sid, text, *, files=None, idle_timeout=150):
        if "early finding" in text.lower():
            self.reporter_started.set()
            self.release_reporter.wait(5)
            return self.reporter
        return super().prompt_text(sid, text, files=files, idle_timeout=idle_timeout)


def test_research_speaks_first_finding_then_only_new_or_corrected():
    interim = "The electron mass is about 9.109e-31 kg, according to NIST CODATA."
    fake = GatedFakeClient(reporter=(interim, ""))
    a = _assistant(fake)
    a.research_jobs[1] = _research_job()
    worker = threading.Thread(target=a._research_worker, args=(1,))
    worker.start()
    deadline = time.monotonic() + 3
    t = None
    while time.monotonic() < deadline:
        t = a.research_jobs[1].get("interim_thread")
        if t is not None:
            break
        time.sleep(0.01)
    assert t is not None
    t.join(timeout=3)
    fake.release.set()
    worker.join(timeout=3)
    job = a.research_jobs[1]
    assert job["interim"] == interim
    assert job.get("interim_delivered") is not True
    assert any(x.get("kind") == "research_finding" for x in a._pending_announcements)

    captured = {}
    a._start_main_turn = lambda decision, **kw: captured.update(kw) or True
    # Not spoken yet: the final answer must include the full finding, not a delta.
    a._start_research_summary_turn(job)
    prompt = captured["internal_prompt"]
    assert "ONLY what is new or corrected" not in prompt
    assert "Final report" in prompt

    # After the early finding was actually spoken, use the delta prompt.
    job["interim_delivered"] = True
    captured.clear()
    a._start_research_summary_turn(job)
    prompt = captured["internal_prompt"]
    assert interim in prompt and "ONLY what is new or corrected" in prompt


def test_research_summary_uses_full_prompt_when_interim_was_dropped_or_stopped():
    a = _assistant(FakeClient([]))
    job = _research_job()
    job.update({"status": "done", "report": "Full final report.", "interim": "Unspoken early finding."})
    captured = {}
    a._start_main_turn = lambda decision, **kw: captured.update(kw) or True
    a._start_research_summary_turn(job)
    prompt = captured["internal_prompt"]
    assert "Full final report." in prompt
    assert "ONLY what is new or corrected" not in prompt

    # "stop" clears pending announcements but must not make the summary delta-only.
    job["interim_delivered"] = False
    captured.clear()
    a._start_research_summary_turn(job)
    assert "ONLY what is new or corrected" not in captured["internal_prompt"]


def test_research_never_announces_unsupported_or_empty_finding():
    events = [
        StreamEvent("tool", data={"input": {"query": "electron mass"}}),
        _tool_done("NIST CODATA: the electron mass is 9.1093837e-31 kg, measured precisely."),
        StreamEvent("delta", text="Final report."),
        StreamEvent("done"),
    ]
    fake = FakeClient(events, reporter=("No clear finding in these notes.", ""))
    a = _assistant(fake)
    a.research_jobs[1] = _research_job()
    a._research_worker(1)
    t = a.research_jobs[1].get("interim_thread")
    if t is not None:
        t.join(timeout=2)
    assert not a.research_jobs[1].get("interim")
    assert not any(x.get("kind") == "research_finding" for x in a._pending_announcements)


def test_interim_reporter_runs_off_event_loop_and_budget_still_interrupts():
    events = [
        StreamEvent("tool", data={"input": {"query": "electron mass"}}),
        _tool_done("NIST CODATA: the electron mass is 9.1093837e-31 kg, measured precisely."),
    ]
    events += [StreamEvent("tool", data={"input": {"query": f"q{i}"}}) for i in range(8)]
    fake = BlockingReporterClient(events, followup=("Recovered final report.", ""))
    a = _assistant(fake)
    a.research_jobs[1] = _research_job()
    started = time.monotonic()
    a._research_worker(1)
    elapsed = time.monotonic() - started
    job = a.research_jobs[1]
    assert elapsed < 2.0  # did not wait for the blocked reporter
    assert fake.reporter_started.wait(2)
    assert "ses_1" in fake.interrupted  # tool budget still cut the research agent in
    assert job["status"] == "done"
    # Release the reporter after completion: its finding must not be announced.
    fake.release_reporter.set()
    t = job.get("interim_thread")
    assert t is not None
    t.join(timeout=3)
    assert not job.get("interim")
    assert not any(x.get("kind") == "research_finding" for x in a._pending_announcements)


def test_interim_finding_never_announced_after_cancel_or_done():
    fake = BlockingReporterClient([StreamEvent("done")])
    a = _assistant(fake)
    job = _research_job()
    job["cancelled"] = True
    a.research_jobs[1] = job
    a._interim_worker(1, "electron mass", "NIST CODATA 2022: the electron mass is 9.1093837e-31 kg, measured with high precision.")
    assert not fake.reporter_started.is_set()

    fake2 = BlockingReporterClient([StreamEvent("done")])
    a2 = _assistant(fake2)
    job2 = _research_job()
    a2.research_jobs[1] = job2
    t = threading.Thread(target=a2._interim_worker,
                         args=(1, "electron mass", "NIST CODATA 2022: the electron mass is 9.1093837e-31 kg, measured with high precision."))
    t.start()
    assert fake2.reporter_started.wait(2)
    job2["cancelled"] = True
    fake2.release_reporter.set()
    t.join(timeout=3)
    assert not any(x.get("kind") == "research_finding" for x in a2._pending_announcements)

    fake3 = BlockingReporterClient([StreamEvent("done")])
    a3 = _assistant(fake3)
    job3 = _research_job()
    job3["status"] = "done"
    a3.research_jobs[1] = job3
    a3._interim_worker(1, "electron mass", "NIST CODATA 2022: the electron mass is 9.1093837e-31 kg, measured with high precision.")
    assert not fake3.reporter_started.is_set()
    assert not any(x.get("kind") == "research_finding" for x in a3._pending_announcements)


def test_stop_and_new_chat_drop_early_finding():
    a = _assistant(FakeClient([]))
    a.ready = True
    a.research_jobs[1] = _research_job()
    a.research_jobs[1]["interim"] = "Early finding."
    a._pending_announcements.append({"kind": "research_finding", "job_id": 1, "text": "Early finding."})
    a._handle_user_utterance("stop", source="text")
    assert not any(x.get("kind") == "research_finding" for x in a._pending_announcements)
    a._pending_announcements.append({"kind": "research_finding", "job_id": 1, "text": "Early finding."})
    a.opencode = FakeClient([])
    a._save_transcript = lambda: None
    a._store_state = lambda: None
    a.new_session(announce=False)
    assert not any(x.get("kind") == "research_finding" for x in a._pending_announcements)
    assert a.research_jobs[1]["cancelled"]


def test_edit_followup_replaces_existing_diagram_page():
    old_page = {
        "id": "vis_old", "title": "Forces", "query": "draw forces", "created": 1.0,
        "version": 1,
        "cards": [{
            "type": "diagram", "title": "Block", "caption": "Forces.",
            "width": 800, "height": 500,
            "elements": [
                {"kind": "box", "shape": "rectangle", "x": 300, "y": 190, "w": 150, "h": 80,
                 "text": "m", "color": "blue"},
                {"kind": "arrow", "from": [100, 100], "to": [300, 220], "label": "N", "color": "red"},
                {"kind": "text", "x": 80, "y": 60, "text": "Weight", "size": "m", "color": "red"},
            ],
        }],
    }
    updated = _clean_diagram_page(arrow_from=(180, 60))
    fake = FakeClient([StreamEvent("delta", text=updated), StreamEvent("done")])
    a = _assistant(fake)
    a.board.pages = [old_page]
    a.visual_jobs[1] = {
        "id": 1, "kind": "visual", "query": "move that arrow", "status": "working",
        "activity": "", "error": "", "created": time.time(), "announced": False,
        "cancelled": False, "session_id": None, "attachment": None, "effort": "low",
        "tier": "sonnet", "model_label": "Sonnet low effort", "drawing_reason": "test",
        "drawing_best": False, "edit": True, "edit_page_id": "vis_old",
        "edit_page": old_page, "layout_warning": False,
    }
    a._visual_worker(1)
    job = a.visual_jobs[1]
    assert job["status"] == "done"
    prompt = fake.prompts[0][1]
    assert "[Existing page JSON]" in prompt and "vis_old" in prompt and "move that arrow" in prompt
    assert len(a.board.pages) == 1
    page = a.board.pages[0]
    assert page["id"] == "vis_old" and page["version"] == 2
    arrow = [e for e in page["cards"][0]["elements"] if e["kind"] == "arrow"][0]
    assert arrow["from"] == [180.0, 60.0]


def test_failed_edit_leaves_old_page_intact():
    old_page = {
        "id": "vis_old", "title": "Forces", "query": "draw forces", "created": 1.0,
        "cards": [{"type": "diagram", "title": "Block", "width": 800, "height": 500,
                   "elements": [{"kind": "text", "x": 80, "y": 60, "text": "Weight",
                                 "size": "m", "color": "black"}]}],
    }
    fake = FakeClient([StreamEvent("error", error="boom")])
    a = _assistant(fake)
    a.board.pages = [old_page]
    a.visual_jobs[1] = {
        "id": 1, "kind": "visual", "query": "move that arrow", "status": "working",
        "activity": "", "error": "", "created": time.time(), "announced": False,
        "cancelled": False, "session_id": None, "attachment": None, "effort": "low",
        "tier": "sonnet", "model_label": "Sonnet low effort", "drawing_reason": "test",
        "drawing_best": False, "edit": True, "edit_page_id": "vis_old",
        "edit_page": old_page, "layout_warning": False,
    }
    a._visual_worker(1)
    assert a.visual_jobs[1]["status"] == "error"
    assert a.board.pages == [old_page]
    assert any(x.get("kind") == "visual_error" for x in a._pending_announcements)


def test_layout_check_detects_overlap_and_offcanvas_and_nudges():
    from app.visual import diagram_issues, nudge_diagram
    card = {
        "type": "diagram", "width": 800, "height": 500,
        "elements": [
            {"kind": "text", "x": 100, "y": 100, "text": "Normal force", "size": "m", "color": "black"},
            {"kind": "text", "x": 104, "y": 103, "text": "Friction", "size": "m", "color": "red"},
            {"kind": "text", "x": 790, "y": 490, "text": "A very long label off canvas", "size": "l", "color": "blue"},
        ],
    }
    issues = diagram_issues(card)
    assert any("overlap" in i for i in issues)
    assert any("off the canvas" in i for i in issues)
    assert nudge_diagram(card) is True
    assert diagram_issues(card) == []


def test_visual_layout_warning_after_failed_repair():
    bad = json.dumps({
        "title": "Overlap",
        "cards": [{
            "type": "diagram", "title": "Bad", "width": 800, "height": 500,
            "elements": [
                {"kind": "box", "x": 100, "y": 100, "w": 150, "h": 60, "text": "Long box label A", "color": "blue"},
                {"kind": "box", "x": 120, "y": 110, "w": 150, "h": 60, "text": "Long box label B", "color": "red"},
            ],
        }],
    })
    fake = FakeClient([StreamEvent("delta", text=bad), StreamEvent("done")], followup=(bad, ""))
    a = _assistant(fake)
    a.visual_jobs[1] = {
        "id": 1, "kind": "visual", "query": "Draw two overlapping boxes", "status": "working",
        "activity": "", "error": "", "created": time.time(), "announced": False,
        "cancelled": False, "session_id": None, "attachment": None, "effort": "low",
        "tier": "sonnet", "model_label": "Sonnet low effort", "drawing_reason": "test",
        "drawing_best": False,
    }
    a._visual_worker(1)
    job = a.visual_jobs[1]
    assert job["status"] == "done"
    assert fake.followup_calls and "layout problems" in fake.followup_calls[0][1]
    ann = [x for x in a._pending_announcements if x.get("kind") == "visual"][0]
    assert "draw it carefully" in ann["text"]


def test_visual_layout_nudge_avoids_repair():
    fixable = json.dumps({
        "title": "Fixable",
        "cards": [{
            "type": "diagram", "title": "Fixable", "width": 800, "height": 500,
            "elements": [
                {"kind": "text", "x": 100, "y": 100, "text": "Normal force", "size": "m", "color": "black"},
                {"kind": "text", "x": 104, "y": 103, "text": "Friction", "size": "m", "color": "red"},
            ],
        }],
    })
    fake = FakeClient([StreamEvent("delta", text=fixable), StreamEvent("done")])
    a = _assistant(fake)
    a.visual_jobs[1] = {
        "id": 1, "kind": "visual", "query": "Draw forces", "status": "working",
        "activity": "", "error": "", "created": time.time(), "announced": False,
        "cancelled": False, "session_id": None, "attachment": None, "effort": "low",
        "tier": "sonnet", "model_label": "Sonnet low effort", "drawing_reason": "test",
        "drawing_best": False,
    }
    a._visual_worker(1)
    assert not fake.followup_calls
    ann = [x for x in a._pending_announcements if x.get("kind") == "visual"][0]
    assert "draw it carefully" not in ann["text"]


def test_explicit_sonnet_wins_over_drawing_agent_setting_in_job(monkeypatch):
    monkeypatch.setattr("threading.Thread.start", lambda self: None)
    a = _assistant(FakeClient([]))
    a.settings.drawing_agent = "flash"
    jid = a._create_visual_job("Draw a triangle", None, "sonnet", explicit_sonnet=True)
    assert a.visual_jobs[jid]["tier"] == "sonnet"
    assert a.visual_jobs[jid]["model_label"] == "Sonnet low effort"
