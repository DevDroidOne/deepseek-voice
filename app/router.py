"""Intent parsing and DeepSeek tier routing.

The router is intentionally local and deterministic (no extra LLM call), so
routing adds zero latency. It understands one-off voice overrides, sticky mode
commands, web-research requests, visual requests, and screen/book-page capture
commands.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .config import MODE_OVERRIDES, TIER_IDS, TIER_MODELS


@dataclass
class RouteDecision:
    tier: str                       # fast | balanced | deep
    reason: str                     # short human-readable why
    text: str                       # cleaned user text sent to the model
    original: str                   # original utterance
    research: bool = False          # launch background web research
    research_tier: str = "balanced" # research sub-agent model: fast (Flash Fast) or balanced (Flash)
    hard: bool = False              # deep reasoning request, handled by Flash with extra guidance
    factual: bool = False           # asks for a precise fact/number/name/date (worth extra effort)
    visual: bool = False            # launch background visual sub-agent
    visual_edit: bool = False       # edit the current board diagram instead of a new page
    override: str | None = None     # one-off voice override (fast/deep/sonnet)
    sub_tier: str = "balanced"      # drawing sub-agent model: balanced (Flash) or sonnet
    ui_override: str = "auto"


@dataclass
class BoardCommand:
    action: str                     # open | close | clear | undo | next | previous | goto | delete | status
    topic: str = ""
    silent: bool = False


# --------------------------------------------------------------------------- helpers
def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9'’\-]+", text)


def _wc(text: str) -> int:
    return len(_words(text))


def _norm(text: str) -> str:
    t = text.lower().strip()
    t = re.sub(r"[^a-z0-9' ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


# --------------------------------------------------------------------------- commands
_MODE_RE = re.compile(
    r"^(?:okay |ok |hey |please )?(?:"
    r"(?:switch|change|go|set)(?: it| things| the mode)?(?: back)? to"
    r"|use|set(?: the)? mode to|(?:let'?s )?(?:use|try)"
    r")\s+(?:sonnet|claude(?: sonnet)?|auto(?:matic)?|fast|quick|flash(?: fast)?|balanced|normal|deep|smart|think(?:ing)?)"
    r"(?:\s+(?:mode|level|model))?(?: please)?[.!?]*$"
    r"|^(?:sonnet|auto(?:matic)?|fast|flash|balanced|normal|deep)(?:\s+(?:mode|level))?(?: please)?[.!?]*$",
    re.IGNORECASE,
)


def parse_mode_command(text: str) -> str | None:
    """Sticky mode switch: 'fast' = Flash Fast, 'balanced' = Flash, 'sonnet' = Sonnet.

    Words like 'deep' or 'smart' are accepted as friendly aliases for Flash
    (there is no Pro model in the app).
    """
    if not _MODE_RE.match(text.strip()):
        return None
    t = _norm(text)
    if re.search(r"\b(sonnet|claude)\b", t):
        return "sonnet"
    if re.search(r"\bflash fast\b", t):
        return "fast"
    if re.search(r"\b(auto|automatic)\b", t):
        return "auto"
    if re.search(r"\bflash\b", t):
        return "balanced"
    if re.search(r"\b(fast|quick)\b", t):
        return "fast"
    if re.search(r"\b(balanced|normal|deep|smart|thinking|think)\b", t):
        return "balanced"
    return None


_STOP_EXACT = {
    "stop", "stop it", "stop talking", "stop please", "stop now", "okay stop", "ok stop",
    "be quiet", "quiet", "silence", "shut up", "shush", "wait", "wait a second",
    "wait a sec", "wait a moment", "hold on", "hold on a second", "hold on a sec",
    "pause", "cancel", "cancel that", "never mind", "nevermind", "that's enough",
    "enough", "okay that's enough", "ok thanks", "okay thanks",
}


def is_stop_phrase(text: str) -> bool:
    return _norm(text) in _STOP_EXACT


_STATUS_RE = re.compile(
    r"\b(?:are you (?:done|finished|still (?:working|researching|looking|searching))"
    r"|what did you find|did you find (?:it|anything|something)|any luck|anything yet"
    r"|what do you have(?: for me)?|how(?:'s| is) (?:the |that )?(?:research|lookup|look up|search)"
    r"|what(?:'s| is) taking so long|still (?:working|researching|looking)"
    r"|what are you (?:doing|drawing|sketching|working on)"
    r"|how(?:'s| is) (?:the |that )?(?:drawing|sketch|research|lookup|look up|search) (?:going|coming along)"
    r"|is (?:it|that|the (?:drawing|sketch|page)) (?:done|ready|finished)(?: yet)?)\b",
    re.IGNORECASE,
)


def is_status_query(text: str) -> bool:
    return bool(_STATUS_RE.search(text)) and _wc(text) <= 14


# --------------------------------------------------------------------------- capture commands
_PREFIX = r"(?:^|(?:can|could|would|will) you(?: please)?\s+|please\s+|let'?s\s+|now\s+|hey[, ]+|okay[, ]+|ok[, ]+)"
_TRIGGER = (
    r"(?:look at|check|read|see|show me|explain|describe|solve|capture|grab|use|"
    r"take a (?:look at|screenshot of|photo of|picture of)|what'?s on|what is on|"
    r"what does|what did|help me(?: with| on))"
)
_SCREEN_TARGET = r"(?:my |the |this )?(?:screen|monitor|display|screenshot)"
_BOOK_TARGET = (
    r"(?:the |this )?(?:webcam|camera|book page|page|book|textbook)"
)
_CAPTURE_SCREEN_RE = re.compile(
    _PREFIX + r"\s*(?:please\s+)?" + _TRIGGER + r"\b.{0,48}?\b" + _SCREEN_TARGET + r"\b",
    re.IGNORECASE,
)
_CAPTURE_BOOK_RE = re.compile(
    _PREFIX + r"\s*(?:please\s+)?" + _TRIGGER + r"\b.{0,48}?\b" + _BOOK_TARGET + r"\b",
    re.IGNORECASE,
)


def detect_capture_command(text: str) -> str | None:
    """Return 'screen' or 'book' when the utterance asks to look at what's visible."""
    t = text.strip()
    if _CAPTURE_SCREEN_RE.search(t):
        return "screen"
    # Don't mistake "show me a picture of a book" for a webcam command.
    if re.search(r"\b(?:picture|image|photo|diagram|illustration|drawing) of\b", t, re.IGNORECASE) and not re.search(
        r"\b(?:screen|webcam|camera|book page|this page|the page|page in front|take a photo|take a picture)\b",
        t, re.IGNORECASE,
    ):
        return None
    if _CAPTURE_BOOK_RE.search(t):
        # "Show me the momentum formula page" is about a Study Board page, not the webcam.
        if re.search(r"\b(?:show|display|find|give|open|put)\s+me\b", t, re.IGNORECASE) and not re.search(
            r"\b(?:webcam|camera|book\s*page|textbook|this\s+page|the\s+page\s+in\s+front|"
            r"look\s+at|read|capture|photo|picture|screenshot)\b", t, re.IGNORECASE
        ):
            return None
        return "book"
    return None


