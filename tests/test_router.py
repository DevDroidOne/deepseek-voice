from app.config import TIER_IDS, TIER_MODELS
from app.router import (
    detect_capture_command, is_deep_question, is_drawing_edit_request, is_research_request,
    is_stop_phrase, is_visual_request, parse_mode_command, parse_tier_override, route,
)


def test_models_are_flash_and_opt_in_sonnet():
    assert set(TIER_IDS) == set(TIER_MODELS) == {"fast", "balanced", "sonnet"}
    assert {m["id"] for m in TIER_MODELS.values()} == {"deepseek-v4.1-flash-fast", "deepseek-v4.1-flash", "sonnet"}
    assert TIER_MODELS["sonnet"]["providerID"] == "claude-agent"
    assert not any("pro" in m["id"].lower() for m in TIER_MODELS.values())


def test_auto_never_picks_sonnet():
    for q in ["Hi!", "Derive the Lorentz transformation step by step.", "Go and do the research.",
              "What is Sonnet 18 about?"]:
        d = route(q)
        assert d.tier != "sonnet" and d.research_tier != "sonnet" and d.sub_tier != "sonnet", q


def test_sonnet_selection():
    for q in ["switch to Sonnet", "use Claude Sonnet", "Sonnet mode"]:
        assert parse_mode_command(q) == "sonnet", q
    d = route("think hard, derive the wave equation", ui_override="sonnet")
    assert d.tier == d.sub_tier == "sonnet" and d.hard
    d = route("Ask Sonnet to research black holes")
    assert d.research and d.tier == d.research_tier == "sonnet"
    assert route("explain entropy with sonnet").tier == "sonnet"
    d = route("Look up the mass of the electron", ui_override="sonnet", agent_model="flash")
    assert d.tier == "sonnet" and d.research_tier == d.sub_tier == "balanced"
    d = route("Draw a free-body diagram of a block", agent_model="sonnet")
    assert d.tier == "balanced" and d.sub_tier == "sonnet"


def test_budget_saver_keeps_flash_fast_for_chit_chat_only():
    assert route("Hello there!").tier == "fast"
    assert route("Thanks!").tier == "fast"
    assert route("What is the capital of France?").tier == "balanced"
    assert route("How do you say good morning in Spanish?").tier == "balanced"
    assert route("What is the derivative of x squared?").tier == "balanced"


def test_without_budget_saver_short_questions_may_use_fast():
    d = route("What is the capital of France?", budget_saver=False)
    assert d.tier == "fast"


def test_explicit_quick_answer_uses_fast_and_strips_prefix():
    d = route("Quick answer: what is the derivative of x squared?")
    assert d.tier == "fast"
    assert d.override == "fast"
    assert d.text.lower().startswith("what is the derivative")


def test_quick_suffix_override():
    d = route("What is 12 times 4, keep it quick.")
    assert d.tier == "fast"
    assert "keep it quick" not in d.text.lower()


def test_think_hard_stays_on_flash_with_reasoning_flag():
    d = route("Think hard, derive the Euler-Lagrange equation for a simple pendulum.")
    assert d.tier == "balanced"
    assert d.hard is True
    assert d.override == "deep"
    assert "derive" in d.text.lower()


def test_deep_questions_never_route_to_pro():
    for q in [
        "Prove that the square root of two is irrational step by step.",
        "Solve the coupled differential equations for a coupled pendulum.",
        "Explain quantum entanglement from first principles.",
        "Compare and contrast Newtonian gravity and orbital mechanics in depth.",
    ]:
        d = route(q)
        assert d.tier in ("fast", "balanced")
        assert d.tier == "balanced"
        assert d.hard is True
        assert "Pro" not in d.reason


def test_manual_ui_override_beats_auto():
    assert route("Hello!", ui_override="balanced").tier == "balanced"
    assert route("What is entropy?", ui_override="fast").tier == "fast"
    # a one-off voice override still beats the sticky UI choice
    d = route("Quick answer: what is entropy?", ui_override="balanced")
    assert d.tier == "fast"


def test_research_requests_are_background_and_flash():
    d = route("Look up the mass of the electron.")
    assert d.research is True
    assert d.research_tier == "balanced"
    assert d.tier == "balanced"
    d2 = route("Search the web for the latest research on superconductors and explain why it matters.")
    assert d2.research is True
    assert d2.tier == "balanced"
    assert d2.hard is True
    assert "Flash" in d2.reason
    d3 = route("Quick answer: look up the mass of the electron.")
    assert d3.research is True and d3.tier == "fast" and d3.research_tier == "fast"


