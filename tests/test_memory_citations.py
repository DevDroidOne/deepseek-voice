import json
from pathlib import Path

import pymupdf
import pytest

from app.assistant import Assistant, Turn
from app.config import Settings
from app.docs import (
    DocStore, RetrievedChunk, chunk_pages, ensure_doc_citations, format_doc_context,
)
from app.events import EventBus
from app.memory import StudyMemory
from app.opencode import StreamEvent
from app.router import RouteDecision, parse_memory_command
from app.visual import BoardStore


class FakeClient:
    def __init__(self, stream_events=None):
        self.stream_events = list(stream_events or [])
        self.prompts = []
        self.created = []
        self._sid = 0

    def create_session(self, title, agent, tier, *, parent_id=None, variant=None):
        self._sid += 1
        sid = f"ses_{self._sid}"
        self.created.append(sid)
        return sid

    def delete_session(self, sid):
        pass

    def switch_model(self, sid, tier, *, variant=None):
        pass

    def prompt_stream(self, sid, text, *, files=None, idle_timeout=150):
        self.prompts.append((sid, text))
        yield from self.stream_events

    def prompt_text(self, sid, text, *, files=None, idle_timeout=150):
        return "", ""

    def cancel(self, sid):
        pass

    def interrupt(self, sid):
        return True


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


def _assistant(tmp_path, *, client=None, memory=None, docs=None):
    bus = EventBus()
    bus.keep_log = True
    a = Assistant(bus, Settings())
    a.board = BoardStore(path=tmp_path / "board.json")
    a.memory = memory or StudyMemory(path=tmp_path / "study_memory.json")
    if docs is not None:
        a.docs = docs
    a.opencode = client or FakeClient()
    a.ready = True
    a._save_transcript = lambda: None
    a._store_state = lambda: None
    return a


def _make_pdf(path: Path, *, title: str = "Mechanics Primer") -> Path:
    doc = pymupdf.open()
    p1 = doc.new_page()
    p1.insert_text((72, 72), "Newton's first law: an object in motion stays in motion unless acted on by a net force. Inertia is the tendency to resist changes in motion.")
    p2 = doc.new_page()
    p2.insert_text((72, 72), "Kinetic energy is one half of mass times velocity squared. Work done by a net force equals the change in kinetic energy.")
    doc.set_metadata({"title": title})
    doc.save(str(path))
    doc.close()
    return path


def test_pdf_import_keeps_page_metadata_and_citations(tmp_path: Path):
    pdf = _make_pdf(tmp_path / "mechanics.pdf")
    store = DocStore(library_path=tmp_path / "library.json", files_dir=tmp_path / "files")
    meta = store.add_document(pdf)
    assert meta["pages"] == 2
    hits = store.retrieve("kinetic energy mass velocity squared", top_k=2)
    assert hits and hits[0].page == 2
    ctx = format_doc_context(hits)
    assert "Mechanics Primer, p. 2" in ctx
    assert "never invent a page number" in ctx
    assert "printed page" in ctx

    text = "Kinetic energy is one half m v squared."
    cited = ensure_doc_citations(text, hits[:1])
    assert cited.endswith("Source: Mechanics Primer, page 2.")
    already = "According to Mechanics Primer, page 2, kinetic energy is one half m v squared."
    assert ensure_doc_citations(already, hits[:1]) == already


def test_chunking_does_not_merge_pages():
    chunks = chunk_pages([(1, "First page text about inertia and motion."),
                          (2, "Second page text about kinetic energy.")])
    assert [c["page"] for c in chunks] == [1, 2]


def test_old_import_without_page_metadata_cites_name_only(tmp_path: Path):
    notes = tmp_path / "waves.md"
    notes.write_text("Frequency times wavelength equals wave speed for a travelling wave.", encoding="utf-8")
    lib = tmp_path / "library.json"
    store = DocStore(library_path=lib, files_dir=tmp_path / "files")
    store.add_document(notes)
    raw = json.loads(lib.read_text(encoding="utf-8"))
    for doc in raw["docs"]:
        for chunk in doc["chunks"]:
            chunk.pop("page", None)
    lib.write_text(json.dumps(raw), encoding="utf-8")
    store2 = DocStore(library_path=lib, files_dir=tmp_path / "files")
    hits = store2.retrieve("frequency wavelength wave speed", top_k=1)
    assert hits and hits[0].page is None
    ctx = format_doc_context(hits)
    assert "waves" in ctx and "p. None" not in ctx
    cited = ensure_doc_citations("Frequency times wavelength is wave speed.", hits)
    assert cited.endswith("Source: waves.")
    assert "page" not in cited.split("Source:")[1]