# --------------------------------------------------------------------------- research / visual intent
_RESEARCH_RE = re.compile(
    r"\b(?:"
    r"search (?:the )?(?:web|internet|online)(?: for)?|web ?search|internet search"
    r"|(?:do|perform|run|conduct|start)\s+(?:some\s+|a\s+|the\s+|this\s+|that\s+|more\s+)?research\b"
    r"|research\s+(?:this|that|it|them|for me|the\b|some\b|on\b|about\b|into\b|online\b|more\b)"
    r"|(?:gain|get|gather|collect|build|have|give(?:\s+me)?|provide(?:\s+me)?|need|want)\s+(?:some\s+|a little\s+|more\s+|better\s+|proper\s+)?"
    r"(?:context|background|information|info|details|understanding)\s+(?:on|about|for|regarding)\b"
    r"|look\s+(?:it\s+|this\s+|that\s+|them\s+)?up\b|look\s+up\s+(?:on|online)\b"
    r"|find\s+out\b|check\s+(?:online|on the web|on the internet)\b"
    r"|look\s+(?:online|on the web|on the internet)\b|browse\s+(?:the\s+)?(?:web|internet)\b"
    r"|find\s+(?:it|this|that|them|the book|this book|that book|the topic|this topic|more|some information|information|info|details)"
    r"(?:\s+\w+){0,8}?\s+(?:online|on the web|on the internet)\b"
    r"|find\s+(?:me\s+)?(?:some\s+|a\s+|an\s+|the\s+)?(?:information|info|details|background)\s+(?:on|about|for)\b"
    r"|find\s+(?:me\s+)?(?:a |an |some )?(?:source|sources|article|articles|paper|papers|study|studies|website|websites|page|pages|resource|resources|book|textbook|guide)\s+(?:on|about|for)\b"
    r"|(?:find|search|look|check)\b.{0,45}\b(?:online|on the web|on the internet)\b"
    r"|(?:sources?|references?)\s+(?:on|about|for)\b"
    r"|look\s+into\s+(?:this|that|it|the book|this book|that book)\b"
    r"|google\s+(?:it|this|that|for)\b"
    r"|latest (?:news|research|studies|developments|version|release|information|updates?)"
    r"|most recent|up[- ]to[- ]date|breaking news|news (?:on|about)"
    r"|what(?:'s| is) (?:the )?(?:latest|newest|current|recent)"
    r"|what(?:'s| is) new (?:with|in|about|on)"
    r"|who won|release date|stock price|share price|weather forecast|forecast for"
    r"|cite (?:your |the )?sources?|with (?:sources|citations)|according to (?:the )?(?:latest|news)"
    r")\b",
    re.IGNORECASE,
)

_RESEARCH_DANGLING_RE = re.compile(
    r"\b(?:on|about|into|for|of|to|with|regarding|at|by|from|in|the|a|an|and|or|like|including|such\s+as)\s*$",
    re.IGNORECASE,
)


# "Research black holes" as a command (not "research shows that ...").
_RESEARCH_IMPERATIVE_RE = re.compile(
    r"^(?:(?:please|can you|could you|now|okay|ok|hey)[, ]+)*(?:go (?:and )?)?research\s+"
    r"(?!(?:shows?|suggests?|says?|has|have|is|was|are|were|indicates?|found|papers? are)\b)\w",
    re.IGNORECASE,
)


def is_research_request(text: str) -> bool:
    return bool(_RESEARCH_RE.search(text) or _RESEARCH_IMPERATIVE_RE.search(text.strip()))


def research_topic_missing(text: str) -> bool:
    """True for cut-off requests like 'can you do research on...' with no topic yet."""
    t = (text or "").strip().rstrip(" .!?,;:")
    if not t or not _RESEARCH_RE.search(t):
        return False
    return bool(_RESEARCH_DANGLING_RE.search(t))


