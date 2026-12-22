from app.router import (
    choose_chat_effort, looks_factual_question, route,
)


def test_default_high_mode_uses_high_for_all_flash_chat():
    c = choose_chat_effort("balanced", mode="high")
    assert c.variant == "high" and c.label == "high"
    c = choose_chat_effort("balanced", mode="high", factual=True, grounded=True)
    assert c.variant == "high"


def test_fast_tier_stays_fast():
    c = choose_chat_effort("fast", mode="high", hard=True, factual=True)
    assert c.variant is None and c.label == "default"


def test_auto_mode_only_escalates_hard_factual_or_grounded():
    plain = choose_chat_effort("balanced", mode="auto")
    assert plain.variant is None
    assert choose_chat_effort("balanced", mode="auto", hard=True).variant == "high"
    assert choose_chat_effort("balanced", mode="auto", factual=True).variant == "high"
    assert choose_chat_effort("balanced", mode="auto", grounded=True).variant == "high"


def test_max_mode_uses_max_effort():
    c = choose_chat_effort("balanced", mode="max", hard=True)
    assert c.variant == "max" and c.label == "max"


def test_standard_mode_uses_default_except_one_off_hard():
    assert choose_chat_effort("balanced", mode="standard").variant is None
    assert choose_chat_effort("balanced", mode="standard", factual=True).variant is None
    c = choose_chat_effort("balanced", mode="standard", hard=True)
    assert c.variant == "high" and "one-off" in c.reason


def test_choice_is_on_route_decision():
    d = route("Who wrote Hamlet?")
    assert d.factual is True
    assert d.tier == "balanced"
    d2 = route("What is the capital of France?")
    assert d2.factual is True
    d3 = route("Quick answer: Who wrote Hamlet?")
    assert d3.tier == "fast" and d3.factual is False
    d4 = route("Draw a free-body diagram of a block on an incline.")
    assert d4.factual is False


def test_looks_factual_question_patterns():
    for q in ["Who invented the transistor?", "When did World War II end?", "What year did the Berlin Wall fall?",
              "What is the capital of France?", "How many planets are in the solar system?",
              "What does NASA stand for?", "What is the exact mass of the electron?"]:
        assert looks_factual_question(q), q
    for q in ["Explain entropy.", "Why does the sky look blue?", "Derive the Euler-Lagrange equation.",
              "Help me practice Spanish.", "Let's work through this step by step."]:
        assert not looks_factual_question(q), q
