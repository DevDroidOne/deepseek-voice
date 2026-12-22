from app.text import SpeechChunker, detect_speech_language, for_speech


def test_for_speech_removes_markdown_and_urls():
    s = "**Bold** and `code` and [a link](https://example.com/x) and https://foo.bar/y"
    out = for_speech(s)
    assert "*" not in out and "`" not in out and "http" not in out
    assert "Bold" in out and "code" in out and "a link" in out


def test_for_speech_speaks_latex():
    assert for_speech(r"$K = \frac{1}{2} m v^2$") == "K equals 1 over 2 m v squared"
    out = for_speech(r"$30^\circ$ and $\pi r^2$ and $\sqrt{x}$")
    assert "30 degrees" in out
    assert "pi r squared" in out
    assert "square root of x" in out
    assert "\\" not in out and "^" not in out


def test_for_speech_expands_abbreviations_and_symbols():
    out = for_speech("e.g. 2×3 is 6, etc.")
    assert "for example" in out and "times" in out and "and so on" in out
    out2 = for_speech("a ≥ b and x ≠ y → z")
    assert "greater than or equal to" in out2
    assert "not equal to" in out2
    assert "goes to" in out2


def test_chunker_splits_sentences_and_protects_abbreviations():
    c = SpeechChunker()
    out = []
    for piece in ["Kinetic energy is ", "one half m v squared. ", "Dr. Smith ", "agrees, e.g. ", "that 2.5 squared is 6.25! ", "Right?"]:
        out.extend(c.feed(piece))
    out.extend(c.flush())
    assert out == [
        "Kinetic energy is one half m v squared.",
        "Dr. Smith agrees, for example, that 2.5 squared is 6.25!",
        "Right?",
    ]


def test_chunker_handles_long_unpunctuated_text():
    c = SpeechChunker(max_chars=120, soft_chars=90)
    text = ("word " * 80).strip()
    out = c.feed(text) + c.flush()
    assert len(out) >= 3
    assert all(len(x) <= 160 for x in out)
    assert " ".join(out).split() == text.split()


def test_chunker_newlines_and_degree_symbol():
    c = SpeechChunker()
    out = c.feed("First line\nSecond line with 45° angle.\n") + c.flush()
    assert out == ["First line", "Second line with 45 degrees angle."]


def test_for_speech_aligned_equations():
    raw = (r"$$\begin{aligned} m_1 v_1 + m_2 v_2 &= m_1 v_1' + m_2 v_2' \\ "
           r"\tfrac{1}{2} m_1 v_1^2 + \tfrac{1}{2} m_2 v_2^2 &= \tfrac{1}{2} m_1 v_1'^2 + \tfrac{1}{2} m_2 v_2'^2 \end{aligned}$$")
    out = for_speech(raw)
    assert "begin" not in out and "aligned" not in out
    assert "&" not in out and "\\" not in out and "tfrac" not in out
    assert out.count("over 2") >= 4
    assert "equals" in out and "squared" in out


def test_chunker_reads_display_math_across_newlines():
    c = SpeechChunker()
    raw = ("Sure. Kinetic energy is\n\n$$K = \\frac{1}{2} m v^2$$\n\n"
           "where $m$ is mass and $v$ is speed.")
    chunks = c.feed(raw) + c.flush()
    joined = " ".join(chunks)
    assert "K equals 1 over 2 m v squared" in joined
    assert "$" not in joined and "\\frac" not in joined
    assert "where m is mass and v is speed." in joined


def test_for_speech_units_matrices_primes_and_math_commands():
    assert for_speech("Acceleration is 9.8 m/s^2.") == "Acceleration is 9.8 meters per second squared."
    assert for_speech("Acceleration is 9.8 m/s².") == "Acceleration is 9.8 meters per second squared."
    assert for_speech(r"$m/s^2$") == "meters per second squared"
    assert for_speech("The area is 5 km^2.") == "The area is 5 kilometers squared."
    assert for_speech("The volume is 3 cm^3 and 4 cm³.") == "The volume is 3 centimeters cubed and 4 centimeters cubed."
    assert for_speech("The rate is 2 kHz^2.") == "The rate is 2 kilohertz squared."
    assert for_speech("km/h and kg/m^3") == "kilometers per hour and kilograms per cubic meter"
    assert for_speech("25°C and 77°F") == "25 degrees Celsius and 77 degrees Fahrenheit"
    assert for_speech(r"$\begin{bmatrix} 1 & 0 \\ 0 & 1 \end{bmatrix}$") == "2 by 2 matrix: row 1, 0; row 0, 1"
    assert for_speech("$f'(x) = 2x$") == "f prime (x) equals 2x"
    assert for_speech(r"$\vec{v}$ and $\hat{x}$") == "v vector and x hat"
    assert for_speech(r"$\int_0^\infty e^{-x} dx$") == "integral from 0 to infinity e to the minus x dx"
    assert for_speech(r"$\sum_{i=1}^{n} x_i$") == "sum from i equals 1 to n x sub i"
    assert for_speech(r"$10^{-3}$ and $x \in \mathbb{R}$") == "10 to the minus 3 and x in R"
    assert for_speech("$x<0$ and $x>0$") == "x less than 0 and x greater than 0"
    assert for_speech(r"10\,\mu\text{s} and 3.5e-4") == "10 microseconds and 3.5 times 10 to the minus 4"
    assert for_speech("$O(n^2)$") == "O(n squared)"


def test_chunker_first_chunk_breaks_at_clause_for_early_audio():
    c = SpeechChunker()
    text = "Kinetic energy is one half m v squared, where m is mass and v is speed, and it is always positive."
    out = []
    for word in text.split(" "):
        out.extend(c.feed(word + " "))
    out.extend(c.flush())
    assert out[0] == "Kinetic energy is one half m v squared,"
    assert " ".join(out) == text


def test_health_check_misc():
    assert for_speech("") == ""
    assert for_speech("Plain prose, no math.") == "Plain prose, no math."


def test_language_detection_helpers():
    assert detect_speech_language("Hola, ¿cómo estás?") is None  # too short
    assert detect_speech_language("La energía cinética es un medio de la masa por la velocidad al cuadrado y se mide en julios.") == "es"
    assert detect_speech_language("L'énergie cinétique est égale à un demi fois la masse fois la vitesse au carré.") == "fr"
    assert detect_speech_language("Kinetic energy equals one half mass times speed squared in classical mechanics.") is None
    assert detect_speech_language("गतिज ऊर्जा आधा गुणा द्रव्यमान गुणा वेग का वर्ग होती है और इसे जूल में मापा जाता है।") == "hi"
