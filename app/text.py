"""Text helpers: speakable text clean-up, streaming sentence chunking, language hints."""
from __future__ import annotations

import html
import re

# --------------------------------------------------------------------------- LaTeX / markdown to speech
_GREEK = {
    "alpha": "alpha", "beta": "beta", "gamma": "gamma", "delta": "delta", "epsilon": "epsilon",
    "varepsilon": "epsilon", "zeta": "zeta", "eta": "eta", "theta": "theta", "vartheta": "theta",
    "iota": "iota", "kappa": "kappa", "lambda": "lambda", "mu": "mu", "nu": "nu", "xi": "xi",
    "pi": "pi", "rho": "rho", "sigma": "sigma", "tau": "tau", "upsilon": "upsilon", "phi": "phi",
    "varphi": "phi", "chi": "chi", "psi": "psi", "omega": "omega",
    "Gamma": "gamma", "Delta": "delta", "Theta": "theta", "Lambda": "lambda", "Xi": "xi", "Pi": "pi",
    "Sigma": "sigma", "Phi": "phi", "Psi": "psi", "Omega": "omega",
}
_LATEX_WORDS = {
    "times": "times", "cdot": "times", "div": "divided by", "pm": "plus or minus", "mp": "minus or plus",
    "approx": "approximately", "sim": "approximately", "simeq": "approximately", "neq": "not equal to",
    "ne": "not equal to", "leq": "less than or equal to", "le": "less than or equal to",
    "geq": "greater than or equal to", "ge": "greater than or equal to", "ll": "much less than",
    "gg": "much greater than", "propto": "proportional to", "equiv": "equivalent to",
    "to": "goes to", "rightarrow": "goes to", "leftarrow": "comes from", "Rightarrow": "implies",
    "Leftarrow": "is implied by", "iff": "if and only if", "infty": "infinity", "partial": "partial",
    "nabla": "del", "int": "integral", "iint": "double integral", "iiint": "triple integral",
    "oint": "contour integral", "sum": "sum", "prod": "product", "lim": "limit", "sin": "sine",
    "cos": "cosine", "tan": "tangent", "cot": "cotangent", "sec": "secant", "csc": "cosecant",
    "arcsin": "arc sine", "arccos": "arc cosine", "arctan": "arc tangent", "log": "log", "ln": "natural log",
    "exp": "exponential", "det": "determinant", "deg": "degrees", "circ": "degrees",
    "ldots": "dot dot dot", "dots": "dot dot dot", "cdots": "dot dot dot", "quad": " ", "qquad": " ",
    "left": "", "right": "", "displaystyle": "", "limits": "", "big": "", "Big": "", "bigg": "", "Bigg": "",
    "in": "in", "notin": "not in", "ni": "contains", "subset": "subset of", "subseteq": "subset of or equal to",
    "supset": "superset of", "supseteq": "superset of or equal to", "cup": "union", "cap": "intersection",
    "emptyset": "empty set", "varnothing": "empty set", "forall": "for all", "exists": "there exists",
    "nexists": "there does not exist", "angle": "angle", "perp": "perpendicular to", "parallel": "parallel to",
    "hbar": "h bar", "ell": "ell", "Re": "real part", "Im": "imaginary part", "ast": "asterisk",
    "langle": "", "rangle": "", "mid": "such that", "colon": ":",
}
_SYMBOLS = {
    "×": " times ", "÷": " divided by ", "±": " plus or minus ", "≈": " approximately ",
    "≤": " less than or equal to ", "≥": " greater than or equal to ", "≠": " not equal to ",
    "→": " goes to ", "←": " comes from ", "⇒": " implies ", "∞": " infinity ", "∂": " partial ",
    "∇": " del ", "∫": " integral ", "∑": " sum ", "√": " square root of ", "µ": " micro ",
    "μ": " micro ", "Ω": " ohms ", "°": " degrees ", "−": " minus ", "–": " ", "—": " — ",
    "Δ": " delta ", "θ": " theta ", "λ": " lambda ", "π": " pi ", "α": " alpha ", "β": " beta ",
    "ω": " omega ", "ℏ": " h bar ", "%": " percent ", "&": " and ", "~": " about ",
    "²": " squared ", "³": " cubed ", "·": " times ", "⋅": " times ", "∙": " times ",
    "∝": " proportional to ", "∈": " in ", "∉": " not in ", "∀": " for all ", "∃": " there exists ",
    "…": " dot dot dot ",
}
_URL_RE = re.compile(r"https?://[^\s)\]]+|www\.[^\s)\]]+", re.IGNORECASE)

