from app.router import is_research_request, research_topic_missing, route


def test_research_phrasings_recognized():
    for q in [
        "Search the web for the boiling point of ethanol.",
        "Do some research on the life cycle of a star.",
        "Can you research the history of the zipper for me?",
        "I need some background on plate tectonics.",
        "Please find information about photosynthesis online.",
        "Find it on the web.",
        "Can you check online for the train timetable?",
        "Look up the melting point of iron.",
        "Look into this topic for me.",
        "Give me some background on the printing press.",
        "I need more context about the industrial revolution.",
        "Search for a textbook on astronomy online.",
        "Check this fact on the web.",
        "Look it up.",
    ]:
        assert is_research_request(q), q


def test_non_research_requests_dont_false_trigger():
    for q in [
        "What is the capital of France?",
        "Explain entropy like I'm five.",
        "I read the book yesterday.",
        "I found it online yesterday.",   # statement, not a request verb we match
        "Let's solve this quadratic equation.",
        "Draw a free-body diagram of a block on an incline.",
        "Help me practice Spanish for five minutes.",
    ]:
        assert not is_research_request(q), q


def test_truncated_research_request_detection():
    assert research_topic_missing("Can you do some research about...")
    assert research_topic_missing("Can you look up information about")
    assert research_topic_missing("I want to find information about the")
    assert research_topic_missing("Search the web for")
    assert not research_topic_missing("Go and do the research.")
    assert not research_topic_missing("Go and find it on the web.")
    assert not research_topic_missing("Look up the mass of the electron.")
    assert not research_topic_missing("Research the history of astronomy.")
    assert not research_topic_missing("Explain entropy.")


def test_route_sets_research_for_broad_phrasings():
    for q in ["Please do some research on this.", "Find it on the web.", "Gain context on the topic."]:
        d = route(q)
        assert d.research is True
        assert d.research_tier in ("fast", "balanced")
        assert d.tier == "balanced"
        assert "Flash" in d.reason