_VISUAL_RE = re.compile(
    r"\b(?:"
    r"draw|sketch|illustrat(?:e|ion)|diagrams?|visuals?|visuali[sz]e|plot|graph (?:of|this|that|the|it|y|x|f)|"
    r"show me (?:a |an |the )?(?:picture|image|photo|photograph|diagram|graph|chart|figure|illustration|drawing|visual|sketch)|"
    r"find (?:me )?(?:a |an )?(?:picture|image|photo|photograph|diagram|illustration|drawing)"
    r"|(?:picture|image|photo|photograph|diagram|illustration)s? of|"
    r"on (?:the|our|my|your)\s+(?:study\s+)?(?:board|canvas)|put (?:it|that|this) on (?:the|our) (?:study )?board|"
    r"(?:show|write|display|put up|give)(?: me)?(?: the| that| this)? (?:formula|equation) for|"
    r"show (?:the |me the )?(?:formula|equation)|display (?:the )?(?:formula|equation)|"
    r"what(?:'s| is) the (?:formula|equation) for|"
    r"what does .{1,40} look like|show (?:me )?what .{1,40} looks? like|see what .{1,40} looks? like"
    r")\b",
    re.IGNORECASE,
)


def is_visual_request(text: str) -> bool:
    low = text.lower()
    if re.search(r"\b(?:diagram|picture|image|photo|illustration)\b", low) and re.search(
        r"\b(?:draw|sketch|show|find|make|create|give|put|see)\b", low
    ):
        return True
    return bool(_VISUAL_RE.search(text))


# Follow-up edits to the diagram currently on the board (only used when the
# active board page actually has a diagram).
_NEW_DRAWING_RE = re.compile(
    r"\b(?:draw|sketch|plot|graph|create|new\s+(?:diagram|sketch|drawing)|"
    r"show\s+me\s+(?:a|an|the|another)|make\s+(?:a|an)\s+(?:new|another)|"
    r"(?:diagram|sketch|drawing|graph|plot)\s+of\b)\b",
    re.IGNORECASE,
)
_EDIT_COMMAND_RE = re.compile(
    r"^(?:(?:please|hey|ok|okay)[, ]+)*"
    r"(?:(?:can|could|would|will)\s+you(?:\s+please)?\s+)?"
    r"(move|shift|nudge|rotate|resize|flip|mirror|extend|shorten|add|remove|delete|erase|"
    r"change|relabel|rename|replace|adjust|fix|correct|label|make|turn|slide|drag|set|"
    r"recolour|recolor|colour|color|paint|center|align|shrink|enlarge|grow)\b(.*)$",
    re.IGNORECASE,
)
_QUESTION_WORD_RE = re.compile(
    r"\b(?:how|what|why|when|where|who|whom|which|whose|whether)\b", re.IGNORECASE,
)
_MAKE_RESIZE_RE = re.compile(
    r"^(?:(?:it|that|this|them)\b|(?:the|that|this)\s+(?:\w+\s+){0,2}\w+)\s+"
    r"(?:bigger|smaller|larger|taller|shorter|wider|narrower|longer|higher|lower|"
    r"thicker|thinner|darker|lighter|rounder|straighter|more\s+\w+|less\s+\w+)\b",
    re.IGNORECASE,
)
_DIAGRAM_NOUN_RE = re.compile(
    r"\b(?:arrow|arrows|label|labels|text|box|boxes|block|circle|ellipse|oval|diamond|"
    r"line|lines|curve|curves|point|points|vertex|axis|axes|force|forces|friction|gravity|"
    r"weight|normal|vector|vectors|angle|angles|shape|shapes|diagram|sketch|drawing|graph|"
    r"plot|element|elements|dot|dots|segment|polygon|triangle|square|rectangle|bar|card|"
    r"title|caption|color|colour|formula|formulas|equation|equations|latex|mass|charge|"
    r"velocity|acceleration|momentum|tension|spring|"
    r"pulley|surface|slope|incline|ground|side|corner|top|bottom|left|right|center|middle)\b",
    re.IGNORECASE,
)
_LEADING_PREP_RE = re.compile(
    r"^(?:on|off|away|forward|forwards|back|backwards|up|down|out|in|over|about|for|with|"
    r"from|at|by|into|onto|to|towards?|through|across)\b",
    re.IGNORECASE,
)
_NON_EDIT_RE = re.compile(
    r"\b(?:if\s+i(?:'m|\s+am)\s+wrong|am\s+i\s+wrong|correct\s+me\b|"
    r"to\s+my\s+(?:notes?|list|shopping|calendar|todo)|to\s+the\s+(?:notes?|list)|"
    r"in\s+my\s+notes?)\b",
    re.IGNORECASE,
)


