from app.config import Settings, load_settings, save_settings
from app.drawing import choose_drawing_model


def test_default_settings_use_low_drawing_effort():
    s = Settings()
    s.validate()
    assert s.drawing_model == "standard"
    assert s.drawing_best_variant == "max"
    assert s.chat_effort == "high"


def test_simple_formula_uses_low_effort_when_auto():
    c = choose_drawing_model("Show me the formula for kinetic energy.", mode="auto", best_variant="high")
    assert c.best is False and c.variant == "low"
    assert c.model_label == "low effort"


def test_complex_subjects_escalate_in_auto():
    for q in [
        "Draw a free-body diagram of a block on an inclined plane.",
        "Draw a ray diagram for a convex lens showing image formation.",
        "Sketch a circuit with a battery, resistor, capacitor and switch.",
        "Draw the electric field lines around two opposite charges.",
        "Show the molecular geometry of methane.",
    ]:
        c = choose_drawing_model(q, mode="auto", best_variant="max")
        assert c.best is True, (q, c)
        assert c.variant == "max"
        assert c.score >= 2


def test_detailed_plot_escalates():
    c = choose_drawing_model("Graph y = x^2 - 4x + 3, marking the vertex and intercepts.", mode="auto")
    assert c.best is True and c.variant == "max"


def test_multi_part_and_long_and_image_requests_escalate():
    c = choose_drawing_model("Draw two diagrams: one of a cell and one of a leaf.", mode="auto")
    assert c.best is True
    c = choose_drawing_model("Draw what you see on my screen and explain it.", mode="auto", has_image=True)
    assert c.best is True
    c = choose_drawing_model("Sketch a labelled diagram of the apparatus we used in the lab yesterday with all the parts shown clearly and neatly arranged.", mode="auto")
    assert c.best is True


def test_explicit_care_forces_best_even_for_simple_request():
    c = choose_drawing_model("Draw a simple triangle carefully.", mode="standard", best_variant="high")
    assert c.best is True and c.variant == "high"
    assert "explicitly" in c.reason


def test_rough_sketch_forces_low_unless_explicit_best():
    c = choose_drawing_model("Draw a rough sketch of a free-body diagram.", mode="best")
    assert c.best is False and c.variant == "low"
    c = choose_drawing_model("Draw a quick sketch of a triangle, use the best drawing model.", mode="best")
    assert c.best is True and c.variant == "max"


def test_modes():
    q = "Draw a free-body diagram of a block on a slope."
    assert choose_drawing_model(q, mode="standard").variant == "low"
    assert choose_drawing_model(q, mode="on_request").variant == "low"
    assert choose_drawing_model(q, mode="best").variant == "max"
    assert choose_drawing_model("Draw a triangle.", mode="best", best_variant="high").variant == "high"
    # On request only escalates when the request explicitly asks for care/best.
    assert choose_drawing_model("Draw a free-body diagram carefully.", mode="on_request", best_variant="max").variant == "max"


def test_custom_escalate_keywords():
    c = choose_drawing_model("Draw the Feynman diagram for electron scattering.", mode="auto", extra_keywords=["Feynman diagram"])
    assert c.best is True and "custom trigger" in c.reason
    c2 = choose_drawing_model("Draw a simple triangle.", mode="auto", extra_keywords=["Feynman diagram"])
    assert c2.best is False


def test_default_choose_uses_standard_low():
    c = choose_drawing_model("Show me the formula for kinetic energy.")
    assert c.best is False and c.variant == "low"
    assert "Standard" in c.reason
    c2 = choose_drawing_model("Show me the formula for kinetic energy.", mode="bogus")
    assert c2.best is False and c2.variant == "low"


def test_settings_roundtrip(tmp_path):
    p = tmp_path / "settings.json"
    s = Settings(drawing_model="auto", drawing_best_variant="high", drawing_escalate_keywords=["Feynman diagram", " "], chat_effort="max")
    s.validate()
    save_settings(s, p)
    s2 = load_settings(p)
    assert s2.drawing_model == "auto"
    assert s2.drawing_best_variant == "high"
    assert s2.drawing_escalate_keywords == ["Feynman diagram"]
    assert s2.chat_effort == "max"
    s3 = Settings(drawing_model="weird", drawing_best_variant="nope", chat_effort="bogus")
    s3.validate()
    assert s3.drawing_model == "standard" and s3.drawing_best_variant == "max" and s3.chat_effort == "high"
