import json
from pathlib import Path

import pytest

from app.visual import (
    BoardStore, VisualError, _norm_diagram, _norm_formula, extract_json_object,
    normalize_visual_page,
)


def test_extract_json_plain_fenced_and_prose():
    obj = {"title": "T", "cards": []}
    raw = json.dumps(obj)
    assert extract_json_object(raw) == obj
    assert extract_json_object("```json\n" + raw + "\n```") == obj
    assert extract_json_object("Here is the page:\n" + raw + "\nThanks") == obj
    with pytest.raises(VisualError):
        extract_json_object("not json at all")


def test_extract_json_repairs_common_breaks():
    raw = "{'title': 'T', 'cards': []}"  # single quotes (json_repair)
    assert extract_json_object(raw) == {"title": "T", "cards": []}


def test_normalize_formula_card():
    raw = {
        "title": "Energy",
        "cards": [{
            "type": "formula", "title": "Kinetic energy",
            "latex": ["$K = \\frac{1}{2} m v^2$"], "caption": "Depends on speed squared.",
        }],
    }
    page = normalize_visual_page(raw, query="kinetic energy formula")
    c = page["cards"][0]
    assert c["type"] == "formula"
    assert c["latex"] == ["K = \\frac{1}{2} m v^2"]
    assert "speed squared" in c["caption"]
    assert page["query"] == "kinetic energy formula"


def test_normalize_diagram_clamps_and_validates():
    raw = {
        "title": "Forces",
        "cards": [{
            "type": "diagram", "title": "Block", "caption": "Normal and weight.",
            "elements": [
                {"kind": "box", "shape": "rectangle", "x": 900, "y": -20, "w": 500, "h": 0, "text": "m", "color": "blue"},
                {"kind": "arrow", "from": [100, 100], "to": [100, 20], "label": "N", "color": "red"},
                {"kind": "line", "from": [0, 0], "to": [0, 0]},  # zero length -> dropped
                {"kind": "text", "x": 10, "y": 10, "text": "hello", "size": "xl", "color": "neon"},
                {"kind": "curve", "points": [[0, 0], [100, 100], [200, 150]], "color": "violet"},
                {"kind": "unknown", "x": 1},
            ],
        }],
    }
    page = normalize_visual_page(raw, query="block on incline")
    c = page["cards"][0]
    assert c["type"] == "diagram"
    assert c["width"] == 800 and c["height"] == 500
    kinds = [e["kind"] for e in c["elements"]]
    assert kinds == ["box", "arrow", "text", "curve"]
    box = c["elements"][0]
    assert 0 <= box["x"] < 800 and 0 <= box["y"] < 500
    assert box["w"] >= 24 and box["h"] >= 20
    assert box["w"] + box["x"] <= 800 and box["h"] + box["y"] <= 500
    assert box["color"] == "blue"
    assert c["elements"][1]["label"] == "N"
    assert c["elements"][2]["size"] == "m" and c["elements"][2]["color"] == "black"


def test_normalize_rejects_empty_garbage():
    with pytest.raises(VisualError):
        normalize_visual_page({"title": "nope", "cards": [{"type": "unknown"}]}, query="x")
    with pytest.raises(VisualError):
        normalize_visual_page({"title": "nope"}, query="x")
    assert _norm_formula({}) is None
    assert _norm_diagram({"elements": []}) is None
    with pytest.raises(VisualError):
        normalize_visual_page({"cards": [{"type": "diagram", "elements": []}]}, query="x")


def test_norm_formula_handles_alternate_fields_and_delimiters():
    c = _norm_formula({"formulas": r"\[E = mc^2\]", "notes": "mass-energy"})
    assert c["latex"] == ["E = mc^2"]
    assert c["caption"] == "mass-energy"


def test_board_store_roundtrip_and_limit(tmp_path: Path):
    path = tmp_path / "board.json"
    bs = BoardStore(path=path)
    page = normalize_visual_page({
        "title": "P1",
        "cards": [{"type": "formula", "latex": ["a^2 + b^2 = c^2"], "caption": "Pythagoras"}],
    }, query="pythagoras")
    bs.add_page(page)
    payload = bs.payload()
    assert payload["pages"][0]["id"] == page["id"]
    assert payload["activeId"] == page["id"]
    assert payload["pages"][0]["cards"][0]["latex"] == ["a^2 + b^2 = c^2"]

    bs2 = BoardStore(path=path)
    assert bs2.payload()["pages"][0]["title"] == page["title"]

    for i in range(15):
        bs2.add_page({"id": f"p{i}", "title": f"P{i}", "query": "q", "created": i, "cards": []})
    assert len(bs2.payload()["pages"]) == 12
    bs2.clear()
    assert bs2.payload()["pages"] == []


def test_normalize_allows_several_cards_per_page():
    raw = {"title": "Many topics", "cards": [
        {"type": "formula", "title": f"T{i}", "latex": [f"x = {i}"], "caption": "c"} for i in range(5)
    ]}
    page = normalize_visual_page(raw, query="several topics")
    assert len(page["cards"]) == 5