def is_drawing_edit_request(text: str) -> bool:
    """True for short board edits like 'move that arrow', 'add friction', 'make it bigger'."""
    t = " ".join((text or "").split()).strip()
    if not t:
        return False
    # Accept "on the board, ..." / "... on the board" phrasing.
    t = re.sub(r"^(?:on|to)\s+(?:the\s+)?board[\s,:;\-]+", "", t, flags=re.IGNORECASE)
    t = re.sub(r"[\s,;]+(?:on|to)\s+(?:the\s+)?board(?:\s+please)?[.!?]*$", "", t, flags=re.IGNORECASE)
    t = t.strip(" ,;.!?")
    if not t or _wc(t) > 16:
        return False
    if _NEW_DRAWING_RE.search(t) or _QUESTION_WORD_RE.search(t) or _NON_EDIT_RE.search(t):
        return False
    m = _EDIT_COMMAND_RE.match(t)
    if not m:
        return False
    verb = m.group(1).lower()
    rest = m.group(2).strip(" ,;.!?")
    if not rest:
        return False
    if verb == "make":
        return bool(_MAKE_RESIZE_RE.match(rest))
    if _LEADING_PREP_RE.match(rest):
        return False
    if _DIAGRAM_NOUN_RE.search(rest):
        return True
    words = _words(rest)
    return 1 <= len(words) <= 4


# --------------------------------------------------------------------------- study board commands
_BOARD_POLITE = (
    r"^(?:(?:please|hey|ok|okay)[, ]+)*"
    r"(?:(?:can|could|would|will)\s+you(?:\s+please)?\s+|you\s+can\s+)?"
)
_BOARD_LEADIN_RE = re.compile(
    r"^(?:(?:hey|hi|hello|okay|ok|so|well|alright|right|now|um|uh|actually|also|wait(?:\s+a\s+(?:sec(?:ond)?|moment))?|hold\s+on|never\s*mind|"
    r"no\s+problem|no\s+worries|just|i\s+said|i\s+mean|sorry|thanks|please)"
    r"[\s,;:\-]+)+",
    re.IGNORECASE,
)
_BOARD_SILENT_RE = re.compile(
    r"\b(?:don'?t\s+say\s+(?:anything|a\s+word|anything\s+else)|say\s+nothing|"
    r"without\s+saying\s+anything|silently|quietly|don'?t\s+reply|"
    r"no\s+need\s+to\s+(?:reply|say\s+anything))\b",
    re.IGNORECASE,
)
_BOARD_TAIL = (
    r"(?:\s+(?:please|for me|silently|quietly|without\s+saying\s+anything))*"
    r"(?:\s+and\s+(?:don'?t\s+say\s+(?:anything|a\s+word|anything\s+else)|"
    r"say\s+nothing|don'?t\s+reply|say\s+nothing\s+else))?"
    r"(?:\s+(?:please|for me|silently|quietly|first|now|too|as\s+well|completely|entirely|"
    r"right\s+now|again|already|so\s+far|of\s+everything|of\s+all(?:\s+of\s+it)?))*"
    r"(?:\s*(?:,|and|so|then)\s+(?:start\s+(?:fresh|over|a\s+new\s+(?:chat|conversation))|"
    r"let'?s\s+start\s+(?:fresh|over)|we\s+can\s+start\s+(?:fresh|over)))?"
    r"[.!?]*$"
)
_BOARD_STATUS_RE = re.compile(
    _BOARD_POLITE + r"(?:is|are)\s+(?:the\s+|my\s+)?(?:study\s+)?board\s+"
    r"(?:open|closed|visible|showing|up)(?:\s+right\s+now)?\s*[?]*$",
    re.IGNORECASE,
)
_BOARD_OPEN_RE = re.compile(
    _BOARD_POLITE + r"(?:open|show|display|reveal|bring\s+up|pull\s+up)\s+(?:me\s+)?"
    r"(?:the\s+|my\s+|our\s+)?(?:study\s+)?board" + _BOARD_TAIL, re.IGNORECASE,
)
_BOARD_CLOSE_RE = re.compile(
    _BOARD_POLITE + r"(?:close|hide|shut|dismiss|minimize)\s+"
    r"(?:the\s+|that\s+|this\s+|my\s+|our\s+)?(?:study\s+)?board" + _BOARD_TAIL, re.IGNORECASE,
)
_BOARD_CLEAR_RE = re.compile(
    _BOARD_POLITE + r"(?:"
    r"(?:clear|wipe|empty|erase|reset)\s+(?:the\s+|my\s+|our\s+)?(?:whole\s+|entire\s+)?(?:study\s+)?board"
    r"(?:\s+of\s+(?:everything|all(?:\s+of\s+it)?))?"
    r"|(?:clear|wipe|empty|erase)\s+(?:everything|all(?:\s+of\s+it)?)\s+(?:off|from|on)\s+"
    r"(?:the\s+|my\s+|our\s+)?(?:study\s+)?board"
    r"|(?:clear|wipe)\s+it)"
    + _BOARD_TAIL, re.IGNORECASE,
)
_BOARD_UNDO_RE = re.compile(
    _BOARD_POLITE + r"(?:"
    r"undo(?:\s+(?:that|this|the\s+(?:last\s+)?(?:change|edit|action)))?"
    r"|bring\s+(?:it|that)\s+back|put\s+(?:it|that)\s+back"
    r"|restore\s+(?:it|that|the\s+board))"
    + _BOARD_TAIL, re.IGNORECASE,
)
_BOARD_DELETE_RE = re.compile(
    _BOARD_POLITE + r"(?:delete|remove|get\s+rid\s+of)\s+"
    r"(?:this|that|the\s+(?:current|last))?\s*(?:board\s+)?(?:page|drawing|sketch|card)"
    + _BOARD_TAIL, re.IGNORECASE,
)
_BOARD_GET_RID_RE = re.compile(
    _BOARD_POLITE + r"(?:get\s+rid\s+of|remove|delete)\s+(?:it|that|this)"
    r"(?:\s+(?:sketch|drawing|page|card))?" + _BOARD_TAIL, re.IGNORECASE,
)
_BOARD_STOP_DRAW_RE = re.compile(
    _BOARD_POLITE + r"(?:stop|cancel|abort|kill|quit)\s+"
    r"(?:the\s+|that\s+|this\s+|your\s+)?(?:drawing|sketch|sketching|visual|card|job)"
    + _BOARD_TAIL, re.IGNORECASE,
)
_BOARD_GOTO_RE = re.compile(
    _BOARD_POLITE + r"(?:go\s+back\s+to|go\s+to|switch\s+to|back\s+to|show(?:\s+me)?|"
    r"open|find|display|(?:can|could)\s+i\s+(?:see|view|look\s+at|get)|let\s+me\s+see)\s+"
    r"(?:the\s+|my\s+|our\s+)?(.+?)\s+"
    r"(?:drawing|sketch|page|diagram|card|formula)(?:\s+(?:please|instead|now))?[.!?]*$",
    re.IGNORECASE,
)
_BOARD_NEXT_RE = re.compile(
    _BOARD_POLITE + r"(?:(?:go\s+to|show|open)\s+(?:the\s+)?)?"
    r"(?:next|previous|prev)\s+(?:board\s+)?(?:page|drawing|sketch|card)"
    + _BOARD_TAIL, re.IGNORECASE,
)
_BOARD_PAGE_STEP_RE = re.compile(
    _BOARD_POLITE + r"(?:page\s+(forward|back)|go\s+(forward|back)(?:\s+a)?\s+page)"
    + _BOARD_TAIL, re.IGNORECASE,
)