_UNIT_WORDS = {
    "m": "meters", "km": "kilometers", "cm": "centimeters", "mm": "millimeters", "um": "micrometers",
    "nm": "nanometers", "s": "seconds", "ms": "milliseconds", "min": "minutes", "h": "hours",
    "hr": "hours", "hrs": "hours", "kg": "kilograms", "g": "grams", "mg": "milligrams",
    "rad": "radians", "deg": "degrees", "K": "kelvin", "N": "newtons", "J": "joules", "W": "watts",
    "V": "volts", "A": "amperes", "Hz": "hertz", "kHz": "kilohertz", "MHz": "megahertz",
    "GHz": "gigahertz", "Pa": "pascals", "L": "liters", "mL": "milliliters", "mol": "moles",
}
_UNIT_EXP = {"2": " squared", "3": " cubed", "²": " squared", "³": " cubed"}
_UNIT_SLASH_RE = re.compile(
    r"(?<![A-Za-z])([A-Za-z]+)\s*/\s*([A-Za-z]+)(?:\s*\^\s*\{?\s*([23])\s*\}?|([²³]))?(?![A-Za-z0-9])"
)
_UNIT_POW_RE = re.compile(
    r"(?<![A-Za-z])(km|cm|mm|kg|mg|ms|Hz|kHz|MHz|GHz|mol)\s*(?:\^\s*\{?\s*([23])\s*\}?|([²³]))(?![A-Za-z])"
)
_SUPERSCRIPT_DIGIT = {"²": "2", "³": "3"}


def _units_to_speech(s: str) -> str:
    """Read common physics/math units aloud: m/s^2 -> meters per second squared."""
    def slash(m: re.Match[str]) -> str:
        num, den = m.group(1), m.group(2)
        if num not in _UNIT_WORDS or den not in _UNIT_WORDS:
            return m.group(0)
        nt = _UNIT_WORDS[num] if num != "m" else "meters"
        singular = (_UNIT_WORDS[den] if den != "m" else "meters")
        singular = singular[:-1] if singular.endswith("s") else singular
        exp = m.group(3) or _SUPERSCRIPT_DIGIT.get(m.group(4) or "", "")
        if exp == "2":
            return f" {nt} per {singular} squared "
        if exp == "3":
            return f" {nt} per cubic {singular} "
        return f" {nt} per {singular} "

    def power(m: re.Match[str]) -> str:
        unit = m.group(1)
        exp = m.group(2) or _SUPERSCRIPT_DIGIT.get(m.group(3) or "", "")
        words = _UNIT_WORDS.get(unit, unit)
        return f" {words}{_UNIT_EXP.get(exp, '')} "

    s = _UNIT_SLASH_RE.sub(slash, s)
    s = _UNIT_POW_RE.sub(power, s)
    return s


def _matrix_to_speech(s: str) -> str:
    """Turn pmatrix/bmatrix/matrix environments into a spoken row/column listing."""
    env_re = re.compile(
        r"\\begin\{(pmatrix|bmatrix|Bmatrix|vmatrix|Vmatrix|matrix|smallmatrix)\}(.*?)\\end\{\1\}",
        re.DOTALL,
    )

    def repl(m: re.Match[str]) -> str:
        body = m.group(2).strip()
        rows = [r.strip() for r in re.split(r"\\\\", body) if r.strip()]
        spoken_rows = []
        for row in rows:
            cells = [c.strip() for c in row.split("&")]
            spoken_rows.append(", ".join(c for c in cells if c))
        if not spoken_rows:
            return " "
        if len(spoken_rows) == 1:
            return f" matrix row {spoken_rows[0]} "
        joiner = "; row "
        return f" {len(spoken_rows)} by {max(len(r.split('&')) for r in rows)} matrix: row {joiner.join(spoken_rows)} "

    return env_re.sub(repl, s)