def test_assistant_answer_gets_document_citation_in_chat_and_speech(tmp_path: Path):
    pdf = _make_pdf(tmp_path / "mechanics.pdf")
    store = DocStore(library_path=tmp_path / "library.json", files_dir=tmp_path / "files")
    store.add_document(pdf)
    client = FakeClient([StreamEvent("delta", text="Kinetic energy is one half m v squared."),
                         StreamEvent("done")])
    a = _assistant(tmp_path, client=client, docs=store)
    tts = FakeTTS()
    a.tts_player = tts
    a.session_id = "ses_main"
    decision = RouteDecision(tier="balanced", reason="test", text="What is kinetic energy?",
                             original="What is kinetic energy?")
    turn = Turn(id=5, kind="main", tier="balanced", reason="test", meta="test",
                decision=decision, session_id="ses_main")
    a.current_turn = turn
    a._run_main_turn(turn)
    assert "Mechanics Primer, p. 2" in client.prompts[0][1]
    assert "Source: Mechanics Primer, page 2." in turn.text
    assert any("page 2" in x for x in tts.fed)


def test_memory_records_explicit_followup_and_wrong_quiz_locally(tmp_path: Path):
    a = _assistant(tmp_path)
    a._note_study_memory("I don't get entropy")
    assert a.memory.topics() == ["entropy"]
    assert not a.opencode.prompts  # no model call

    a.history = [{"role": "user", "text": "What is the inclined plane?", "meta": "", "stopped": False}]
    a._note_study_memory("explain that again")
    assert "inclined plane" in [t.lower() for t in a.memory.topics()]

    a._note_study_memory("quiz me on thermodynamics")
    a._note_study_memory("I got it wrong")
    assert any("thermodynamics" in t.lower() for t in a.memory.topics())


def test_memory_repeated_topic_recorded(tmp_path: Path):
    a = _assistant(tmp_path)
    a._note_study_memory("What is photosynthesis?")
    a._note_study_memory("What is photosynthesis?")
    assert any("photosynthesis" in t.lower() for t in a.memory.topics())


def test_memory_used_in_later_session_and_listed_locally(tmp_path: Path):
    mem_path = tmp_path / "study_memory.json"
    m1 = StudyMemory(path=mem_path)
    m1.add("entropy", "confused")
    m1.add("inclined plane", "wrong answer")
    # New session/process loads the same file.
    m2 = StudyMemory(path=mem_path)
    a = _assistant(tmp_path, memory=m2)
    a._handle_user_utterance("what did I struggle with", source="typed")
    last = [x for x in a.history if x.get("role") == "assistant"][-1]["text"]
    assert "entropy" in last and "inclined plane" in last
    assert not a.opencode.prompts

    client = FakeClient([StreamEvent("delta", text="Question one."), StreamEvent("done")])
    a.opencode = client
    a.tts_player = FakeTTS()
    a.session_id = "ses_main"
    decision = RouteDecision(tier="balanced", reason="test", text="quiz me", original="quiz me")
    turn = Turn(id=9, kind="main", tier="balanced", reason="test", meta="test",
                decision=decision, session_id="ses_main")
    a.current_turn = turn
    a._run_main_turn(turn)
    assert "Study memory" in client.prompts[0][1]
    assert "entropy" in client.prompts[0][1]