def parse_board_command(text: str) -> BoardCommand | None:
    """Deterministic Study Board window/page commands (no model call)."""
    t = " ".join((text or "").split()).strip()
    if not t:
        return None
    t = _BOARD_LEADIN_RE.sub("", t).strip()
    if not t:
        return None
    silent = bool(_BOARD_SILENT_RE.search(t))
    if _BOARD_STATUS_RE.match(t):
        return BoardCommand("status", silent=silent)
    if _BOARD_OPEN_RE.match(t):
        return BoardCommand("open", silent=silent)
    if _BOARD_CLOSE_RE.match(t):
        return BoardCommand("close", silent=silent)
    if _BOARD_CLEAR_RE.match(t):
        return BoardCommand("clear", silent=silent)
    if _BOARD_UNDO_RE.match(t):
        return BoardCommand("undo", silent=silent)
    if _BOARD_STOP_DRAW_RE.match(t):
        return BoardCommand("stop_draw", silent=silent)
    if _BOARD_DELETE_RE.match(t) or _BOARD_GET_RID_RE.match(t):
        return BoardCommand("delete", silent=silent)
    m = _BOARD_GOTO_RE.match(t)
    if m:
        topic = m.group(1).strip(" ,;:\"'")
        if topic and not re.match(r"^(?:next|previous|prev)\b", topic, re.IGNORECASE):
            return BoardCommand("goto", topic, silent=silent)
    m = _BOARD_NEXT_RE.match(t)
    if m:
        low = m.group(0).lower()
        return BoardCommand("previous" if re.search(r"\b(?:previous|prev)\b", low) else "next", silent=silent)
    m = _BOARD_PAGE_STEP_RE.match(t)
    if m:
        direction = (m.group(1) or m.group(2) or "").lower()
        return BoardCommand("next" if direction == "forward" else "previous", silent=silent)
    return None


# --------------------------------------------------------------------------- chat history commands
_CHAT_CLEAR_RE = re.compile(
    _BOARD_POLITE + r"(?:clear|wipe|erase|reset)\s+"
    r"(?:the\s+|my\s+|our\s+|this\s+)?(?:whole\s+|entire\s+)?"
    r"(?:chat|conversation|history)(?:\s+(?:history|log))?"
    + _BOARD_TAIL, re.IGNORECASE,
)
_CHAT_RESTORE_RE = re.compile(
    _BOARD_POLITE + r"(?:"
    r"bring\s+(?:the\s+|my\s+)?(?:chat|conversation)\s+back"
    r"|bring\s+back\s+(?:the\s+|my\s+)?(?:chat|conversation)"
    r"|restore\s+(?:the\s+|my\s+)?(?:chat|conversation)"
    r"|undo\s+the\s+(?:chat|conversation))"
    + _BOARD_TAIL, re.IGNORECASE,
)


def parse_chat_command(text: str) -> str | None:
    """Local chat-history commands: 'clear' or 'restore'. Never matches 'clear the board'."""
    t = " ".join((text or "").split()).strip()
    if not t:
        return None
    t = _BOARD_LEADIN_RE.sub("", t).strip()
    if not t:
        return None
    if _CHAT_CLEAR_RE.match(t):
        return "clear"
    if _CHAT_RESTORE_RE.match(t):
        return "restore"
    return None


# --------------------------------------------------------------------------- study memory commands
@dataclass
class MemoryCommand:
    action: str                     # clear | forget_last | forget_topic | list
    topic: str = ""