def test_research_model_setting_is_not_overridden_by_default_drawing_sonnet():
    # Regression: Settings.drawing_agent defaults to "sonnet" for drawings, but
    # background research must still follow the Research setting (default follow
    # -> the chat model, Flash in Auto), not silently use Sonnet.
    d = route("Look up the mass of the electron.", drawing_agent="sonnet", agent_model="follow")
    assert d.research and d.research_tier == "balanced" and d.sub_tier == "sonnet"
    assert "Sonnet" not in d.reason
    d2 = route("Look up the mass of the electron.", drawing_agent="sonnet", agent_model="flash")
    assert d2.research_tier == "balanced" and d2.sub_tier == "sonnet"
    d3 = route("Look up the mass of the electron.", drawing_agent="flash", agent_model="sonnet")
    assert d3.research_tier == "sonnet" and d3.sub_tier == "balanced"
    d4 = route("Draw a free-body diagram of a block.", drawing_agent="follow", agent_model="flash")
    assert d4.sub_tier == "balanced"
    d5 = route("Draw a free-body diagram of a block.", drawing_agent="follow", agent_model="sonnet")
    assert d5.sub_tier == "sonnet"
    # Quick lookups keep the fast chat tier when research follows the chat model.
    d6 = route("Quick answer: look up the mass of the electron.", drawing_agent="sonnet")
    assert d6.tier == d6.research_tier == "fast" and d6.sub_tier == "sonnet"


def test_research_detection():
    assert is_research_request("Search the web for the latest Mars rover news.")
    assert is_research_request("What's the latest on the Mars rover?")
    assert is_research_request("Can you find a source on photosynthesis for me?")
    assert not is_research_request("What is the capital of France?")
    assert not is_research_request("Explain the physics of a current carrying wire.")  # 'current' alone isn't research


def test_visual_requests():
    assert is_visual_request("Draw a free body diagram of a block on an incline.")
    assert is_visual_request("Show me the formula for kinetic energy.")
    assert is_visual_request("Show me a picture of Newton's cradle.")
    assert not is_visual_request("Explain why the sky is blue.")


def test_capture_commands():
    assert detect_capture_command("Look at my screen and explain this equation.") == "screen"
    assert detect_capture_command("What's on my screen?") == "screen"
    assert detect_capture_command("Look at the book page and read it to me.") == "book"
    assert detect_capture_command("Read this page.") == "book"
    assert detect_capture_command("I read the book yesterday.") is None
    assert detect_capture_command("Show me a picture of a book.") is None  # visual, not webcam


def test_visual_and_research_can_both_fire():
    d = route("Find a picture of the James Webb telescope and look up what it found.")
    assert d.research is True
    assert d.visual is True


def test_stop_phrases():
    for t in ["Stop.", "stop talking", "Be quiet", "wait a second", "never mind", "hold on"]:
        assert is_stop_phrase(t)
    assert not is_stop_phrase("stop the car")
    assert not is_stop_phrase("What is Newton's first law?")


def test_mode_commands():
    assert parse_mode_command("switch to auto mode") == "auto"
    assert parse_mode_command("use fast mode") == "fast"
    assert parse_mode_command("switch to flash fast mode") == "fast"
    assert parse_mode_command("use flash mode") == "balanced"
    assert parse_mode_command("deep mode") == "balanced"   # friendly alias; no Pro model
    assert parse_mode_command("switch to balanced mode") == "balanced"
    assert parse_mode_command("let's do some chemistry") is None


def test_tier_override_parser():
    ov, cleaned = parse_tier_override("Quick answer: what is 2 plus 2?")
    assert ov == "fast" and cleaned == "what is 2 plus 2?"
    ov, cleaned = parse_tier_override("What is the area, keep it brief")
    assert ov == "fast" and "brief" not in cleaned.lower()
    ov, cleaned = parse_tier_override("Think carefully, why is the sky blue?")
    assert ov == "deep" and cleaned.lower().startswith("why is the sky blue")
    ov, cleaned = parse_tier_override("Think hard, why is the sky blue?")
    assert ov == "deep" and "think hard" not in cleaned.lower()
    ov, cleaned = parse_tier_override("Why is the sky blue, think hard")
    assert ov == "deep"
    ov, cleaned = parse_tier_override("Hello there")
    assert ov is None and cleaned == "Hello there"


def test_explicit_sonnet_wins_over_drawing_agent_setting():
    d = route("Ask Sonnet to draw a free-body diagram of a block", drawing_agent="flash")
    assert d.visual and d.override == "sonnet" and d.sub_tier == "sonnet"
    d2 = route("Draw a free-body diagram of a block with Sonnet", drawing_agent="flash")
    assert d2.visual and d2.override == "sonnet" and d2.sub_tier == "sonnet"
    assert route("Draw a free-body diagram of a block", drawing_agent="sonnet").sub_tier == "sonnet"
    assert route("Draw a free-body diagram of a block", drawing_agent="flash").sub_tier == "balanced"


def test_drawing_edit_detection_only_with_a_diagram():
    for q in [
        "move that arrow", "add friction", "make it bigger", "remove the label",
        "rotate the block", "can you add the normal force", "remove the blue label",
        "make the block smaller",
    ]:
        assert is_drawing_edit_request(q), q
    for q in [
        "draw a new triangle", "draw friction", "explain friction",
        "what is the formula for kinetic energy?",
        "how do I move on to chapter two", "what happens if we add friction?",
        "can you move on", "let us shift to thermodynamics", "add milk to what shopping list",
        "correct me if I'm wrong", "add that to my notes",
    ]:
        assert not is_drawing_edit_request(q), q
        d = route(q, has_diagram=True)
        assert not d.visual_edit, q
    d = route("move that arrow", has_diagram=True)
    assert d.visual and d.visual_edit
    d2 = route("move that arrow", has_diagram=False)
    assert not d2.visual and not d2.visual_edit