def test_memory_forget_clear_and_settings_toggle(tmp_path: Path):
    memory = StudyMemory(path=tmp_path / "study_memory.json")
    memory.add("entropy", "confused")
    memory.add("forces", "wrong answer")
    a = _assistant(tmp_path, memory=memory)
    a._handle_user_utterance("forget that topic", source="typed")
    assert "forces" not in [t.lower() for t in memory.topics()]
    a._handle_user_utterance("remove entropy from my study memory", source="typed")
    assert memory.topics() == []
    memory.add("entropy", "confused")
    a._handle_user_utterance("forget entropy from memory", source="typed")
    assert memory.topics() == []
    memory.add("entropy", "confused")
    a._handle_user_utterance("clear my study memory", source="typed")
    assert memory.topics() == []

    a.settings.study_memory = False
    a._note_study_memory("I don't get momentum")
    assert memory.topics() == []
    a._handle_user_utterance("what did I struggle with", source="typed")
    last = [x for x in a.history if x.get("role") == "assistant"][-1]["text"]
    assert "turned off" in last.lower()


def test_clear_chat_does_not_erase_study_memory(tmp_path: Path):
    memory = StudyMemory(path=tmp_path / "study_memory.json")
    memory.add("entropy", "confused")
    a = _assistant(tmp_path, memory=memory)
    a.session_id = "ses_old"
    a.history = [{"role": "user", "text": "Hi", "meta": "", "stopped": False}]
    a._handle_user_utterance("clear the chat", source="typed")
    assert "entropy" in [t.lower() for t in memory.topics()]
    assert a.session_id != "ses_old"


def test_set_study_memory_toggle(monkeypatch, tmp_path: Path):
    a = _assistant(tmp_path)
    calls = []
    monkeypatch.setattr("app.assistant.save_settings", lambda settings: calls.append(settings.study_memory))
    a.set_study_memory(False)
    assert a.settings.study_memory is False and calls == [False]


def test_memory_command_parsing():
    assert parse_memory_command("forget that topic").action == "forget_last"
    assert parse_memory_command("forget this topic").action == "forget_last"
    assert parse_memory_command("clear my study memory").action == "clear"
    assert parse_memory_command("what did I struggle with").action == "list"
    assert parse_memory_command("can you clear my study memory").action == "clear"
    assert parse_memory_command("remove friction from my study memory").action == "forget_topic"
    assert parse_memory_command("forget friction from memory").action == "forget_topic"
    assert parse_memory_command("clear the chat") is None
    # Bare "forget that" only right after memory context; never "forget it".
    assert parse_memory_command("forget that") is None
    assert parse_memory_command("forget that", allow_bare=True).action == "forget_last"
    assert parse_memory_command("forget it") is None
    assert parse_memory_command("forget it", allow_bare=True) is None
    # Ordinary speech must reach the tutor.
    for q in ["forget that, explain torque instead", "forget about friction for now",
              "forget friction", "forget it"]:
        assert parse_memory_command(q) is None, q
        assert parse_memory_command(q, allow_bare=True) is None, q


def test_bare_forget_only_right_after_memory_context(tmp_path: Path):
    memory = StudyMemory(path=tmp_path / "study_memory.json")
    memory.add("entropy", "confused")
    memory.add("forces", "wrong answer")
    a = _assistant(tmp_path, memory=memory)
    routed = []
    a._prepare_and_start_turn = lambda text, **kw: routed.append(text)
    # Without a just-listed/recorded memory, bare "forget that" goes to the tutor.
    a._handle_user_utterance("forget that", source="typed")
    assert routed == ["forget that"]
    assert "forces" in [t.lower() for t in memory.topics()]
    # Right after listing memory, it deletes the newest item.
    a._handle_user_utterance("what did I struggle with", source="typed")
    routed.clear()
    a._handle_user_utterance("forget that", source="typed")
    assert routed == []
    assert "forces" not in [t.lower() for t in memory.topics()]
    # A following request never becomes a memory command.
    a._note_study_memory("I don't get torque")
    routed.clear()
    a._handle_user_utterance("forget that, explain torque instead", source="typed")
    assert routed == ["forget that, explain torque instead"]
    assert any("torque" in t.lower() for t in memory.topics())
    # "forget it" (never mind) never deletes memory.
    routed.clear()
    a._handle_user_utterance("forget it", source="typed")
    assert routed == ["forget it"]
    assert any("torque" in t.lower() for t in memory.topics())