_MEM_CLEAR_RE = re.compile(
    _BOARD_POLITE + r"(?:clear|wipe|delete|erase|reset)\s+"
    r"(?:my\s+|the\s+)?(?:whole\s+|entire\s+)?study\s+memory" + _BOARD_TAIL,
    re.IGNORECASE,
)
_MEM_LIST_RE = re.compile(
    _BOARD_POLITE + r"(?:tell\s+me\s+)?(?:"
    r"what\s+(?:did|have|do)\s+i\s+struggle(?:d)?\s+with"
    r"|what\s+am\s+i\s+struggling\s+with"
    r"|what\s+are\s+my\s+(?:weak|difficult|trouble)\s+(?:spots?|topics?|areas?)"
    r"|what\s+do\s+i\s+struggle\s+with)"
    + _BOARD_TAIL, re.IGNORECASE,
)
_MEM_FORGET_TOPIC_EXPLICIT_RE = re.compile(
    _BOARD_POLITE + r"forget\s+(?:that|this)\s+topic" + _BOARD_TAIL, re.IGNORECASE,
)
_MEM_REMOVE_FROM_RE = re.compile(
    _BOARD_POLITE + r"(?:remove|delete|forget)\s+(?:about\s+)?(.+?)\s+"
    r"from\s+(?:my\s+)?(?:study\s+)?memory" + _BOARD_TAIL, re.IGNORECASE,
)
_MEM_FORGET_BARE_RE = re.compile(
    _BOARD_POLITE + r"forget\s+(?:that|this)" + _BOARD_TAIL, re.IGNORECASE,
)


def parse_memory_command(text: str, *, allow_bare: bool = False) -> MemoryCommand | None:
    t = " ".join((text or "").split()).strip()
    if not t:
        return None
    t = _BOARD_LEADIN_RE.sub("", t).strip()
    if not t:
        return None
    if _MEM_CLEAR_RE.match(t):
        return MemoryCommand("clear")
    if _MEM_LIST_RE.match(t):
        return MemoryCommand("list")
    if _MEM_FORGET_TOPIC_EXPLICIT_RE.match(t):
        return MemoryCommand("forget_last")
    m = _MEM_REMOVE_FROM_RE.match(t)
    if m:
        topic = m.group(1).strip(" ,;:!?\"'")
        if topic and topic.lower() not in ("that", "it", "this"):
            return MemoryCommand("forget_topic", topic)
    if allow_bare and _MEM_FORGET_BARE_RE.match(t):
        return MemoryCommand("forget_last")
    return None


# --------------------------------------------------------------------------- overrides
_FAST_PREFIX = re.compile(
    r"^(?:quick answer|quick check|short answer|fast answer|answer quickly|quickly|in short|briefly)"
    r"\s*[,:;\-]?\s+",
    re.IGNORECASE,
)
_FAST_SUFFIX = re.compile(
    r"[,;.\s]+(?:keep it (?:quick|short|brief)|be quick|in one sentence|one sentence please|quickly|briefly)"
    r"\s*[.!?]*$",
    re.IGNORECASE,
)
_DEEP_PREFIX = re.compile(
    r"^(?:think hard|think deeply|think carefully|take your time|go deep|deep dive|"
    r"slow down and think|reason carefully|think this through)\s*[,:;\-]?\s+",
    re.IGNORECASE,
)
_DEEP_SUFFIX = re.compile(
    r"[,;.\s]+(?:think hard|think carefully|think this through|take your time)\s*[.!?]*$",
    re.IGNORECASE,
)


_SONNET_PREFIX = re.compile(
    r"^(?:(?:please\s+)?(?:ask|use)\s+(?:claude\s+)?sonnet(?:\s+(?:to|for this|for that))?\s*[,:;\-]?"
    r"|(?:claude\s+)?sonnet\s*[,:])\s+",
    re.IGNORECASE,
)
_SONNET_SUFFIX = re.compile(
    r"[,;.\s]+(?:with|using|use)\s+(?:claude\s+)?sonnet\s*[.!?]*$", re.IGNORECASE,
)


def parse_tier_override(text: str) -> tuple[str | None, str]:
    """Find a one-off voice override ('quick answer, ...', 'think hard ...')."""
    t = text.strip()
    if _SONNET_PREFIX.search(t):
        cleaned = _SONNET_PREFIX.sub("", t, count=1).strip()
        return "sonnet", cleaned or t
    m = _SONNET_SUFFIX.search(t)
    if m:
        cleaned = t[: m.start()].strip(" ,;.")
        if len(_words(cleaned)) >= 2:
            return "sonnet", cleaned
    if _FAST_PREFIX.search(t):
        cleaned = _FAST_PREFIX.sub("", t, count=1).strip()
        return "fast", cleaned or t
    m = _FAST_SUFFIX.search(t)
    if m:
        cleaned = t[: m.start()].strip(" ,;.")
        if len(_words(cleaned)) >= 2:
            return "fast", cleaned
    if _DEEP_PREFIX.search(t):
        cleaned = _DEEP_PREFIX.sub("", t, count=1).strip()
        return "deep", cleaned or t
    m = _DEEP_SUFFIX.search(t)
    if m:
        cleaned = t[: m.start()].strip(" ,;.")
        if len(_words(cleaned)) >= 2:
            return "deep", cleaned
    return None, t


# --------------------------------------------------------------------------- tier heuristics
_DEEP_RE = re.compile(
    r"\b(?:"
    r"derive|derivation|prove|proof|step[- ]by[- ]step|walk me through|in depth|in detail|deep dive"
    r"|compare and contrast|analy[sz]e|evaluate|critique|justify|show that|solve|"
    r"what would happen if|thought experiment|paradox|first principles|"
    r"lagrangian|hamiltonian|schr[oö]dinger|maxwell(?:'s)? equations?|general relativity|special relativity"
    r"|quantum field|quantum mechanics|eigenvalue|eigenvector|eigenstate|tensor|field equations|"
    r"navier[- ]stokes|differential equation|integral of|integrate|from first principles|"
    r"theorem|converges?|diverges?|limit as|maxwell"
    r")\b",
    re.IGNORECASE,
)