_BIG_OPS = {
    "int": "integral", "iint": "double integral", "iiint": "triple integral", "oint": "contour integral",
    "sum": "sum", "prod": "product",
}
_BIG_OP_RE = re.compile(
    r"\\(int|iint|iiint|oint|sum|prod)\s*_\s*(\{[^{}]*\}|[A-Za-z0-9])\s*\^\s*"
    r"(\{[^{}]*\}|\\[A-Za-z]+|[A-Za-z0-9+\-]+)"
)


def _bounds_text(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("{") and raw.endswith("}"):
        raw = raw[1:-1].strip()
    return raw


def _big_ops_to_speech(s: str) -> str:
    def repl(m: re.Match[str]) -> str:
        op, lo, hi = m.group(1), _bounds_text(m.group(2)), _bounds_text(m.group(3))
        return f" {_BIG_OPS[op]} from {lo} to {hi} "

    for _ in range(3):
        s2 = _BIG_OP_RE.sub(repl, s)
        if s2 == s:
            break
        s = s2
    return s


def _replace_braced(s: str, command: str, joiner: str = " ") -> str:
    """Replace \\command{...}{...} forms with simple brace-content joins."""
    pat = re.compile(re.escape(command) + r"\s*\{([^{}]*)\}\s*\{([^{}]*)\}")
    for _ in range(3):
        s2 = pat.sub(lambda m: f" {m.group(1).strip()} {joiner} {m.group(2).strip()} ", s)
        if s2 == s:
            break
        s = s2
    return s


def _unwrap_braced(s: str, command: str) -> str:
    pat = re.compile(re.escape(command) + r"\s*\{([^{}]*)\}")
    for _ in range(3):
        s2 = pat.sub(lambda m: f" {m.group(1)} ", s)
        if s2 == s:
            break
        s = s2
    return s


def for_speech(text: str) -> str:
    """Turn an answer (possibly with markdown/LaTeX) into natural spoken text."""
    if not text:
        return ""
    s = html.unescape(text)

    # matrices / vectors are read row by row before generic environments go away
    s = _matrix_to_speech(s)
    # LaTeX environments (aligned, cases...) -> plain running math
    s = re.sub(r"\\begin\{[^}]*\}", " ", s)
    s = re.sub(r"\\end\{[^}]*\}", " ", s)
    s = s.replace("\\\\", ". ")          # row breaks inside aligned/cases
    s = re.sub(r"&(?=\s*[=<>])", " ", s)  # alignment tabs next to relations

    # code fences and inline code: keep the contents, drop the markers
    s = re.sub(r"```[A-Za-z0-9_+-]*\n?(.*?)```", r" \1 ", s, flags=re.DOTALL)
    s = s.replace("`", "")

    # links / images
    s = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r" \1 ", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = _URL_RE.sub(" a link ", s)

    # LaTeX math delimiters
    s = s.replace("$$", " ").replace("$", " ")
    s = re.sub(r"\\[()\[\]]", " ", s)
    s = s.replace("\\{", "{").replace("\\}", "}")
    # primes: f'(x) -> "f prime (x)"; done before subs/superscripts split the base
    s = re.sub(r"(?<![A-Za-z])([A-Za-z0-9](?:_\{[^{}]*\}|_[A-Za-z0-9])?)(''|')(?=[\s,.;:!?()\[\]{}^_]|$|\\|[0-9])",
               lambda m: f" {m.group(1)} {'double prime' if len(m.group(2)) == 2 else 'prime'} ", s)
    # common units, micro prefixes and temperature before generic symbol handling
    s = _units_to_speech(s)
    s = re.sub(r"([µμ])\s*(s|m|g|A|V|F|H|L)\b", lambda m: " micro" + {"s": "second", "m": "meter", "g": "gram",
               "A": "ampere", "V": "volt", "F": "farad", "H": "henry", "L": "liter"}[m.group(2)] + "s ", s)
    s = re.sub(r"\\(?:mu|micro)\s*\\text\s*\{\s*(s|m|g|A|V|F|H|L)\s*\}",
               lambda m: " micro" + {"s": "second", "m": "meter", "g": "gram", "A": "ampere", "V": "volt",
                                     "F": "farad", "H": "henry", "L": "liter"}[m.group(1)] + "s ", s)
    s = s.replace("°C", " degrees Celsius ").replace("°F", " degrees Fahrenheit ")

    # fractions, roots, text wrappers
    for _ in range(4):
        s2 = re.sub(r"\\(?:d|t|c)?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", lambda m: f" {m.group(1)} over {m.group(2)} ", s)
        s2 = re.sub(r"\\sqrt\s*\{([^{}]*)\}", lambda m: f" square root of {m.group(1)} ", s2)
        if s2 == s:
            break
        s = s2
    for cmd in (r"\text", r"\mathrm", r"\mathbf", r"\mathit", r"\operatorname", r"\textbf",
                r"\mathbb", r"\mathcal", r"\mathfrak", r"\mathsf", r"\mathscr", r"\bm", r"\underline"):
        s = _unwrap_braced(s, cmd)
    # accents and vector markers keep their meaning: \vec{v} -> "v vector"
    def _accent(m: re.Match[str]) -> str:
        base, kind = m.group(2).strip(), m.group(1)
        suffix = {"hat": "hat", "widehat": "hat", "tilde": "tilde", "widetilde": "tilde",
                  "vec": "vector", "bar": "bar", "overline": "bar", "dot": "dot", "ddot": "double dot"}[kind]
        return f" {base} {suffix} "
    s = re.sub(r"\\(hat|widehat|tilde|widetilde|vec|bar|overline|dot|ddot)\s*\{([^{}]*)\}", _accent, s)
    s = re.sub(r"\\sqrt\s*([A-Za-z0-9])", r" square root of \1", s)
    s = re.sub(r"\\(?:d|t|c)?frac\s*([A-Za-z0-9])\s*([A-Za-z0-9])", r" \1 over \2 ", s)

    # big operators with bounds: \int_0^\infty -> "integral from 0 to infinity"
    s = _big_ops_to_speech(s)

    # superscripts / subscripts
    s = re.sub(r"\^\s*\{\s*\\(?:circ|degree)\s*\}", " degrees ", s)
    s = re.sub(r"\^\s*\\(?:circ|degree)", " degrees ", s)

    def _sup(m: re.Match[str]) -> str:
        e = m.group(1).strip()
        if e in ("2", "{2}"):
            return " squared "
        if e in ("3", "{3}"):
            return " cubed "
        if e in ("\\circ", "°", "{°}"):
            return " degrees "
        if e.startswith("-") or e.startswith("−"):
            e = "minus " + e[1:].strip()
        if e.startswith("\\"):
            e = e[1:]
        if e in ("-1", "minus 1"):
            return " to the minus one "
        return f" to the {e} "

    s = re.sub(r"\^\s*\{([^{}]*)\}", _sup, s)
    s = re.sub(r"\^\s*(\\(?:[A-Za-z]+)|[A-Za-z0-9+\-])", _sup, s)
    s = re.sub(r"_\s*\{([^{}]*)\}", lambda m: f" sub {m.group(1).strip()} ", s)
    s = re.sub(r"_([A-Za-z0-9])", r" sub \1 ", s)


    # LaTeX commands: greek names and operators, then strip any remaining commands
    def _cmd(m: re.Match[str]) -> str:
        name = m.group(1)
        if name in _GREEK:
            return f" {_GREEK[name]} "
        if name in _LATEX_WORDS:
            w = _LATEX_WORDS[name]
            return f" {w} " if w else " "
        return " "

    s = re.sub(r"\\([A-Za-z]+)", _cmd, s)
    s = re.sub(r"\\[,;:! ]", " ", s)
    s = s.replace("{", " ").replace("}", " ")

    # markdown decoration
    s = re.sub(r"(?m)^\s{0,3}(?:#{1,6}|>+|[-*+•])\s+", " ", s)
    s = re.sub(r"(?m)^\s*\|.*\|\s*$", lambda m: " " + m.group(0).replace("|", ", ") + " ", s)
    s = s.replace("**", " ").replace("__", " ").replace("~~", " ").replace("*", " ")
    s = s.replace("|", ", ")
    s = re.sub(r"`+", "", s)
    s = re.sub(r"\s*\[\d+(?:\s*,\s*\d+)*\]", "", s)  # citation markers like [1], [2, 3]

    # spoken symbols
    s = s.replace("kΩ", " kilo ohms ").replace("MΩ", " mega ohms ")
    for k, v in _SYMBOLS.items():
        s = s.replace(k, v)
    s = re.sub(r"\bdegrees\s+C\b", "degrees Celsius", s)
    s = re.sub(r"\bdegrees\s+F\b", "degrees Fahrenheit", s)
    s = s.replace("E = mc^2", "E equals m c squared")
    s = re.sub(r"\s*=\s*", " equals ", s)
    s = re.sub(r"\s+\+\s+", " plus ", s)
    # minus sign between tokens (keep hyphenated words like well-known)
    s = re.sub(r"(?<=[A-Za-z0-9)\] ])\s+-\s+(?=[A-Za-z0-9(])", " minus ", s)
    # inequalities and scientific notation
    s = re.sub(r"\s*(<=|≤)\s*", " less than or equal to ", s)
    s = re.sub(r"\s*(>=|≥)\s*", " greater than or equal to ", s)
    s = re.sub(r"(?<!<)<(?!<)\s*", " less than ", s)
    s = re.sub(r"(?<!-)(?<!>)>(?!>)\s*", " greater than ", s)
    s = re.sub(r"\b(\d+(?:\.\d+)?)[eE]([-+]?\d+)\b",
               lambda m: f" {m.group(1)} times 10 to the {'minus ' if m.group(2).startswith('-') else ''}{m.group(2).lstrip('+-')} ", s)

    # common abbreviations that sound better expanded
    s = re.sub(r"\be\.g\.?,?", "for example,", s, flags=re.IGNORECASE)
    s = re.sub(r"\bi\.e\.?,?", "that is,", s, flags=re.IGNORECASE)
    s = re.sub(r"\betc\.?", "and so on", s, flags=re.IGNORECASE)
    s = re.sub(r"\bvs\.?", "versus", s, flags=re.IGNORECASE)
    s = re.sub(r"\bw\.r\.t\.", "with respect to", s, flags=re.IGNORECASE)
    s = re.sub(r"\bapprox\.", "approximately", s, flags=re.IGNORECASE)
    s = re.sub(r"\bfigs?\.", lambda m: "figures" if m.group(0).lower().startswith("figs") else "figure", s, flags=re.IGNORECASE)
    s = re.sub(r"\beqs?\.", lambda m: "equations" if m.group(0).lower().startswith("eqs") else "equation", s, flags=re.IGNORECASE)

    # stray symbols
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", s)
    s = re.sub(r"\s+([,.;:!?)\]])", r"\1", s)
    s = re.sub(r"([(\[])\s+", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = s.strip(" -:;")
    return s


# --------------------------------------------------------------------------- streaming sentence chunker
_ABBREV = {
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc", "e.g", "i.e", "fig", "figs",
    "eq", "eqs", "no", "nos", "approx", "al", "cf", "vol", "ch", "sec", "pp", "p", "inc", "ltd",
    "co", "u.s", "u.k", "a.m", "p.m", "dept", "est", "min", "max", "ref", "refs", "ca", "ed", "eds",
}


class SpeechChunker:
    """Splits streamed model text into speakable sentence-sized chunks."""

    def __init__(self, max_chars: int = 260, soft_chars: int = 210) -> None:
        self.buf = ""
        self.max_chars = max_chars
        self.soft_chars = soft_chars
        self._first_emitted = False

    def _first_clause_cut(self) -> int | None:
        """Cut a long first sentence at a clause boundary so audio starts sooner."""
        if self._first_emitted:
            return None
        s = self.buf
        if len(s) < 48:
            return None
        # never cut inside inline/display math
        for m in re.finditer(r"(?m)[,;:](?:\s|$)| — ", s):
            cut = m.end()
            if cut < 40 or cut >= len(s):
                continue
            if s[:cut].count("$") % 2:
                continue
            if self._boundary(s[:cut]) is not None:
                continue
            return cut
        return None

    @staticmethod
    def _boundary(s: str) -> int | None:
        i, n = 0, len(s)
        while i < n:
            ch = s[i]
            if ch == "\n":
                if s[:i].strip():
                    return i
                i += 1
                continue
            if ch in ".?!…":
                # decimal number like 3.14 or abbreviation like e.g. / Dr.
                if ch == "." and i > 0 and i + 1 < n and s[i - 1].isdigit() and s[i + 1].isdigit():
                    i += 1
                    continue
                if ch == ".":
                    m = re.search(r"([A-Za-z][A-Za-z.]*)$", s[:i])
                    if m:
                        word = m.group(1).lower().rstrip(".")
                        if word in _ABBREV or len(word) == 1 and word.isalpha():
                            i += 1
                            continue
                j = i + 1
                while j < n and s[j] in "\"'”’)]}":
                    j += 1
                # ellipsis: need the last dot before whitespace/end
                if ch == "." and i + 1 < n and s[i + 1] == ".":
                    i += 1
                    continue
                if j >= n or s[j].isspace():
                    return j
            i += 1
        return None

    def feed(self, delta: str) -> list[str]:
        self.buf += delta
        out: list[str] = []
        while True:
            b = self._boundary(self.buf)
            if b is None:
                break
            raw, self.buf = self.buf[:b], self.buf[b:].lstrip()
            cleaned = for_speech(raw)
            if cleaned and re.search(r"[A-Za-z0-9]", cleaned):
                out.append(cleaned)
                self._first_emitted = True
        if not out:
            cut = self._first_clause_cut()
            if cut is not None:
                raw, self.buf = self.buf[:cut].rstrip(), self.buf[cut:].lstrip()
                cleaned = for_speech(raw)
                if cleaned and re.search(r"[A-Za-z0-9]", cleaned):
                    out.append(cleaned)
                    self._first_emitted = True
        # very long run-on without punctuation: cut at a natural pause
        while len(self.buf) > self.max_chars:
            window = self.buf[: self.soft_chars + 20]
            cut = max(window.rfind(", "), window.rfind("; "), window.rfind(" — "), window.rfind(" - "))
            if cut < 60:
                cut = window.rfind(" ")
            if cut < 40:
                cut = self.soft_chars
            raw, self.buf = self.buf[: cut + 1], self.buf[cut + 1:].lstrip()
            cleaned = for_speech(raw)
            if cleaned and re.search(r"[A-Za-z0-9]", cleaned):
                out.append(cleaned)
                self._first_emitted = True
        return out

    def flush(self) -> list[str]:
        raw = self.buf
        self.buf = ""
        cleaned = for_speech(raw)
        if cleaned and re.search(r"[A-Za-z0-9]", cleaned):
            return [cleaned]
        return []


# --------------------------------------------------------------------------- drawing-in-progress guard
DRAWING_PENDING_LINE = "I'm still drawing it — I'll tell you when it's on the board."

_CLAIM_RE = re.compile(
    r"(?:\byou\s+should\s+see\b"
    r"|\byou(?:'ll|\s+will)\s+see\b[^.!?\n]{0,70}\b(?:board|drawing|sketch|diagram|figure|picture|image|card|screen|page)\b"
    r"|\byou\s+can\s+see\b[^.!?\n]{0,70}\b(?:on\s+the\s+(?:study\s+)?board|drawing|sketch|diagram|figure|picture|image|card)\b"
    r"|\b(?:it|that|this)(?:'s|\s+is)\s+(?:now\s+)?(?:up\s+)?on\s+(?:the\s+)?(?:study\s+)?board\b"
    r"|\bI(?:'ve|\s+have|\s+just)?\s+(?:drawn|sketched)\b"
    r"|\bI(?:'ve|\s+have|\s+just)?\s+(?:put|placed|added)\b[^.!?\n]{0,50}\b(?:on|onto|to)\s+the\s+(?:study\s+)?board\b"
    r"|\bthe\s+(?:study\s+)?board\s+(?:now\s+)?(?:shows|has|contains)\b"
    r"|\bshows?\b[^.!?\n]{0,40}\bon\s+the\s+(?:study\s+)?board\b"
    r"|\b(?:is|are)\s+(?:now\s+)?(?:up\s+)?on\s+the\s+(?:study\s+)?board\b"
    r"|\b(?:look|take\s+a\s+look|have\s+a\s+look)\s+at\s+the\s+(?:study\s+)?board\b)",
    re.IGNORECASE,
)


class DrawingClaimGuard:
    """Rewrites claims that a still-drawing board page is already visible.

    Used while a drawing job is running so the tutor says she is still drawing
    instead of telling the user to look at a drawing that has not landed yet.
    """

    _BOUNDARY = re.compile(r"[.!?…]+[\"'”’)\]}]*\s+|\n+")

    def __init__(self) -> None:
        self._buf = ""
        self._rewrote = False

    def _clean(self, sentence: str) -> str:
        if not _CLAIM_RE.search(sentence):
            return sentence
        if self._rewrote:
            return "\n" if "\n" in sentence else ""
        self._rewrote = True
        if sentence.endswith("\n"):
            return DRAWING_PENDING_LINE + "\n"
        return DRAWING_PENDING_LINE + " "

    def feed(self, delta: str) -> str:
        if not delta:
            return ""
        self._buf += delta
        out: list[str] = []
        while True:
            m = self._BOUNDARY.search(self._buf)
            if m is None:
                if len(self._buf) >= 300:
                    cut = self._buf.rfind(" ", 120, 280)
                    cut = cut if cut > 0 else 280
                    out.append(self._clean(self._buf[:cut] + " "))
                    self._buf = self._buf[cut:]
                    continue
                break
            out.append(self._clean(self._buf[: m.end()]))
            self._buf = self._buf[m.end():]
        return "".join(out)

    def flush(self) -> str:
        rest = self._buf
        self._buf = ""
        return self._clean(rest) if rest else ""


# --------------------------------------------------------------------------- language hint for TTS voice
_SUPPORTED_AUTO_LANGS = {"es", "fr", "it", "pt", "hi"}


def detect_speech_language(text: str) -> str | None:
    """Return es/fr/it/pt/hi when the text clearly is that language, else None.

    Used only to pick a matching Kokoro voice for whole non-English answers.
    """
    words = re.findall(r"[^\W\d_]+", text, flags=re.UNICODE)
    if len(words) < 6:
        return None
    try:
        from langdetect import DetectorFactory, detect_langs
        DetectorFactory.seed = 0
        langs = detect_langs(" ".join(words)[:800])
    except Exception:
        return None
    if not langs:
        return None
    top = langs[0]
    if top.lang in _SUPPORTED_AUTO_LANGS and top.prob >= 0.85:
        return top.lang
    return None


def snippet(text: str, limit: int = 80) -> str:
    t = " ".join(text.split())
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"
