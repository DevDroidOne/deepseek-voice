"""Decide which reasoning effort the drawing sub-agent should use.

Board drawings default to low reasoning effort (`drawing_model="standard"`),
fast and cheap for simple sketches/formulas. The policy also supports best
(always `drawing_best_variant`, default max), auto escalation, and
on-request-only, plus per-request voice phrases. The model tier is chosen by
the caller (Sonnet by default, or Flash).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

DRAWING_MODES = ("auto", "on_request", "best", "standard")


@dataclass
class DrawingModelChoice:
    tier: str = "balanced"          # default tier; caller may switch to Sonnet
    variant: str = "low"            # reasoning effort passed to OpenCode
    model_label: str = "low effort"
    best: bool = False
    reason: str = ""
    score: int = 0


# Inherently complex visual subjects: these get +2 (enough to escalate on their own).
_COMPLEX_SUBJECTS = [
    r"free[\s-]?body", r"ray\s+diagrams?", r"\bcircuits?\b", r"\bschematic\b", r"field\s+lines?",
    r"electric\s+field", r"magnetic\s+field", r"magnetic\s+flux", r"electric\s+potential",
    r"\borbital\b", r"\borbitals\b", r"molecular\s+geometry", r"lewis\s+structure", r"reaction\s+mechanism",
    r"\bmolecule\b", r"\bpunnett\b", r"\bpedigree\b", r"energy\s+(?:level|diagram)", r"crystal\s+structure",
    r"unit\s+cell", r"cross[\s-]?section", r"\banatomy\b", r"\b3d\b", r"three[\s-]?dimensional",
    r"\bperspective\b", r"phase\s+diagram", r"state\s+machine", r"system\s+of\s+(?:equations|forces)",
    r"vector\s+addition", r"components?\s+of\s+(?:a\s+)?(?:vector|force)", r"\binterference\b",
    r"\bdiffraction\b", r"\brefraction\b", r"\breflection\b", r"inclined\s+plane", r"\bpulley\b",
    r"\bpendulum\b", r"equipotential", r"\boptics\b", r"\blens\b", r"\bmirror\b", r"\bprism\b",
    r"\bwaves?\b", r"\bwavelength\b",
]

# Plotting a curve/function with meaningful features gets +2.
_PLOT_DETAIL = (
    r"\b(?:graph|plot|curve|sketch\s+the\s+(?:graph|curve|function))"
    r"\b.{0,70}\b(?:of|for|y\s*=|f\s*\(|x\s*=|sin|cos|tan|e\^|x\^|function|equation|data|points?|"
    r"intercepts?|vertex|asymptotes?|derivative|integral|area|slope|roots?|maximum|minimum|parabola)\b"
)
_PLOT_DETAIL2 = (
    r"\b(?:y\s*=|f\s*\(x\)|quadratic|parabola|sine\s+wave|cosine\s+wave|exponential|logarithm|"
    r"hyperbola|ellipse|polar\s+curve|parametric)\b.{0,70}\b(?:graph|plot|sketch|draw)\b"
)

# Moderately detailed requests get +1.
_MEDIUM_CUES = [
    r"\bgraph\b", r"\bplot\b", r"\baxes\b", r"\blabell?ed\b", r"\bto\s+scale\b", r"\bmulti(?:ple)?[\s-]part\b",
    r"\bstep[\s-]by[\s-]step\b", r"\bgeometry\b", r"\bgeometric\b", r"\btriangles?\b", r"\bcircles?\b",
    r"\bangle[s]?\b", r"\bvectors?\b", r"\bslopes?\b", r"\bintercepts?\b", r"\bvertex\b", r"\basymptotes?\b",
    r"\binequalit(?:y|ies)\b", r"\bshaded\s+region\b", r"\bnumber\s+line\b", r"\bflow\s*chart\b",
    r"\bflowchart\b", r"\bdiagram\s+with\b", r"\bwith\s+(?:all\s+)?(?:the\s+)?labels?\b",
    r"\blabell?ing\b", r"\bannotat(?:e|ed)\b", r"\bcompare\b", r"\bcomparison\b", r"\bboth\b",
]

# Multiple separate drawings requested.
_MULTI_VISUAL = (
    r"\b(?:two|three|four|several|multiple|a\s+few|a\s+set\s+of)\s+"
    r"(?:diagrams?|graphs?|plots?|sketches?|figures?|charts?|panels?|cards?|versions?|illustrations?)\b"
    r"|\b(?:diagram|graph|plot|sketch|chart)\s*(?:,|and|\+|&)\s*(?:a\s+|an\s+|the\s+)?"
    r"(?:diagram|graph|plot|sketch|chart|flowchart|map)\b"
)
_MULTI_ACTIONS = r"\b(?:and|plus|also|then)\s+(?:draw|sketch|plot|graph|show|include|add)\b"

# Explicitly asking for a careful / best / high-effort drawing.
_FORCE_BEST = [
    r"\b(?:draw|sketch|plot|illustrate|make|do|render)\b.{0,35}\b(?:carefully|accurately|precisely|neatly|properly)\b",
    r"\b(?:careful|accurate|precise|detailed|high[\s-]quality|textbook[\s-]quality|publication[\s-]quality|neat|thorough)\b"
    r".{0,30}\b(?:drawing|diagram|sketch|graph|plot|figure|illustration|picture)\b",
    r"\b(?:drawing|diagram|sketch|graph|plot|figure|illustration)\b.{0,30}\b(?:careful|accurate|precise|detailed|"
    r"high[\s-]quality|textbook[\s-]quality|publication[\s-]quality|to\s+scale|neat|thorough)\b",
    r"\b(?:best|better|stronger|high[\s-]effort|high[\s-]quality)\s+(?:drawing\s+|sketch\s+|visual\s+)?model\b",
    r"\buse\s+the\s+(?:best|better|stronger)\s+(?:model|effort|drawing)\b",
    r"\btake\s+your\s+time\b", r"\bto\s+scale\b", r"\bwith\s+accurate\s+(?:proportions?|coordinates?|geometry|scale)\b",
    r"\bwell[\s-]proportioned\b",
]

# Explicitly asking for a quick/rough/simple drawing (down-ranks auto escalation).
_FORCE_LOW = [
    r"\brough\s+(?:sketch|drawing|diagram|draft)\b", r"\bquick\s+(?:sketch|drawing|diagram|doodle)\b",
    r"\bjust\s+a\s+(?:rough|quick|simple|basic)?\s*(?:sketch|drawing|doodle)\b",
    r"\bkeep\s+(?:it|the\s+(?:drawing|sketch|diagram))\s+(?:simple|basic|rough|minimal)\b",
    r"\bsimple\s+(?:sketch|drawing|diagram|figure)\b", r"\bbasic\s+(?:sketch|drawing|diagram|shape)\b",
    r"\bminimal\s+(?:sketch|drawing|diagram)\b", r"\bsimple\s+[\w-]+\s+diagram\b",
    r"\bstandard\s+drawing\s+model\b", r"\bdon'?t\s+overthink\b", r"\bno\s+need\s+to\s+be\s+(?:fancy|detailed)\b",
]


def _first_match(patterns: Iterable[str], text: str) -> str | None:
    for pat in patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            return m.group(0).strip()
    return None


def _word_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9][A-Za-z0-9'\-]*", text))


def choose_drawing_model(
    text: str,
    *,
    mode: str = "standard",
    best_variant: str = "max",
    has_image: bool = False,
    extra_keywords: Iterable[str] | None = None,
) -> DrawingModelChoice:
    """Pick low vs high reasoning effort for the drawing sub-agent.

    Mode is only the default policy; explicit phrases in the request always win:
      * "draw carefully" / "best drawing model" / "accurate free-body diagram" -> best
      * "rough sketch" / "simple diagram" -> low effort
    Auto mode additionally escalates for complex subjects, detailed plots,
    multi-part drawings, long requests, attached-image drawing, and any custom
    `drawing_escalate_keywords` configured in data/settings.json.
    """
    raw = (text or "").strip()
    low = raw.lower()
    if mode not in DRAWING_MODES:
        mode = "standard"
    if best_variant not in ("high", "max"):
        best_variant = "max"

    force_best = _first_match(_FORCE_BEST, low)
    force_low = _first_match(_FORCE_LOW, low)

    score = 0
    reasons: list[str] = []
    if m := _first_match(_COMPLEX_SUBJECTS, low):
        score += 2
        reasons.append(f"complex subject ({m})")
    if re.search(_PLOT_DETAIL, low) or re.search(_PLOT_DETAIL2, low):
        score += 2
        reasons.append("detailed plot/graph")
    if _first_match(_MEDIUM_CUES, low):
        score += 1
        reasons.append("labelled/multi-part visual")
    if re.search(_MULTI_VISUAL, low):
        score += 2
        reasons.append("several visuals requested")
    elif re.search(_MULTI_ACTIONS, low):
        score += 1
        reasons.append("multiple drawing actions")
    if _word_count(raw) >= 20:
        score += 1
        reasons.append("long request")
    if has_image:
        score += 2
        reasons.append("drawing from an attached image")
    for kw in (extra_keywords or ()):
        k = str(kw).strip().lower()
        if k and k in low:
            score += 2
            reasons.append(f"custom trigger “{str(kw).strip()}”")
            break
    if force_best:
        # An explicit request for care/best quality is strong evidence by itself.
        reasons.append(f"asked for care ({force_best})")

    # ---- policy resolution: explicit request > chosen mode > auto score ----
    if force_best:
        best = True
        reason = f"explicitly asked for a careful/best drawing ({force_best})"
    elif force_low:
        best = False
        reason = f"asked for a simple/rough sketch ({force_low})"
    elif mode == "best":
        best = True
        reason = "drawing quality is set to Best (higher reasoning effort)"
    elif mode == "standard":
        best = False
        reason = "drawing quality is set to Standard (low effort)"
    elif mode == "on_request":
        best = False
        reason = "on request only — using low effort until you ask for care/best"
    else:
        best = score >= 2
        if best:
            reason = "; ".join(reasons[:3]) or "complex visual"
        else:
            reason = "simple visual request"

    variant = best_variant if best else "low"
    label = f"{variant} effort"
    return DrawingModelChoice(tier="balanced", variant=variant, model_label=label,
                              best=best, reason=reason, score=score)