_EXPLAIN_RE = re.compile(
    r"\b(?:explain|teach|help me (?:understand|with|work through)|practice|practi[sc]e|"
    r"quiz me|test me|give me an example|example of|what happens|how does|how do|why does|why do|why is"
    r"|correct my|is this right|check my)\b",
    re.IGNORECASE,
)

_LANGUAGE_RE = re.compile(
    r"\b(?:translate|translation|how do (?:you|i) say|how to say|in (?:spanish|french|german|japanese|"
    r"italian|portuguese|chinese|korean|russian|arabic|dutch|latin|hindi)|spell|pronounce|"
    r"conjugat\w*|vocabulary|grammar|practice (?:my |some )?(?:spanish|french|german|japanese|"
    r"italian|portuguese|chinese|korean|russian|english)|practice with me)\b",
    re.IGNORECASE,
)

_SIMPLE_CHITCHAT_RE = re.compile(
    r"^(?:hi|hello|hey|hi there|hello there|hey there|yo|sup|good morning|good afternoon|good evening|good night|"
    r"thanks|thank you|thanks a lot|thank you so much|ok|okay|got it|nice|cool|great|awesome|perfect|"
    r"see you|bye|goodbye|how are you|how's it going)[.!, ]*$",
    re.IGNORECASE,
)

_QUICK_FACT_RE = re.compile(
    r"^(?:what(?:'s| is| are)|who|when|where|which|how (?:many|much|far|tall|fast|old|big))\b",
    re.IGNORECASE,
)


def is_deep_question(text: str) -> bool:
    return bool(_DEEP_RE.search(text))


_DEEP_RESEARCH_RE = re.compile(
    r"\b(?:research (?:this|that|it|the|on|about|for me)|do (?:some |a little |a bit of )?(?:deep )?research"
    r"|deep research|in depth|literature (?:review|on)|studies on|compare|comparison of|analy[sz]e|evaluate"
    r"|critique|explain why|why does|why do|how does|how do|review of|survey of|meta-analysis"
    r"|look into|what does .* mean|implications|evidence (?:on|for|against))\b",
    re.IGNORECASE,
)


def _classify(text: str, *, has_image: bool = False, has_docs: bool = False,
              budget_saver: bool = True) -> tuple[str, str, bool]:
    """Return (tier, reason, hard). Tier is only 'fast' (Flash Fast) or 'balanced' (Flash)."""
    wc = _wc(text)
    language = bool(_LANGUAGE_RE.search(text))
    explain = bool(_EXPLAIN_RE.search(text))
    deep = is_deep_question(text)

    if _SIMPLE_CHITCHAT_RE.match(text.strip()):
        return "fast", "Quick reply", False
    if deep:
        return "balanced", "Deep reasoning on Flash", True
    if not budget_saver:
        # Permissive routing: Flash Fast may be used for quick everyday questions.
        if language:
            if wc <= 12 and re.search(r"\b(?:translate|how do (?:you|i) say|how to say|spell|pronounce|what does .* mean)\b", text, re.IGNORECASE):
                return "fast", "Quick language question", False
            return "balanced", "Language practice", False
        if _QUICK_FACT_RE.match(text.strip()) and wc <= 10 and not explain:
            return "fast", "Quick question", False
        if wc <= 8 and not explain:
            return "fast", "Quick question", False
        if re.search(r"\b(?:what does .{1,40} mean|define|definition of|meaning of)\b", text, re.IGNORECASE) and wc <= 18 and not explain:
            return "fast", "Quick definition", False
    if wc >= 34 and not has_image and not has_docs:
        return "balanced", "Deep reasoning on Flash", True
    if language:
        return "balanced", "Language practice", False
    if has_image:
        return "balanced", "Looking at your screenshot/page", False
    if has_docs:
        return "balanced", "Using your attached material", False
    return "balanced", "Normal tutoring", False


_FACTUAL_RE = re.compile(
    r"\b(?:who|whom|whose|when|what\s+year|in\s+which\s+year|which\s+year|what\s+century"
    r"|where\s+(?:is|was|are|were)|which\s+(?:country|city|planet|element|continent|ocean|river|"
    r"mountain|scientist|author|president|king|queen|inventor|discoverer)"
    r"|how\s+(?:many|much|far|tall|high|fast|old|long|big|large|deep|hot|cold|heavy)"
    r"|what\s+(?:is|was)\s+the\s+(?:capital|population|distance|mass|charge|speed|boiling|melting|"
    r"atomic|chemical|symbol|formula|value|date|name|number|height|depth|age|temperature|density)"
    r"|what\s+does\s+.{1,40}\s+stand\s+for|exact(?:ly)?|specific\s+(?:number|value|date|year|name|amount)"
    r"|quote|citation|cite\s+your|source\s+for)\b",
    re.IGNORECASE,
)


def looks_factual_question(text: str) -> bool:
    """Questions asking for a precise fact/date/number/name — worth extra care."""
    return bool(_FACTUAL_RE.search(text or ""))


@dataclass
class ChatEffortChoice:
    variant: str | None = None      # reasoning effort variant for Flash (None = model default)
    label: str = "default"          # "default" | "high" | "max"
    reason: str = ""


CHAT_EFFORT_MODES = ("high", "auto", "standard", "max")


def choose_chat_effort(tier: str, *, mode: str = "high", hard: bool = False,
                       factual: bool = False, grounded: bool = False) -> ChatEffortChoice:
    """Choose the OpenCode reasoning-effort variant for the main chat model.

    Flash Fast stays fast. For Flash and Sonnet:
      * high (default) -> variant high for every chat turn
      * auto           -> variant high for hard, factual-precision, or grounded
                          (attached docs/images, research summaries) turns, else default
      * max            -> variant max for every chat turn (strongest, slower)
      * standard       -> model default effort, except a hard/"think hard" turn still
                          gets high once
    """
    if tier == "fast":
        return ChatEffortChoice(None, "default", "Flash Fast")
    if mode not in CHAT_EFFORT_MODES:
        mode = "high"
    if mode == "max":
        return ChatEffortChoice("max", "max", "chat effort set to Max")
    if mode == "high":
        return ChatEffortChoice("high", "high", "chat effort set to High")
    if mode == "standard":
        if hard:
            return ChatEffortChoice("high", "high", "hard question (one-off extra effort)")
        return ChatEffortChoice(None, "default", "chat effort set to Standard")
    # auto
    if hard:
        return ChatEffortChoice("high", "high", "hard question")
    if factual:
        return ChatEffortChoice("high", "high", "factual precision")
    if grounded:
        return ChatEffortChoice("high", "high", "grounded in docs/image/research")
    return ChatEffortChoice(None, "default", "standard reasoning")


def route(text: str, *, ui_override: str = "auto", has_image: bool = False,
          has_docs: bool = False, budget_saver: bool = True,
          agent_model: str = "follow", drawing_agent: str = "follow",
          has_diagram: bool = False) -> RouteDecision:
    """Pick a model and detect whether research/visual sub-agents should run.

    Chat tiers are Flash Fast ('fast') and Flash ('balanced'); Sonnet is opt-in
    via an explicit request or mode. Budget saver (default) keeps Flash as the
    workhorse and uses Flash Fast only for tiny chit-chat or explicit
    quick/fast requests. Hard questions stay on Flash with extra reasoning
    guidance (no Pro model).
    """
    original = text.strip()
    override, cleaned = parse_tier_override(original)
    cleaned = cleaned.strip() or original
    research = is_research_request(cleaned)
    visual = is_visual_request(cleaned)
    visual_edit = False
    if not research and has_diagram and is_drawing_edit_request(cleaned):
        visual = True
        visual_edit = True
    factual = looks_factual_question(cleaned) and not visual and not research
    ui = ui_override if ui_override in MODE_OVERRIDES else "auto"

    hard = is_deep_question(cleaned) or bool(_DEEP_RESEARCH_RE.search(cleaned))
    if override == "fast":
        hard = False
        factual = False
    if ui == "fast" and not override:
        hard = False
        factual = False

    if override == "sonnet":
        tier, reason = "sonnet", "Sonnet by request"
    elif override == "fast":
        tier, reason = "fast", "Quick answer by request"
    elif override == "deep":
        tier, reason, hard = ("sonnet" if ui == "sonnet" else "balanced"), "Deep reasoning by request", True
    elif override == "balanced":
        tier, reason = "balanced", "Flash by request"
    elif ui != "auto":
        tier, reason = ui, f"{TIER_MODELS[ui]['label']} selected manually"
    elif research:
        tier = "balanced"
        reason = "Background web research with Flash" if hard else "Background web lookup with Flash"
    else:
        tier, reason, hard = _classify(cleaned, has_image=has_image, has_docs=has_docs,
                                       budget_saver=budget_saver)

    # Sub-agents: research follows the Research setting (or the chat model when
    # set to "follow"); drawings follow the Board drawings setting, where
    # "follow" means the same model as research. An explicit "ask Sonnet" wins
    # for that request.
    if override == "sonnet":
        research_tier = "sonnet"
    elif agent_model == "sonnet":
        research_tier = "sonnet"
    elif agent_model == "flash":
        research_tier = "balanced"
    else:  # follow the chat model (including Flash Fast for quick lookups)
        research_tier = tier

    if override == "sonnet":
        sub_tier = "sonnet"
    elif drawing_agent == "sonnet":
        sub_tier = "sonnet"
    elif drawing_agent == "flash":
        sub_tier = "balanced"
    else:  # same as research
        sub_tier = research_tier if research_tier in ("fast", "balanced", "sonnet") else "balanced"
    if research:
        if research_tier == "sonnet":
            reason = "Background web research with Sonnet"
        elif tier == "fast":
            reason = "Quick background web lookup"
        elif override == "deep":
            reason = "Deep background web research with Flash"
        elif override is None and ui == "auto":
            reason = "Background web research with Flash" if hard else "Background web lookup with Flash"
        elif override is None and ui == "balanced":
            reason = "Background web research with Flash (manual)"
    elif visual:
        reason = reason + " · sketching on board"

    return RouteDecision(
        tier=tier, reason=reason, text=cleaned, original=original,
        research=research, research_tier=research_tier, hard=hard, factual=factual,
        visual=visual, visual_edit=visual_edit, override=override, ui_override=ui, sub_tier=sub_tier,
    )
