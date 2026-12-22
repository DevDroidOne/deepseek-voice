"""PySide6 desktop UI: voice companion panel + Study Board web view + settings + hotkeys."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from html import escape as html_escape
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import (
    QByteArray, QCoreApplication, QEvent, QObject, QPoint, QRectF, QSize, Qt, QTimer, QUrl, Signal, Slot,
)
from PySide6.QtGui import (
    QBrush, QColor, QCursor, QFont, QFontDatabase, QGuiApplication, QIcon, QImage, QLinearGradient,
    QPainter, QPainterPath, QPen, QPixmap, QRadialGradient, QTextDocument,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QMainWindow, QPushButton, QScrollArea, QSizePolicy, QSlider, QSpacerItem,
    QTextBrowser, QVBoxLayout, QWidget,
)

from . import __version__
from .assistant import Assistant
from .capture import CaptureError, capture_path
from .config import (
    DIST_BOARD_DIR, ROOT, Settings, VOICE_GROUPS, VOICE_LABELS, save_settings,
)
from .events import EventBus
from .text import snippet

log = logging.getLogger("dsv.ui")

SUPPORTED_DOC_FILTER = "Study material (*.pdf *.txt *.md *.markdown *.tex *.rst *.org)"

# --------------------------------------------------------------------------- colours / QSS
C_BG = "#0f1420"
C_PANEL = "#131a2a"
C_PANEL_2 = "#0b101b"
C_LINE = "#1f2940"
C_TEXT = "#e9eefb"
C_MUTED = "#8d9ab8"
C_ACCENT = "#7d9cff"

ROOT_QSS = """
QFrame#root {
    background-color: #101522;
    border: 1px solid rgba(255, 255, 255, 0.10);
    border-radius: 22px;
}
QLabel { color: #e7ecf9; background: transparent; }
"""
TITLE_BTN_QSS = """
QPushButton {
    background: transparent; color: #9aa7c4; border: none; border-radius: 7px;
    padding: 3px 6px; font-size: 11px; font-weight: 600;
}
QPushButton:hover { background: #1b2438; color: #f0f4ff; }
QPushButton:pressed { background: #121a2b; }
QPushButton:checked { background: #263a6b; color: #dfe8ff; }
QPushButton:disabled { color: #4e5973; }
"""
ACTION_BTN_QSS = """
QPushButton {
    background: #172033; color: #d8e1f5; border: 1px solid #26314a;
    border-radius: 10px; padding: 6px 6px; font-size: 11px; font-weight: 600;
}
QPushButton:hover { background: #1f2b43; border-color: #34446a; color: #ffffff; }
QPushButton:pressed { background: #11192a; }
QPushButton:disabled { color: #556079; background: #121928; border-color: #1c2538; }
"""
MUTE_BTN_QSS = """
QPushButton {
    background: #1a2a3d; color: #bfe8ff; border: 1px solid #2b4c68;
    border-radius: 10px; padding: 6px 6px; font-size: 11px; font-weight: 600;
}
QPushButton:hover { background: #21364e; border-color: #3b6a8f; color: #ffffff; }
QPushButton:pressed { background: #132131; }
QPushButton:disabled { color: #56637d; background: #121a29; border-color: #1d2639; }
"""
MUTE_BTN_MUTED_QSS = """
QPushButton {
    background: #3a2027; color: #ffc7cf; border: 1px solid #6d3340;
    border-radius: 10px; padding: 6px 6px; font-size: 11px; font-weight: 600;
}
QPushButton:hover { background: #4a2831; border-color: #925064; color: #ffffff; }
QPushButton:disabled { color: #56637d; background: #121a29; border-color: #1d2639; }
"""
MODE_SEG_QSS = """
QFrame#seg { background: #0b101b; border: 1px solid #1d2639; border-radius: 12px; }
QPushButton#modeBtn {
    background: transparent; color: #8996b4; border: none; border-radius: 9px;
    padding: 6px 8px; font-size: 11.5px; font-weight: 600;
}
QPushButton#modeBtn:hover { color: #e8edf9; }
QPushButton#modeBtn:checked { background: #2d3f6f; color: #ffffff; }
QPushButton#modeBtn:disabled { color: #4d5873; }
"""
INPUT_QSS = """
QLineEdit {
    background: #0b101b; color: #e8edf9; border: 1px solid #222d45;
    border-radius: 10px; padding: 7px 11px; font-size: 12px;
    selection-background-color: #38518f;
}
QLineEdit:focus { border-color: #4f6db5; }
QLineEdit:disabled { color: #5b6680; border-color: #192132; }
"""
SCROLL_QSS = """
QScrollArea { background: transparent; border: none; }
QScrollBar:vertical { width: 7px; background: transparent; margin: 2px; }
QScrollBar::handle:vertical { background: #2a3550; border-radius: 3px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: #3b4a70; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
"""
DIALOG_QSS = """
QDialog { background: #101522; }
QLabel { color: #dbe3f4; font-size: 12px; }
QLabel#sectionTitle { color: #8fa2cc; font-size: 10.5px; font-weight: 700; }
QLabel#note { color: #8d9ab8; font-size: 11px; }
QComboBox, QLineEdit {
    background: #0b101b; color: #e8edf9; border: 1px solid #26314a; border-radius: 8px;
    padding: 6px 9px; font-size: 12px; min-height: 18px;
}
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView {
    background: #121a2b; color: #e8edf9; border: 1px solid #2a3650;
    selection-background-color: #2d3f6f; selection-color: #ffffff; outline: 0;
}
QPushButton {
    background: #1a2438; color: #e1e8f7; border: 1px solid #2a3650; border-radius: 9px;
    padding: 7px 12px; font-size: 12px; font-weight: 600;
}
QPushButton:hover { background: #24314b; border-color: #3c4d75; }
QPushButton:checked { background: #2d3f6f; border-color: #4c66a8; color: #ffffff; }
QCheckBox { color: #d5deef; font-size: 12px; spacing: 8px; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 4px; border: 1px solid #39486a; background: #0b101b; }
QCheckBox::indicator:checked { background: #6f8fe8; border-color: #8fa9f2; }
QSlider::groove:horizontal { height: 4px; background: #24304a; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #6f8fe8; border-radius: 2px; }
QSlider::handle:horizontal { background: #e8edf9; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }
"""


def _repolish(widget: QWidget) -> None:
    try:
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()
    except Exception:
        pass


class WrapLabel(QLabel):
    """Word-wrapped label whose height follows its real width (no clipped notes)."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setWordWrap(True)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Minimum)
        self._last_w = -1

    def _fit_height(self) -> None:
        w = self.width()
        if w <= 0 or w == self._last_w:
            return
        self._last_w = w
        try:
            h = int(self.heightForWidth(w))
        except Exception:
            return
        if h > 0 and abs(self.minimumHeight() - h) > 1:
            self.setMinimumHeight(h)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit_height()

    def setText(self, text: str) -> None:  # noqa: N802
        super().setText(text)
        self._last_w = -1
        self._fit_height()


# =========================================================================== AssistantBridge
class AssistantBridge(QObject):
    event = Signal(str, object)

    def dispatch(self, kind: str, payload: dict[str, Any]) -> None:
        self.event.emit(kind, payload)


# =========================================================================== StatusOrb
class StatusOrb(QWidget):
    def __init__(self, size: int = 58, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._phase = "starting"
        self._muted = False
        self._t = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(40)

    def set_state(self, phase: str, muted: bool) -> None:
        if phase != self._phase or muted != self._muted:
            self._phase, self._muted = phase, muted
            self.update()

    def _tick(self) -> None:
        if self._phase in ("listening", "thinking", "speaking", "starting"):
            self._t += 0.05
            self.update()

    def _color(self) -> QColor:
        if self._muted or self._phase in ("error", "stopped", "muted"):
            return QColor("#7a869d")
        if self._phase == "thinking":
            return QColor("#f0b15a")
        if self._phase == "speaking":
            return QColor("#9c8dff")
        if self._phase == "listening":
            return QColor("#57d4d0")
        return QColor("#6f7b95")

    def paintEvent(self, event: QEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w = self.width()
        h = self.height()
        cx, cy = w / 2.0, h / 2.0
        r = min(w, h) / 2.0
        col = self._color()
        t = self._t

        # soft glow
        glow = QRadialGradient(cx, cy, r)
        gc = QColor(col)
        gc.setAlpha(72 if self._phase in ("listening", "speaking", "thinking") and not self._muted else 34)
        glow.setColorAt(0.45, gc)
        gc2 = QColor(col)
        gc2.setAlpha(0)
        glow.setColorAt(1.0, gc2)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(glow))
        p.drawEllipse(QRectF(cx - r, cy - r, 2 * r, 2 * r))

        # outer ring
        if self._phase in ("listening", "thinking", "speaking") and not self._muted:
            ring_pen = QPen(QColor(col.red(), col.green(), col.blue(), 165), 2.2)
            ring_pen.setCapStyle(Qt.RoundCap)
            p.setPen(ring_pen)
            p.setBrush(Qt.NoBrush)
            rect = QRectF(cx - r + 4, cy - r + 4, 2 * r - 8, 2 * r - 8)
            if self._phase == "speaking":
                p.drawArc(rect, int(-t * 210 * 16), 250 * 16)
                p.drawArc(rect.adjusted(4, 4, -4, -4), int(t * 160 * 16), 170 * 16)
            elif self._phase == "thinking":
                p.drawArc(rect, int(t * 300 * 16), 95 * 16)
                p.drawArc(rect, int(t * 300 * 16) + 180 * 16, 95 * 16)
            else:
                cc = QColor(col.red(), col.green(), col.blue(), 55)
                p.setPen(QPen(cc, 1.6))
                p.drawEllipse(rect)
                p.setPen(ring_pen)
                p.drawArc(rect, int(-t * 140 * 16), 105 * 16)
                p.drawArc(rect, int(-t * 140 * 16) + 180 * 16, 60 * 16)
        else:
            pen = QPen(QColor(col.red(), col.green(), col.blue(), 80), 1.5)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QRectF(cx - r + 5, cy - r + 5, 2 * r - 10, 2 * r - 10))

        # core ball
        core_r = r * 0.45
        grad = QRadialGradient(cx - core_r * 0.35, cy - core_r * 0.4, core_r * 1.6)
        light = col.lighter(155)
        dark = col.darker(145)
        grad.setColorAt(0.0, light)
        grad.setColorAt(0.55, col)
        grad.setColorAt(1.0, dark)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(grad))
        p.drawEllipse(QRectF(cx - core_r, cy - core_r, 2 * core_r, 2 * core_r))

        # inner mark
        p.setPen(QPen(QColor(255, 255, 255, 225), 2.0, Qt.SolidLine, Qt.RoundCap))
        if self._muted or self._phase in ("error", "stopped"):
            k = core_r * 0.45
            p.drawLine(int(cx - k), int(cy - k), int(cx + k), int(cy + k))
            p.drawLine(int(cx + k), int(cy - k), int(cx - k), int(cy + k))
        elif self._phase == "speaking":
            # little equaliser bars that bounce
            for i, amp in enumerate((0.35, 0.75, 1.0, 0.62, 0.42)):
                phase = t * 7.0 + i * 0.9
                hh = core_r * 0.28 * amp + core_r * 0.26 * abs(__import__("math").sin(phase)) * amp
                x = cx + (i - 2) * core_r * 0.27
                p.drawLine(int(x), int(cy - hh), int(x), int(cy + hh))
        elif self._phase == "thinking":
            for i in range(3):
                a = 0.35 + 0.65 * (0.5 + 0.5 * __import__("math").sin(t * 5.0 - i * 1.1))
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, int(235 * a)))
                xx = cx + (i - 1) * core_r * 0.38
                p.drawEllipse(QRectF(xx - 2.4, cy - 2.4, 4.8, 4.8))
        elif self._phase == "listening":
            # pulse ring dot
            pulse = 0.55 + 0.45 * abs(__import__("math").sin(t * 2.6))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, int(230 * pulse)))
            p.drawEllipse(QRectF(cx - 3.4, cy - 3.4, 6.8, 6.8))
        else:
            # starting: small breathing dot
            pulse = 0.35 + 0.45 * abs(__import__("math").sin(t * 2.0))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, int(210 * pulse)))
            p.drawEllipse(QRectF(cx - 2.6, cy - 2.6, 5.2, 5.2))
        p.end()


# =========================================================================== chat math rendering
class ChatMathRenderer(QObject):
    """Renders LaTeX to crisp PNG images via a persistent MathJax (Node) helper.

    Images are cached by (tex, display) and coloured for the dark chat bubbles.
    All MathJax work happens on a single background worker so typing/speech stay
    responsive; the UI rebuilds a bubble as soon as its formula is ready.
    """

    ready = Signal(str, bool)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, bool], dict[str, Any] | None] = {}
        self._pending: set[tuple[str, bool]] = set()
        self._proc: subprocess.Popen | None = None
        self._closed = False
        self._node = shutil.which("node") or "node"
        self._script = str(ROOT / "board" / "mathjax_server.mjs")
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dsv-math")

    def get(self, tex: str, display: bool) -> dict[str, Any] | None:
        key = (tex.strip(), bool(display))
        if not key[0]:
            return None
        with self._lock:
            if key in self._cache:
                return self._cache[key]
            if key in self._pending or self._closed:
                return None
            self._pending.add(key)
        try:
            self._executor.submit(self._work, key)
        except Exception:
            with self._lock:
                self._pending.discard(key)
                self._cache[key] = None
        return None

    def _ensure_proc(self) -> subprocess.Popen:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._proc = subprocess.Popen(
            [self._node, self._script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, bufsize=1, cwd=str(ROOT / "board"),
        )
        return self._proc

    def _mathjax_svg(self, tex: str, display: bool) -> str:
        last_err: Exception | None = None
        for _attempt in range(2):
            proc = self._ensure_proc()
            try:
                assert proc.stdin is not None and proc.stdout is not None
                req = json.dumps({"id": str(time.monotonic_ns()), "tex": tex, "display": bool(display)})
                proc.stdin.write(req + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                if not line:
                    raise RuntimeError("MathJax helper closed unexpectedly")
                resp = json.loads(line)
                if not resp.get("ok"):
                    raise RuntimeError(resp.get("error") or "MathJax could not parse this formula")
                svg = str(resp.get("svg") or "")
                if not svg.lstrip().startswith("<svg"):
                    raise RuntimeError("unexpected MathJax output")
                return svg
            except Exception as e:
                last_err = e
                try:
                    if self._proc is not None and self._proc.poll() is None:
                        self._proc.kill()
                except Exception:
                    pass
                self._proc = None
        raise RuntimeError(str(last_err) if last_err else "MathJax rendering failed")

    def _work(self, key: tuple[str, bool]) -> None:
        tex, display = key
        entry: dict[str, Any] | None = None
        try:
            svg = self._mathjax_svg(tex, display)
            m = re.search(r'width="([0-9.]+)ex"\s+height="([0-9.]+)ex"', svg)
            if m:
                w_ex, h_ex = float(m.group(1)), float(m.group(2))
            else:
                vb = re.search(r'viewBox="([^"]+)"', svg)
                if not vb:
                    raise RuntimeError("MathJax SVG has no dimensions")
                parts = [float(x) for x in vb.group(1).split()]
                # viewBox units are 1000/em; approximate ex from the aspect + typical height.
                w_ex = max(0.5, parts[2] / 500.0)
                h_ex = max(0.8, parts[3] / 500.0)
            base_px = 15.5 if display else 13.0
            ex_px = base_px * 0.48
            css_w = max(2.0, w_ex * ex_px)
            css_h = max(2.0, h_ex * ex_px)
            scale = 2.6
            pw = max(2, int(math.ceil(css_w * scale)))
            ph = max(2, int(math.ceil(css_h * scale)))
            svg2 = svg.replace("currentColor", "#eef2ff")
            renderer = QSvgRenderer(QByteArray(svg2.encode("utf-8")))
            if not renderer.isValid():
                raise RuntimeError("SVG renderer rejected MathJax output")
            img = QImage(pw, ph, QImage.Format_ARGB32_Premultiplied)
            img.fill(Qt.GlobalColor.transparent)
            p = QPainter(img)
            p.setRenderHint(QPainter.Antialiasing, True)
            renderer.render(p, QRectF(0, 0, pw, ph))
            p.end()
            uid = hashlib.sha1(f"{tex}|{int(display)}".encode("utf-8")).hexdigest()[:16]
            entry = {"image": img, "url": f"dsvmath://{uid}.png",
                     "w": max(8, int(round(css_w))), "h": max(8, int(round(css_h)))}
        except Exception as e:
            log.warning("formula render failed (%s): %s", " ".join(tex.split())[:70], e)
            entry = None
        with self._lock:
            self._cache[key] = entry
            self._pending.discard(key)
        try:
            self.ready.emit(tex, bool(display))
        except RuntimeError:
            pass

    def close(self) -> None:
        with self._lock:
            self._closed = True
            proc = self._proc
            self._proc = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass


_DISPLAY_MATH_RE = re.compile(r"\$\$(.+?)\$\$|\\\[(.+?)\\\]", re.S)
_INLINE_MATH_RE = re.compile(r"\\\((.+?)\\\)|(?<!\$)\$(?!\$)(.+?)(?<!\$)\$(?!\$)", re.S)
_MATH_TOKEN_RE = re.compile(r"\x00M(\d+)\x00")


def _extract_math_placeholders(raw: str) -> tuple[str, list[tuple[str, bool]]]:
    """Replace $$...$$, \\[...\\], $...$, \\(...\\) with NUL-wrapped tokens."""
    maths: list[tuple[str, bool]] = []

    def repl_display(m: re.Match[str]) -> str:
        tex = (m.group(1) if m.group(1) is not None else (m.group(2) or "")).strip()
        if not tex:
            return m.group(0)
        maths.append((tex, True))
        return f"\x00M{len(maths) - 1}\x00"

    s = _DISPLAY_MATH_RE.sub(repl_display, raw or "")

    def repl_inline(m: re.Match[str]) -> str:
        tex = (m.group(1) if m.group(1) is not None else (m.group(2) or "")).strip()
        if not tex:
            return m.group(0)
        maths.append((tex, False))
        return f"\x00M{len(maths) - 1}\x00"

    s = _INLINE_MATH_RE.sub(repl_inline, s)
    return s, maths


def _apply_inline_markdown(s: str) -> str:
    """Light markdown for already-escaped text (math tokens pass through untouched)."""
    s = re.sub(r"`([^`\n]+)`",
               r'<span style="font-family:\'DejaVu Sans Mono\',monospace; color:#d3e1ff;">\1</span>', s)
    s = re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<i>\1</i>", s)
    s = re.sub(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', s)
    return s


def build_chat_html(raw: str, renderer: ChatMathRenderer | None) -> tuple[str, dict[str, Any]]:
    """Convert assistant/user text (markdown-ish + LaTeX) into QTextDocument HTML.

    Returns (html, resources) where resources maps image URLs to QImages that the
    caller must register with the document before setHtml(). Formulas that are
    still rendering (or failed) are shown as readable raw TeX and refreshed when
    ChatMathRenderer.ready fires.
    """
    s, maths = _extract_math_placeholders(raw or "")
    s = html_escape(s)
    s = _apply_inline_markdown(s)
    resources: dict[str, Any] = {}

    def placeholder_html(idx: int) -> str:
        if idx < 0 or idx >= len(maths):
            return ""
        tex, display = maths[idx]
        entry = renderer.get(tex, display) if renderer is not None else None
        if entry:
            url = entry["url"]
            resources[url] = entry["image"]
            w, h = int(entry["w"]), int(entry["h"])
            max_w = 326
            if w > max_w:
                h = max(1, int(round(h * max_w / w)))
                w = max_w
            style = ' style="vertical-align: middle;"' if not display else ""
            return f'<img src="{url}" width="{w}" height="{h}"{style} />'
        esc = html_escape(tex)
        mono = "font-family:'DejaVu Sans Mono',monospace; color:#cfe0ff;"
        if display:
            return f'<span style="{mono}">$${esc}$$</span>'
        return f'<span style="{mono}">${esc}$</span>'

    lines = s.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[Any] = []
    buf: list[str] = []
    for line in lines:
        line = line.rstrip()
        if not line.strip():
            if buf:
                blocks.append("<br>".join(buf))
                buf = []
            continue
        m = _MATH_TOKEN_RE.fullmatch(line.strip())
        if m and int(m.group(1)) < len(maths) and maths[int(m.group(1))][1]:
            if buf:
                blocks.append("<br>".join(buf))
                buf = []
            blocks.append(("math", int(m.group(1))))
            continue
        stripped = line.lstrip()
        if re.match(r"^[-*•]\s+", stripped):
            line = "&nbsp;&nbsp;&nbsp;•&nbsp;&nbsp;" + re.sub(r"^[-*•]\s+", "", stripped)
        elif re.match(r"^\d+[.)]\s+", stripped):
            line = "&nbsp;&nbsp;&nbsp;" + stripped
        hm = re.match(r"^#{1,6}\s+(.*)$", stripped)
        if hm:
            line = f'<b style="font-size:13.5px;">{hm.group(1)}</b>'
        buf.append(line)
    if buf:
        blocks.append("<br>".join(buf))
    parts: list[str] = []
    for b in blocks:
        if isinstance(b, tuple):
            parts.append(f'<p align="center" style="margin-top:6px; margin-bottom:6px;">{placeholder_html(b[1])}</p>')
        else:
            body = _MATH_TOKEN_RE.sub(lambda m: placeholder_html(int(m.group(1))), b)
            parts.append(f'<p style="margin:0 0 4px 0;">{body}</p>')
    html = "".join(parts)
    if not html.strip():
        html = '<p style="margin:0;">…</p>'
    return html, resources


class BubbleTextBrowser(QTextBrowser):
    """Transparent, auto-sized rich text view that lets wheel events scroll the chat."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.NoFrame)
        self.setOpenExternalLinks(True)
        self.setReadOnly(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setStyleSheet("QTextBrowser { background: transparent; border: none; padding: 0px; margin: 0px; }")
        self.document().setDocumentMargin(0)
        try:
            self.setViewportMargins(0, 0, 0, 0)
        except Exception:
            pass

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()


class Bubble(QFrame):
    def __init__(self, msg_id: int, role: str, text: str = "", meta: str = "",
                 streaming: bool = False, stopped: bool = False, error: bool = False,
                 renderer: ChatMathRenderer | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.msg_id = msg_id
        self.role = role
        self._text = text or ""
        self._meta = meta or ""
        self._streaming = streaming
        self._stopped = stopped
        self._error = error
        self._renderer = renderer
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(40)
        self._render_timer.timeout.connect(self._apply)
        self.setMaximumWidth(356)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(11, 8, 11, 9)
        lay.setSpacing(3)
        self.meta_label = QLabel()
        self.meta_label.setStyleSheet(
            "color: #8fa2c9; font-size: 9.5px; font-weight: 700; background: transparent;"
        )
        self.meta_label.setTextInteractionFlags(Qt.NoTextInteraction)
        self.text_widget = BubbleTextBrowser()
        lay.addWidget(self.meta_label)
        lay.addWidget(self.text_widget)
        self._apply()

    def _set_rich(self, rich: str, resources: dict[str, Any], text_color: str) -> None:
        br = self.text_widget
        doc = br.document()
        doc.clear()
        f = QFont("Ubuntu")
        f.setPointSizeF(9.5)
        doc.setDefaultFont(f)
        doc.setDefaultStyleSheet("a { color: #9fc0ff; text-decoration: none; }")
        doc.setDocumentMargin(0)
        for url, img in resources.items():
            doc.addResource(QTextDocument.ImageResource, QUrl(url), img)
        br.setStyleSheet(
            f"QTextBrowser {{ background: transparent; border: none; padding: 0px; margin: 0px; color: {text_color}; }}"
        )
        doc.setTextWidth(-1)
        doc.setHtml(rich)
        ideal = float(doc.idealWidth())
        w = min(330.0, max(8.0, ideal + 1.0))
        doc.setTextWidth(w)
        h = float(doc.size().height()) + 1.0
        br.setFixedSize(int(math.ceil(w)), int(math.ceil(h)))
        try:
            self.layout().activate()
        except Exception:
            pass

    def _apply(self) -> None:
        if self.role == "user":
            bg, border, meta_col, text_col = "#24365d", "#38538b", "#a9c0eb", "#f1f5ff"
            if self._meta:
                m = f"You · {self._meta}" if not self._meta.lower().startswith("you") else self._meta
            else:
                m = "You"
        else:
            if self._error:
                bg, border, meta_col, text_col = "#2c1b21", "#6e303d", "#ff98a4", "#ffd9de"
                m = self._meta or "Something went wrong"
            else:
                bg, border, meta_col, text_col = "#161d2e", "#27334c", "#8ea6d8", "#e9eefb"
                m = self._meta or "DeepSeek Voice"
                if self._stopped:
                    m = m + " · stopped"
        self.setObjectName("bubble")
        self.setStyleSheet(
            f"QFrame#bubble {{ background: {bg}; border: 1px solid {border}; border-radius: 13px; }}"
        )
        self.meta_label.setVisible(bool(m))
        self.meta_label.setText(m)
        self.meta_label.setStyleSheet(f"color: {meta_col}; font-size: 9.5px; font-weight: 700; background: transparent;")
        if self._streaming and not self._text:
            rich = '<p style="margin:0;">…</p>'
            self._set_rich(rich, {}, "#7e8aa6" if not self._error else text_col)
        else:
            rich, resources = build_chat_html(self._text, self._renderer)
            self._set_rich(rich, resources, text_col)

    def refresh_math(self) -> None:
        if self._render_timer.isActive():
            return
        self._apply()

    def set_meta(self, meta: str) -> None:
        self._meta = meta or ""
        self._apply()

    def finalize(self, text: str) -> None:
        self._render_timer.stop()
        self._streaming = False
        if text:
            self._text = text
        self._apply()

    def append_delta(self, delta: str) -> None:
        self._text += delta
        if not self._render_timer.isActive():
            self._render_timer.start()

    def cancelled(self, text: str, had_text: bool) -> None:
        self._render_timer.stop()
        self._stopped = True
        self._streaming = False
        if text:
            self._text = text
        self._apply()

    def show_error(self, message: str) -> None:
        self._render_timer.stop()
        self._error = True
        self._streaming = False
        self._text = f"Couldn't finish that — {message}"
        self._apply()


class ChatView(QScrollArea):
    def __init__(self, math_renderer: ChatMathRenderer | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.math_renderer = math_renderer
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setStyleSheet(
            "QScrollArea { background: #0b101b; border: 1px solid #1d273c; border-radius: 14px; }"
            "QScrollArea > QWidget > QWidget { background: transparent; }"
            + SCROLL_QSS.split("QScrollArea { background: transparent; border: none; }", 1)[-1]
        )
        self.container = QWidget()
        self.container.setStyleSheet("background: transparent;")
        self.vbox = QVBoxLayout(self.container)
        self.vbox.setContentsMargins(9, 10, 9, 10)
        self.vbox.setSpacing(8)
        self.welcome = QLabel(
            "Start talking whenever you’re ready.\n\n"
            "Ask a quick question, work through a problem, or say\n"
            "“look at my screen” or “look at the book page.”"
        )
        self.welcome.setWordWrap(True)
        self.welcome.setAlignment(Qt.AlignCenter)
        self.welcome.setStyleSheet(
            "color: #8491af; font-size: 12px; line-height: 150%; padding: 26px 12px; background: transparent;"
        )
        self.vbox.addWidget(self.welcome)
        self.vbox.addStretch(1)
        self.setWidget(self.container)
        self.bubbles: dict[int, tuple[QWidget, Bubble]] = {}
        self._welcome_enabled = True
        if self.math_renderer is not None:
            self.math_renderer.ready.connect(self._on_math_ready)

    def _on_math_ready(self, tex: str, display: bool) -> None:
        for _row, bubble in list(self.bubbles.values()):
            if tex and tex in bubble._text:
                bubble.refresh_math()

    def _scroll_bottom(self) -> None:
        def go() -> None:
            sb = self.verticalScrollBar()
            sb.setValue(sb.maximum())
        QTimer.singleShot(0, go)
        QTimer.singleShot(70, go)

    def _hide_welcome(self) -> None:
        if self._welcome_enabled:
            self._welcome_enabled = False
            self.welcome.hide()

    def add_message(self, msg_id: int, role: str, text: str = "", meta: str = "",
                    streaming: bool = False, stopped: bool = False, error: bool = False) -> None:
        if msg_id in self.bubbles:
            row, bubble = self.bubbles[msg_id]
            bubble.finalize(text)
            return
        self._hide_welcome()
        bubble = Bubble(msg_id, role, text, meta, streaming=streaming, stopped=stopped,
                        error=error, renderer=self.math_renderer)
        row = QWidget()
        row.setStyleSheet("background: transparent;")
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        if role == "user":
            h.addStretch(1)
            h.addWidget(bubble)
        else:
            h.addWidget(bubble)
            h.addStretch(1)
        self.vbox.insertWidget(self.vbox.count() - 1, row)
        self.bubbles[msg_id] = (row, bubble)
        self._scroll_bottom()

    def append_delta(self, msg_id: int, delta: str) -> None:
        item = self.bubbles.get(msg_id)
        if item is None:
            return
        item[1].append_delta(delta)
        self._scroll_bottom()

    def finalize(self, msg_id: int, text: str) -> None:
        item = self.bubbles.get(msg_id)
        if item is None:
            return
        item[1].finalize(text)
        self._scroll_bottom()

    def cancel(self, msg_id: int, text: str, had_text: bool) -> None:
        item = self.bubbles.get(msg_id)
        if item is None:
            return
        row, bubble = item
        if not bubble._text.strip() and not text.strip() and not had_text:
            self.vbox.removeWidget(row)
            row.deleteLater()
            self.bubbles.pop(msg_id, None)
            if not self.bubbles and self._welcome_enabled:
                self.welcome.show()
            return
        bubble.cancelled(text, had_text)
        self._scroll_bottom()

    def error(self, msg_id: int, message: str) -> None:
        item = self.bubbles.get(msg_id)
        if item is None:
            self.add_message(msg_id, "assistant", "", "Error", error=True)
            item = self.bubbles.get(msg_id)
            if item is None:
                return
        item[1].show_error(message)
        self._scroll_bottom()

    def clear(self, messages: list[dict[str, Any]] | None = None) -> None:
        for row, _ in list(self.bubbles.values()):
            self.vbox.removeWidget(row)
            row.deleteLater()
        self.bubbles.clear()
        self._welcome_enabled = True
        self.welcome.show()
        for m in messages or []:
            role = m.get("role", "assistant")
            self.add_message(int(m.get("id", 0)), role, str(m.get("text", "")),
                             str(m.get("meta", "")), stopped=bool(m.get("stopped", False)))
        self._scroll_bottom()


# =========================================================================== work panel
class WorkPanel(QFrame):
    SPIN = "◐◓◑◒"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet(
            "QFrame#workPanel { background: #101829; border: 1px solid #22324e; border-radius: 12px; }"
            "QLabel { background: transparent; }"
        )
        self.setObjectName("workPanel")
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(10, 7, 10, 7)
        self.vbox.setSpacing(5)
        self.spinners: list[QLabel] = []
        self._tick = 0
        self.hide()

    def set_jobs(self, research: list[dict[str, Any]], visual: list[dict[str, Any]]) -> None:
        while self.vbox.count():
            item = self.vbox.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self.spinners = []
        rows: list[tuple[str, str, str, str]] = []
        for j in research:
            if j.get("status") == "done":
                title = "Web lookup finished — putting the answer together…"
                sub = ""
                color = "#8ce0b0"
            elif j.get("status") == "error":
                title = f"Web lookup failed: {snippet(j.get('query', ''), 42)}"
                sub = snippet(j.get("error", ""), 80)
                color = "#ff98a4"
            else:
                title = f"Web lookup: {snippet(j.get('query', ''), 44)}"
                sub = j.get("activity") or "Working on it…"
                color = "#f0b35b"
            rows.append((color, title, sub, j.get("model_label", "")))
        for j in visual:
            title = f"Sketching on board: {snippet(j.get('query', ''), 42)}"
            sub = j.get("activity") or "Drawing it up…"
            ml = str(j.get("model_label") or "").strip()
            if ml:
                sub = f"{sub} · {ml}"
            rows.append(("#79d6a5", title, sub, ""))
        for color, title, sub, label in rows:
            row = QWidget()
            row.setStyleSheet("background: transparent;")
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(8)
            spin = QLabel("◐")
            spin.setFixedWidth(15)
            spin.setStyleSheet(f"color: {color}; font-size: 13px; font-weight: 700; background: transparent;")
            h.addWidget(spin, 0, Qt.AlignTop)
            tv = QVBoxLayout()
            tv.setContentsMargins(0, 0, 0, 0)
            tv.setSpacing(1)
            t = QLabel(title)
            t.setWordWrap(True)
            t.setStyleSheet("color: #e3e9f8; font-size: 11.5px; font-weight: 600; background: transparent;")
            tv.addWidget(t)
            if sub:
                s = QLabel(sub)
                s.setWordWrap(True)
                s.setStyleSheet("color: #8d9ab8; font-size: 10.5px; background: transparent;")
                tv.addWidget(s)
            h.addLayout(tv, 1)
            self.vbox.addWidget(row)
            self.spinners.append(spin)
        self.setVisible(bool(rows))

    def animate(self) -> None:
        if not self.isVisible():
            return
        self._tick = (self._tick + 1) % len(self.SPIN)
        ch = self.SPIN[self._tick]
        for s in self.spinners:
            try:
                s.setText(ch)
            except RuntimeError:
                pass


# =========================================================================== pending capture strip
class PendingStrip(QFrame):
    def __init__(self, assistant: Assistant, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.assistant = assistant
        self.setObjectName("pendingStrip")
        self.setStyleSheet(
            "QFrame#pendingStrip { background: #0f1a2b; border: 1px solid #263b5c; border-radius: 12px; }"
            "QLabel { background: transparent; }"
        )
        h = QHBoxLayout(self)
        h.setContentsMargins(8, 6, 8, 6)
        h.setSpacing(8)
        self.thumb = QLabel()
        self.thumb.setFixedSize(62, 42)
        self.thumb.setAlignment(Qt.AlignCenter)
        self.thumb.setStyleSheet("background: #0a0f19; border: 1px solid #26344f; border-radius: 7px; color: #6f7c99; font-size: 9px;")
        h.addWidget(self.thumb)
        v = QVBoxLayout()
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(1)
        self.title = QLabel("Screenshot ready")
        self.title.setStyleSheet("color: #dfe8fb; font-size: 11.5px; font-weight: 700; background: transparent;")
        self.sub = QLabel("Ask your question — it goes with your next message.")
        self.sub.setStyleSheet("color: #8b9bbd; font-size: 10.5px; background: transparent;")
        self.sub.setWordWrap(True)
        v.addWidget(self.title)
        v.addWidget(self.sub)
        h.addLayout(v, 1)
        x = QPushButton("✕")
        x.setFixedSize(24, 24)
        x.setToolTip("Discard this capture")
        x.setStyleSheet(TITLE_BTN_QSS)
        x.clicked.connect(self.assistant.clear_pending_attachment)
        h.addWidget(x, 0, Qt.AlignTop)
        self.hide()

    def set_attachment(self, att: dict[str, Any] | None) -> None:
        if not att:
            self.hide()
            return
        self.title.setText(f"{att.get('label', 'Capture')} ready")
        self.sub.setText("Ask your question — it goes with your next message.")
        path = att.get("path") or ""
        pm = QPixmap(path)
        if not pm.isNull():
            self.thumb.setPixmap(pm.scaled(60, 40, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            self.thumb.setText("")
        else:
            self.thumb.setPixmap(QPixmap())
            self.thumb.setText("image")
        self.show()


# =========================================================================== docs panel
class DocsPanel(QFrame):
    def __init__(self, assistant: Assistant, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.assistant = assistant
        self.setObjectName("docsPanel")
        self.setStyleSheet(
            "QFrame#docsPanel { background: #0e1626; border: 1px solid #22314c; border-radius: 12px; }"
            "QLabel { background: transparent; }"
        )
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 8, 10, 8)
        v.setSpacing(6)
        head = QHBoxLayout()
        title = QLabel("Study library")
        title.setStyleSheet("color: #dfe7f8; font-size: 11.5px; font-weight: 700; background: transparent;")
        head.addWidget(title)
        head.addStretch(1)
        self.importing = QLabel("Importing…")
        self.importing.setStyleSheet("color: #f0b35b; font-size: 10px; background: transparent;")
        self.importing.hide()
        head.addWidget(self.importing)
        self.clear_btn = QPushButton("Clear all")
        self.clear_btn.setStyleSheet(TITLE_BTN_QSS)
        self.clear_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.clear_btn.clicked.connect(self.assistant.clear_documents)
        head.addWidget(self.clear_btn)
        v.addLayout(head)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setMaximumHeight(112)
        self.scroll.setStyleSheet(SCROLL_QSS + "QScrollArea{background:transparent;}")
        self.list_widget = QWidget()
        self.list_widget.setStyleSheet("background: transparent;")
        self.list_layout = QVBoxLayout(self.list_widget)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(4)
        self.scroll.setWidget(self.list_widget)
        v.addWidget(self.scroll)

        foot = QHBoxLayout()
        self.add_btn = QPushButton("＋ Add PDF / notes")
        self.add_btn.setStyleSheet(ACTION_BTN_QSS)
        self.add_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.add_btn.clicked.connect(self._pick_files)
        foot.addWidget(self.add_btn)
        self.note = QLabel("Text is searched automatically for relevant passages.")
        self.note.setStyleSheet("color: #7f8dac; font-size: 10px; background: transparent;")
        self.note.setWordWrap(True)
        foot.addWidget(self.note, 1)
        v.addLayout(foot)
        self._docs: list[dict[str, Any]] = []
        self.hide()

    def _pick_files(self) -> None:
        start = str(Path.home() / "Documents")
        if not Path(start).is_dir():
            start = str(Path.home())
        files, _ = QFileDialog.getOpenFileNames(self, "Add study material", start, SUPPORTED_DOC_FILTER)
        if files:
            self.assistant.add_documents(files)

    def set_docs(self, docs: list[dict[str, Any]], importing: bool = False) -> None:
        self._docs = docs
        self.importing.setVisible(bool(importing))
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        if not docs:
            lab = QLabel("No documents yet. Add a PDF, textbook chapter, or notes file.")
            lab.setWordWrap(True)
            lab.setStyleSheet("color: #8390ad; font-size: 11px; background: transparent; padding: 3px 1px;")
            self.list_layout.addWidget(lab)
        else:
            for d in docs:
                row = QWidget()
                row.setStyleSheet("background: transparent;")
                h = QHBoxLayout(row)
                h.setContentsMargins(0, 0, 0, 2)
                h.setSpacing(6)
                v = QVBoxLayout()
                v.setContentsMargins(0, 0, 0, 0)
                v.setSpacing(0)
                t = QLabel(snippet(d.get("title", "Document"), 42))
                t.setStyleSheet("color: #dde6f7; font-size: 11.5px; font-weight: 600; background: transparent;")
                ext = str(d.get("ext", "")).lstrip(".").upper() or "TEXT"
                chars = int(d.get("chars", 0) or 0)
                chars_txt = f"{chars} chars" if chars < 1000 else f"{chars / 1000:.1f}k chars"
                meta = f"{ext} · {d.get('pages', 1)} page{'s' if d.get('pages', 1) != 1 else ''} · {d.get('chunks', 0)} passages · {chars_txt}"
                if d.get("empty_pages"):
                    meta += f" · {d['empty_pages']} image-only pages skipped"
                s = QLabel(meta)
                s.setStyleSheet("color: #8190ae; font-size: 10px; background: transparent;")
                v.addWidget(t)
                v.addWidget(s)
                h.addLayout(v, 1)
                rm = QPushButton("✕")
                rm.setFixedSize(22, 22)
                rm.setStyleSheet(TITLE_BTN_QSS)
                rm.setToolTip("Remove from library")
                rm.clicked.connect(lambda checked=False, did=d.get("id"): self.assistant.remove_document(did))
                h.addWidget(rm, 0, Qt.AlignTop)
                self.list_layout.addWidget(row)
        self.list_layout.addStretch(1)
        self.clear_btn.setVisible(bool(docs))
        self.scroll.setVisible(bool(docs))


# =========================================================================== title bar
class TitleBar(QWidget):
    def __init__(self, window: "VoiceWindow") -> None:
        super().__init__(window)
        self._win = window
        self._drag_offset: QPoint | None = None
        self.setFixedHeight(30)
        self.setStyleSheet("background: transparent;")
        h = QHBoxLayout(self)
        h.setContentsMargins(4, 0, 0, 0)
        h.setSpacing(3)
        brand = QLabel("DeepSeek Voice")
        brand.setStyleSheet("color: #f2f5ff; font-size: 13px; font-weight: 700; background: transparent;")
        sub = QLabel(f"study companion · v{__version__}")
        sub.setStyleSheet("color: #7683a2; font-size: 10.5px; background: transparent; padding-top: 1px;")
        h.addWidget(brand)
        h.addWidget(sub)
        h.addStretch(1)
        self.new_btn = QPushButton("＋ New")
        self.new_btn.setToolTip("Start a new conversation (or say “new chat”)")
        self.new_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.new_btn.setStyleSheet(TITLE_BTN_QSS)
        self.pin_btn = QPushButton("Pin")
        self.pin_btn.setCheckable(True)
        self.pin_btn.setChecked(bool(window.settings.always_on_top))
        self.pin_btn.setToolTip("Keep the panel above other windows")
        self.pin_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.pin_btn.setStyleSheet(TITLE_BTN_QSS + "QPushButton:checked { background: #263a6b; color: #dfe8ff; }")
        self.settings_btn = QPushButton("Settings")
        self.settings_btn.setToolTip("Voice, recognition language, audio & budget settings")
        self.settings_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.settings_btn.setStyleSheet(TITLE_BTN_QSS)
        self.min_btn = QPushButton("–")
        self.min_btn.setFixedWidth(24)
        self.min_btn.setToolTip("Minimize")
        self.min_btn.setStyleSheet(TITLE_BTN_QSS)
        self.close_btn = QPushButton("✕")
        self.close_btn.setFixedWidth(24)
        self.close_btn.setToolTip("Quit DeepSeek Voice")
        self.close_btn.setStyleSheet(TITLE_BTN_QSS + "QPushButton:hover { background: #5a2530; color: #ffdfe3; }")
        for b in (self.new_btn, self.pin_btn, self.settings_btn, self.min_btn, self.close_btn):
            h.addWidget(b)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self._win.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None and event.buttons() & Qt.LeftButton:
            self._win.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_offset = None


# =========================================================================== settings dialog
class SettingsDialog(QDialog):
    def __init__(self, assistant: Assistant, settings: Settings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.assistant = assistant
        self.settings = settings
        self.setWindowTitle(f"DeepSeek Voice v{__version__} — Settings")
        self.setModal(False)
        self.setMinimumWidth(430)
        self.setStyleSheet(DIALOG_QSS)
        self._syncing = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollArea > QWidget > QWidget { background: transparent; }" + SCROLL_QSS
        )
        content = QWidget()
        content.setStyleSheet("background: transparent;")
        v = QVBoxLayout(content)
        v.setContentsMargins(18, 16, 18, 10)
        v.setSpacing(9)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        def section(text: str) -> QLabel:
            lab = QLabel(text.upper())
            lab.setObjectName("sectionTitle")
            return lab

        def note(text: str) -> QLabel:
            lab = WrapLabel(text)
            lab.setObjectName("note")
            return lab

        v.addWidget(section("Voice"))
        self.voice_combo = QComboBox()
        self.voice_combo.setMaxVisibleItems(18)
        model = self.voice_combo.model()
        self._voice_codes: list[str | None] = []
        for group, voices in VOICE_GROUPS.items():
            self.voice_combo.addItem(f"— {group} —")
            self._voice_codes.append(None)
            idx = self.voice_combo.count() - 1
            try:
                model.item(idx).setEnabled(False)
            except Exception:
                pass
            for code, label in voices:
                self.voice_combo.addItem(f"{code}  ·  {label}")
                self._voice_codes.append(code)
        self.voice_combo.currentIndexChanged.connect(self._voice_changed)
        v.addWidget(self.voice_combo)

        row = QHBoxLayout()
        lab = QLabel("Speed")
        lab.setFixedWidth(46)
        row.addWidget(lab)
        self.speed = QSlider(Qt.Horizontal)
        self.speed.setRange(80, 130)
        self.speed.setSingleStep(1)
        row.addWidget(self.speed, 1)
        self.speed_label = QLabel("1.05×")
        self.speed_label.setFixedWidth(44)
        self.speed_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self.speed_label)
        self.test_btn = QPushButton("Test voice")
        self.test_btn.clicked.connect(self._test_voice)
        row.addWidget(self.test_btn)
        v.addLayout(row)
        self.speed.valueChanged.connect(self._speed_label_changed)
        self.speed.sliderReleased.connect(self._speed_released)

        loud_row = QHBoxLayout()
        loud_lab = QLabel("Loudness")
        loud_lab.setFixedWidth(64)
        loud_row.addWidget(loud_lab)
        self.loud = QSlider(Qt.Horizontal)
        self.loud.setRange(50, 100)
        self.loud.setSingleStep(1)
        self.loud.setToolTip("Output level of the assistant's voice (default 75%; 100% is loudness-normalized speech)")
        loud_row.addWidget(self.loud, 1)
        self.loud_label = QLabel("100%")
        self.loud_label.setFixedWidth(44)
        self.loud_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        loud_row.addWidget(self.loud_label)
        loud_row.addSpacing(84)  # line up with the speed slider above (Test voice button width)
        v.addLayout(loud_row)
        self.loud.valueChanged.connect(self._loud_label_changed)
        self.loud.sliderReleased.connect(self._loud_released)

        self.auto_lang = QCheckBox("Auto-switch voice for full Spanish, French, Italian, Portuguese or Hindi answers")
        self.auto_lang.toggled.connect(self._auto_lang_toggled)
        v.addWidget(self.auto_lang)

        lang_row = QHBoxLayout()
        lang_lab = QLabel("Speech recognition")
        lang_lab.setFixedWidth(122)
        lang_row.addWidget(lang_lab)
        self.lang_combo = QComboBox()
        for code, label in (
            ("en", "English"), ("auto", "Auto-detect each utterance"), ("es", "Spanish"), ("fr", "French"),
            ("de", "German"), ("it", "Italian"), ("pt", "Portuguese"), ("ja", "Japanese"), ("zh", "Chinese"),
            ("hi", "Hindi"), ("ru", "Russian"), ("ko", "Korean"), ("ar", "Arabic"), ("nl", "Dutch"),
        ):
            self.lang_combo.addItem(label, code)
        self.lang_combo.currentIndexChanged.connect(self._lang_changed)
        lang_row.addWidget(self.lang_combo, 1)
        v.addLayout(lang_row)
        v.addWidget(note("Pick the language you will speak to the assistant (Whisper). "
                         "Use Auto-detect when switching languages mid-session."))

        v.addWidget(section("Conversation"))
        self.budget = QCheckBox("Budget saver — use Flash Fast only for tiny chit-chat or explicit “quick answer” requests")
        self.budget.setToolTip("Chat uses Flash; research and drawings follow their own model settings.")
        self.budget.toggled.connect(self._budget_toggled)
        v.addWidget(self.budget)
        self.speaker_safe = QCheckBox("Speaker-safe mode — ignore the mic while the assistant is talking")
        self.speaker_safe.toggled.connect(self._speaker_safe_toggled)
        v.addWidget(self.speaker_safe)
        v.addWidget(note("Speaker-safe turns on automatically when echo cancellation can't start. "
                         "With headphones you can turn it off to interrupt by voice."))
        self.auto_board = QCheckBox("Pop open the Study Board when a sketch or formula is ready")
        self.auto_board.toggled.connect(self._auto_board_toggled)
        v.addWidget(self.auto_board)
        self.memory = QCheckBox("Study memory — remember topics you struggled with (stored locally in data/)")
        self.memory.setToolTip("Used when you say “quiz me” or ask what you struggled with. "
                               "Clear it any time with “clear my study memory”.")
        self.memory.toggled.connect(self._memory_toggled)
        v.addWidget(self.memory)

        chat_row = QHBoxLayout()
        chat_lab = QLabel("Chat reasoning")
        chat_lab.setFixedWidth(110)
        chat_row.addWidget(chat_lab)
        self.chat_combo = QComboBox()
        for code, label in (
            ("high", "High — stronger answers (default)"),
            ("auto", "Auto — high for hard, factual or grounded questions"),
            ("max", "Max — strongest reasoning (slower)"),
            ("standard", "Standard — default effort (fastest)"),
        ):
            self.chat_combo.addItem(label, code)
        self.chat_combo.currentIndexChanged.connect(self._chat_effort_changed)
        chat_row.addWidget(self.chat_combo, 1)
        v.addLayout(chat_row)
        v.addWidget(note("Flash and Sonnet replies use this reasoning effort (Flash Fast stays fast, and “quick answer” "
                         "always uses it). High is the default for fewer mistakes; Auto escalates only for hard, "
                         "precise-factual, or docs/image/research-grounded questions; Standard still escalates "
                         "once if you say “think hard”."))

        agent_row = QHBoxLayout()
        agent_lab = QLabel("Research")
        agent_lab.setFixedWidth(110)
        agent_row.addWidget(agent_lab)
        self.agent_combo = QComboBox()
        for code, label in (
            ("follow", "Same as chat (default)"),
            ("flash", "Always Flash"),
            ("sonnet", "Always Sonnet"),
        ):
            self.agent_combo.addItem(label, code)
        self.agent_combo.currentIndexChanged.connect(self._agent_model_changed)
        agent_row.addWidget(self.agent_combo, 1)
        v.addLayout(agent_row)
        board_row = QHBoxLayout()
        board_lab = QLabel("Board drawings")
        board_lab.setFixedWidth(110)
        board_row.addWidget(board_lab)
        self.board_combo = QComboBox()
        for code, label in (
            ("sonnet", "Sonnet (default)"),
            ("flash", "Flash"),
            ("follow", "Same as research"),
        ):
            self.board_combo.addItem(label, code)
        self.board_combo.currentIndexChanged.connect(self._drawing_agent_changed)
        board_row.addWidget(self.board_combo, 1)
        v.addLayout(board_row)
        v.addWidget(note("Models for web research and board drawings. Sonnet uses your Claude plan's usage. "
                         "If the claude-agent provider isn't set up, drawings automatically use Flash. "
                         "The effort setting below applies to whichever model draws."))

        draw_row = QHBoxLayout()
        draw_lab = QLabel("Drawing effort")
        draw_lab.setFixedWidth(110)
        draw_row.addWidget(draw_lab)
        self.drawing_combo = QComboBox()
        for code, label in (
            ("best", "Best — always higher effort"),
            ("auto", "Auto — higher effort for complex drawings"),
            ("on_request", "On request only"),
            ("standard", "Standard — low effort (default)"),
        ):
            self.drawing_combo.addItem(label, code)
        self.drawing_combo.currentIndexChanged.connect(self._drawing_mode_changed)
        draw_row.addWidget(self.drawing_combo, 1)
        v.addLayout(draw_row)
        v.addWidget(note("Drawings default to low effort, which is fast. Auto uses low effort for simple "
                         "formulas/sketches and the best variant (drawing_best_variant: high or max, default max) "
                         "for free-body/circuit/ray diagrams, detailed plots, multi-part or long image-based "
                         "requests and your custom keywords. Say “use the best drawing model” / “draw carefully”, "
                         "or “rough sketch” to override per request. Extra triggers: drawing_escalate_keywords "
                         "in data/settings.json."))

        v.addWidget(section("Audio"))
        self.echo_cancel = QCheckBox("Use PipeWire echo cancellation (pauses EasyEffects while running; applies on next launch)")
        self.echo_cancel.toggled.connect(self._echo_toggled)
        v.addWidget(self.echo_cancel)
        self.echo_status = WrapLabel("Echo cancellation: —")
        self.echo_status.setObjectName("note")
        v.addWidget(self.echo_status)
        self.device_info = WrapLabel("")
        self.device_info.setObjectName("note")
        v.addWidget(self.device_info)

        v.addWidget(section("Shortcuts"))
        v.addWidget(note("F8 hold = push-to-talk  ·  F9 = look at screen  ·  F10 = look at book page  ·  Esc = stop speaking\n"
                         "Voice: “quick answer, …”, “think hard, …”, “switch to Flash mode”, “new chat”, “look at my screen”.\n"
                         "Models: chat defaults to Flash (Flash Fast for tiny quick exchanges) · Sonnet when you pick it (“switch to Sonnet”, “ask Sonnet …”) · board drawings default to Sonnet."))

        v.addStretch(1)
        foot = QHBoxLayout()
        foot.setContentsMargins(18, 6, 18, 12)
        foot.addStretch(1)
        close = QPushButton("Done")
        close.clicked.connect(self.hide)
        foot.addWidget(close)
        outer.addLayout(foot)
        screen = QGuiApplication.primaryScreen()
        avail_h = screen.availableGeometry().height() if screen is not None else 800
        self.resize(560, max(480, min(860, avail_h - 100)))
        self.sync()

    # ---- sync from live state ------------------------------------------------
    def sync(self) -> None:
        self._syncing = True
        try:
            idx = self.voice_combo.findText("")  # placeholder, use codes list
            for i, code in enumerate(self._voice_codes):
                if code == self.settings.voice:
                    self.voice_combo.setCurrentIndex(i)
                    break
            self.speed.setValue(int(round(self.settings.speed * 100)))
            self.speed_label.setText(f"{self.settings.speed:.2f}×")
            lv = int(round(float(self.settings.volume) * 100))
            lv = max(self.loud.minimum(), min(self.loud.maximum(), lv))
            self.loud.setValue(lv)
            self.loud_label.setText(f"{lv}%")
            self.auto_lang.setChecked(bool(self.settings.auto_language_voice))
            li = self.lang_combo.findData(self.settings.stt_language or "en")
            self.lang_combo.setCurrentIndex(li if li >= 0 else 0)
            self.budget.setChecked(bool(self.settings.budget_saver))
            self.auto_board.setChecked(bool(self.settings.auto_show_board))
            self.memory.setChecked(bool(self.settings.study_memory))
            ci = self.chat_combo.findData(self.settings.chat_effort or "high")
            self.chat_combo.setCurrentIndex(ci if ci >= 0 else 0)
            ai = self.agent_combo.findData(self.settings.agent_model)
            self.agent_combo.setCurrentIndex(ai if ai >= 0 else 0)
            bi = self.board_combo.findData(self.settings.drawing_agent)
            self.board_combo.setCurrentIndex(bi if bi >= 0 else 0)
            variant = self.settings.drawing_best_variant or "max"
            self.drawing_combo.setItemText(0, f"Best — always {variant} effort")
            self.drawing_combo.setItemText(1, f"Auto — {variant} effort for complex drawings")
            di = self.drawing_combo.findData(self.settings.drawing_model or "standard")
            self.drawing_combo.setCurrentIndex(di if di >= 0 else 0)
            self.echo_cancel.setChecked(bool(self.settings.echo_cancel))
        finally:
            self._syncing = False
        self.sync_speaker_safe(getattr(self.assistant, "speaker_safe", False))
        self.update_echo_status(getattr(self.assistant, "route", None))

    def sync_speaker_safe(self, enabled: bool) -> None:
        self._syncing = True
        try:
            self.speaker_safe.setChecked(bool(enabled))
        finally:
            self._syncing = False

    def update_echo_status(self, route: Any) -> None:
        if route is None:
            self.echo_status.setText("Echo cancellation: —")
            self.device_info.setText("")
            return
        active = bool(getattr(route, "echo_cancel", False))
        msg = getattr(route, "message", "")
        if active:
            self.echo_status.setText(f"Echo cancellation: active on this launch ({msg})")
            ee_note = "\nEasyEffects: paused until DeepSeek Voice quits" if getattr(route, "ee_paused", False) else ""
            self.device_info.setText(
                f"Mic: {getattr(route, 'source_master', '?')}\nOutput: {getattr(route, 'sink_master', '?')}\n"
                f"Virtual devices: {getattr(route, 'mic_source', '')} / {getattr(route, 'sink', '')}{ee_note}"
            )
        else:
            self.echo_status.setText(f"Echo cancellation: not active — {msg}")
            self.device_info.setText(
                f"Mic: {self.settings.mic_source or 'system default'}  ·  Output: {self.settings.sink or 'system default'}"
            )

    # ---- handlers --------------------------------------------------------------
    def _voice_changed(self, idx: int) -> None:
        if self._syncing or idx < 0:
            return
        if idx < len(self._voice_codes) and self._voice_codes[idx]:
            self.assistant.update_voice(voice=self._voice_codes[idx])

    def _speed_label_changed(self, value: int) -> None:
        self.speed_label.setText(f"{value / 100:.2f}×")

    def _speed_released(self) -> None:
        self.assistant.update_voice(speed=self.speed.value() / 100.0)

    def _loud_label_changed(self, value: int) -> None:
        self.loud_label.setText(f"{value}%")

    def _loud_released(self) -> None:
        self.assistant.update_voice(volume=self.loud.value() / 100.0)

    def _test_voice(self) -> None:
        self.assistant.say_test("Hi! This is how I sound while we study together.")

    def _auto_lang_toggled(self, value: bool) -> None:
        if not self._syncing:
            self.assistant.update_voice(auto_language=value)

    def _lang_changed(self, idx: int) -> None:
        if self._syncing or idx < 0:
            return
        code = self.lang_combo.itemData(idx)
        if code:
            self.assistant.set_stt_language(str(code))

    def _budget_toggled(self, value: bool) -> None:
        if not self._syncing:
            self.assistant.set_budget_saver(value)

    def _auto_board_toggled(self, value: bool) -> None:
        if not self._syncing:
            self.assistant.set_auto_show_board(value)

    def _memory_toggled(self, value: bool) -> None:
        if not self._syncing:
            self.assistant.set_study_memory(value)

    def _chat_effort_changed(self, idx: int) -> None:
        if self._syncing or idx < 0:
            return
        code = self.chat_combo.itemData(idx)
        if code:
            self.assistant.set_chat_effort(str(code))

    def _agent_model_changed(self, idx: int) -> None:
        if self._syncing or idx < 0:
            return
        code = self.agent_combo.itemData(idx)
        if code:
            self.assistant.set_agent_model(str(code))

    def _drawing_agent_changed(self, idx: int) -> None:
        if self._syncing or idx < 0:
            return
        code = self.board_combo.itemData(idx)
        if code:
            self.assistant.set_drawing_agent(str(code))

    def _drawing_mode_changed(self, idx: int) -> None:
        if self._syncing or idx < 0:
            return
        code = self.drawing_combo.itemData(idx)
        if code:
            self.assistant.set_drawing_model(str(code))

    def _speaker_safe_toggled(self, value: bool) -> None:
        if not self._syncing:
            self.assistant.set_speaker_safe(value)

    def _echo_toggled(self, value: bool) -> None:
        if not self._syncing:
            self.assistant.set_echo_cancel_setting(value)


# =========================================================================== Study Board window
class BoardWindow(QWidget):
    def __init__(self, assistant: Assistant, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.Window)
        self.assistant = assistant
        self.allow_close = False
        self.setWindowTitle("Study Board — DeepSeek Voice")
        self.setWindowFlags(Qt.Window | Qt.WindowStaysOnTopHint)
        self.resize(656, 780)
        self.setStyleSheet("QWidget#boardRoot { background: #0b1020; }")
        root = QWidget()
        root.setObjectName("boardRoot")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(root)
        v = QVBoxLayout(root)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        bar = QFrame()
        bar.setStyleSheet("QFrame { background: #0d1426; border-bottom: 1px solid #1b2740; }")
        bh = QHBoxLayout(bar)
        bh.setContentsMargins(14, 8, 10, 8)
        bh.setSpacing(8)
        title = QLabel("STUDY BOARD")
        title.setStyleSheet("color: #a9b8de; font-size: 10.5px; font-weight: 700; letter-spacing: 1px; border: none;")
        bh.addWidget(title)
        self.hint = QLabel("Sketches, formulas & reference pictures")
        self.hint.setStyleSheet("color: #657494; font-size: 10.5px; border: none;")
        bh.addWidget(self.hint)
        bh.addStretch(1)
        self.edit_btn = QPushButton("Edit sketch")
        self.edit_btn.setCheckable(True)
        self.edit_btn.setToolTip("Let you move, add and edit sketch elements with Excalidraw")
        self.edit_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.edit_btn.toggled.connect(self._edit_toggled)
        self.clear_btn = QPushButton("Clear")
        self.clear_btn.setToolTip("Clear all pages from the Study Board")
        self.clear_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.clear_btn.clicked.connect(self.assistant.clear_board)
        btn_qss = """
        QPushButton { background: #162033; color: #cbd7ef; border: 1px solid #27344f; border-radius: 8px;
                      padding: 4px 9px; font-size: 11px; font-weight: 600; }
        QPushButton:hover { background: #202e48; color: #ffffff; border-color: #3b4d73; }
        QPushButton:checked { background: #2d3f6f; color: #ffffff; border-color: #536fb3; }
        """
        self.edit_btn.setStyleSheet(btn_qss)
        self.clear_btn.setStyleSheet(btn_qss)
        bh.addWidget(self.edit_btn)
        bh.addWidget(self.clear_btn)
        v.addWidget(bar)
        self.view = QWebEngineView(self)
        self.view.setStyleSheet("background: #0b1020; border: none;")
        self.view.page().setBackgroundColor(QColor("#0b1020"))
        try:
            self.view.settings().setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)
        except Exception:
            pass
        self._loaded = False
        self._payload: dict[str, Any] | None = None
        self._editable = False
        self.view.loadFinished.connect(self._load_finished)
        self.view.load(QUrl.fromLocalFile(str(DIST_BOARD_DIR / "index.html")))
        v.addWidget(self.view, 1)

    def _load_finished(self, ok: bool) -> None:
        self._loaded = bool(ok)
        if ok:
            if self._payload is not None:
                self._send_payload(self._payload)
            self._js(f"window.setBoardEditable({'true' if self._editable else 'false'})")

    def _js(self, code: str) -> None:
        if not self._loaded:
            return
        try:
            self.view.page().runJavaScript(code)
        except Exception as e:
            log.debug("board js failed: %s", e)

    def _send_payload(self, payload: dict[str, Any]) -> None:
        if not self._loaded:
            return
        try:
            data = __import__("json").dumps(payload, ensure_ascii=False)
            # send as a JSON.parse argument so the page gets a fresh object
            self._js("window.setBoard(JSON.parse(" + __import__("json").dumps(data) + "))")
        except Exception as e:
            log.warning("board payload failed: %s", e)

    def set_board(self, payload: dict[str, Any], *, new: bool = False) -> None:
        self._payload = payload
        if self._loaded:
            self._send_payload(payload)
        has_pages = bool(payload.get("pages"))
        self.edit_btn.setEnabled(has_pages)
        self.clear_btn.setEnabled(has_pages)
        self.hint.setText("Sketches, formulas & reference pictures" if has_pages else "Waiting for your first sketch or formula")

    def _edit_toggled(self, checked: bool) -> None:
        self._editable = bool(checked)
        self._js(f"window.setBoardEditable({'true' if checked else 'false'})")

    def show_beside(self, main: "VoiceWindow") -> None:
        if not self.isVisible():
            screen = QGuiApplication.primaryScreen().availableGeometry()
            w = self.width() or 656
            h = self.height() or 780
            x = main.x() - w - 14
            if x < screen.left() + 8:
                x = max(screen.left() + 8, main.x() + main.width() - w)
            y = main.y()
            y = max(screen.top() + 8, min(y, screen.bottom() - h - 8))
            self.move(x, y)
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()
        try:
            self.assistant.set_board_visible(True)
        except Exception:
            pass

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        try:
            self.assistant.set_board_visible(True)
        except Exception:
            pass

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        try:
            self.assistant.set_board_visible(False)
        except Exception:
            pass

    def prepare_close(self) -> None:
        self.allow_close = True

    def closeEvent(self, event) -> None:  # noqa: N802
        # Hidden rather than destroyed (WA_DeleteOnClose is off), so it reopens with its loaded page.
        event.accept()
        try:
            self.assistant.set_board_visible(False)
        except Exception:
            pass


# =========================================================================== global hotkeys
class Hotkeys:
    def __init__(self, assistant: Assistant, on_error: Callable[[str], None] | None = None) -> None:
        self.assistant = assistant
        self.on_error = on_error
        self._kb = None
        self._listener = None
        self._lock = threading.Lock()
        self._held = False
        self._pending_release: threading.Timer | None = None
        self._last_capture = 0.0
        self._last_esc = 0.0

    def start(self) -> None:
        from pynput import keyboard
        self._kb = keyboard
        self._listener = keyboard.Listener(on_press=self._press, on_release=self._release)
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        try:
            if self._listener is not None:
                self._listener.stop()
        except Exception:
            pass
        with self._lock:
            if self._pending_release is not None:
                try:
                    self._pending_release.cancel()
                except Exception:
                    pass
                self._pending_release = None
                if self._held:
                    self._held = False
                    try:
                        self.assistant.ptt_up()
                    except Exception:
                        pass

    def _is(self, key: Any, name: str) -> bool:
        kb = self._kb
        return kb is not None and key == getattr(kb.Key, name, object())

    def _press(self, key: Any) -> None:
        try:
            kb = self._kb
            if self._is(key, "f8"):
                fire = False
                with self._lock:
                    if self._pending_release is not None:
                        try:
                            self._pending_release.cancel()
                        except Exception:
                            pass
                        self._pending_release = None
                    if not self._held:
                        self._held = True
                        fire = True
                if fire:
                    self.assistant.ptt_down()
            elif self._is(key, "f9"):
                now = time.monotonic()
                if now - self._last_capture > 0.6:
                    self._last_capture = now
                    self.assistant.request_capture("screen")
            elif self._is(key, "f10"):
                now = time.monotonic()
                if now - self._last_capture > 0.6:
                    self._last_capture = now
                    self.assistant.request_capture("book")
            elif kb is not None and key == kb.Key.esc:
                now = time.monotonic()
                if now - self._last_esc > 0.25:
                    self._last_esc = now
                    self.assistant.stop_speaking()
        except Exception as e:
            log.warning("hotkey press failed: %s", e)

    def _release(self, key: Any) -> None:
        if not self._is(key, "f8"):
            return
        with self._lock:
            if not self._held:
                return
            if self._pending_release is not None:
                try:
                    self._pending_release.cancel()
                except Exception:
                    pass
            t = threading.Timer(0.055, self._release_now)
            t.daemon = True
            self._pending_release = t
            t.start()

    def _release_now(self) -> None:
        fire = False
        with self._lock:
            self._pending_release = None
            if self._held:
                self._held = False
                fire = True
        if fire:
            try:
                self.assistant.ptt_up()
            except Exception as e:
                log.warning("ptt_up failed: %s", e)


# =========================================================================== Main voice window
class VoiceWindow(QMainWindow):
    ui_call = Signal(object)

    def __init__(self, assistant: Assistant, bridge: AssistantBridge, settings: Settings,
                 bus: EventBus, *, enable_hotkeys: bool = True) -> None:
        super().__init__()
        self.assistant = assistant
        self.bridge = bridge
        self.settings = settings
        self.bus = bus
        self._enable_hotkeys = enable_hotkeys

        self._ready = False
        self._phase = "starting"
        self._muted = False
        self._speaker_safe = bool(settings.speaker_safe)
        self._mode_override = "auto"
        self._turn_summary = ""
        self._init_msg = "Connecting to OpenCode…"
        self._fatal_msg: str | None = None
        self._docs_importing = False
        self._docs_count = 0
        self._web_available: bool | None = None
        self._web_message = ""
        self._agent_spin_idx = 0
        self._agent_active_count = 0
        self._agent_label = "Sub-agent working…"
        self._agent_tooltip = ""
        self._research_jobs: list[dict[str, Any]] = []
        self._visual_jobs: list[dict[str, Any]] = []
        self._partial_text = ""
        self._shutdown_done = False
        self._notice_timer = QTimer(self)
        self._notice_timer.setSingleShot(True)
        self._notice_timer.timeout.connect(self._hide_notice)
        self._notice_level = "info"
        self._hotkeys: Hotkeys | None = None

        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Window | (Qt.WindowStaysOnTopHint if settings.always_on_top else Qt.WindowFlags()))
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowTitle("DeepSeek Voice")
        self.resize(int(settings.window_w or 446), int(settings.window_h or 760))
        self.setMinimumSize(408, 600)
        self.setWindowIcon(self._make_icon())

        self.math_renderer = ChatMathRenderer(self)
        self._build_ui()
        self._restore_position()
        self._set_controls_enabled(False)
        self._apply_status()

        self.ui_call.connect(self._run_ui_call)
        self.board_window = BoardWindow(assistant, self)
        self.board_window.hide()
        self.settings_dialog = SettingsDialog(assistant, settings, self)
        self.board_window.set_board({"pages": [], "activeId": None}, new=False)

        self._spinner_timer = QTimer(self)
        self._spinner_timer.timeout.connect(self._tick_agent_indicator)
        self._spinner_timer.start(140)

        bridge.event.connect(self._on_event)

        if enable_hotkeys:
            self._start_hotkeys()
        QTimer.singleShot(0, self.assistant.initialize_async)

    # ---------------------------------------------------------------- visuals
    @staticmethod
    def _make_icon() -> QIcon:
        pm = QPixmap(64, 64)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        g = QLinearGradient(0, 0, 64, 64)
        g.setColorAt(0, QColor("#7d9cff"))
        g.setColorAt(1, QColor("#5ad4d0"))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(g))
        p.drawEllipse(QRectF(4, 4, 56, 56))
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QRectF(22, 22, 20, 20))
        p.end()
        return QIcon(pm)

    def _build_ui(self) -> None:
        central = QWidget()
        central.setStyleSheet("background: transparent;")
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        root = QFrame()
        root.setObjectName("root")
        root.setStyleSheet(ROOT_QSS)
        outer.addWidget(root)
        self.setCentralWidget(central)

        v = QVBoxLayout(root)
        v.setContentsMargins(14, 10, 14, 11)
        v.setSpacing(8)

        # ---- title bar
        self.titlebar = TitleBar(self)
        v.addWidget(self.titlebar)
        self.titlebar.new_btn.clicked.connect(self._new_chat_clicked)
        self.titlebar.pin_btn.toggled.connect(self._pin_toggled)
        self.titlebar.settings_btn.clicked.connect(self._open_settings)
        self.titlebar.min_btn.clicked.connect(self.showMinimized)
        self.titlebar.close_btn.clicked.connect(self.close)

        # ---- status row
        status = QHBoxLayout()
        status.setContentsMargins(2, 0, 2, 0)
        status.setSpacing(12)
        self.orb = StatusOrb(60)
        status.addWidget(self.orb, 0, Qt.AlignVCenter)
        sv = QVBoxLayout()
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(2)
        self.state_label = QLabel("Starting up…")
        self.state_label.setStyleSheet("color: #f4f7ff; font-size: 20px; font-weight: 700; background: transparent;")
        self.state_sub = QLabel("Connecting to OpenCode…")
        self.state_sub.setWordWrap(True)
        self.state_sub.setStyleSheet("color: #93a1c0; font-size: 11.5px; background: transparent;")
        sv.addWidget(self.state_label)
        sv.addWidget(self.state_sub)
        status.addLayout(sv, 1)
        self.agent_indicator = QLabel("◐ Sub-agent working…")
        self.agent_indicator.setAlignment(Qt.AlignCenter)
        self.agent_indicator.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.agent_indicator.setStyleSheet(
            "background: #2a2114; color: #ffd28a; border: 1px solid #6b4a22; border-radius: 9px;"
            "padding: 4px 8px; font-size: 9.5px; font-weight: 700;"
        )
        self.agent_indicator.setToolTip("Shown only while a background sub-agent is working")
        self.agent_indicator.hide()
        status.addWidget(self.agent_indicator, 0, Qt.AlignTop)
        self.retry_btn = QPushButton("Retry")
        self.retry_btn.setStyleSheet(ACTION_BTN_QSS + "QPushButton { background: #33456f; border-color: #506ba8; }")
        self.retry_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.retry_btn.setToolTip("Try connecting to OpenCode again")
        self.retry_btn.clicked.connect(self._retry_init)
        self.retry_btn.hide()
        status.addWidget(self.retry_btn, 0, Qt.AlignTop)
        v.addLayout(status)

        # ---- mode selector
        seg = QFrame()
        seg.setObjectName("seg")
        seg.setStyleSheet(MODE_SEG_QSS)
        sh = QHBoxLayout(seg)
        sh.setContentsMargins(3, 3, 3, 3)
        sh.setSpacing(3)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_btns: dict[str, QPushButton] = {}
        tips = {
            "auto": "Auto: Flash for chat; Flash Fast only for tiny chit-chat or “quick answer”. Research and board drawings use their own model settings.",
            "fast": "Flash Fast: lowest latency, higher credit cost — best when you explicitly want a quick answer.",
            "balanced": "Flash: the default chat workhorse for tutoring and deep reasoning.",
            "sonnet": "Claude Sonnet: stronger answers; uses your Claude plan's usage.",
        }
        labels = {"auto": "Auto", "fast": "Fast", "balanced": "Flash", "sonnet": "Sonnet"}
        for mode in ("auto", "fast", "balanced", "sonnet"):
            b = QPushButton(labels[mode])
            b.setObjectName("modeBtn")
            b.setCheckable(True)
            b.setToolTip(tips[mode])
            b.setCursor(QCursor(Qt.PointingHandCursor))
            b.clicked.connect(lambda checked=False, m=mode: self._mode_clicked(m))
            self.mode_group.addButton(b)
            self.mode_btns[mode] = b
            sh.addWidget(b, 1)
        self.mode_btns["auto"].setChecked(True)
        self.mode_row = seg
        v.addWidget(seg)

        # ---- notice bar
        self.notice = QLabel("")
        self.notice.setWordWrap(True)
        self.notice.setVisible(False)
        v.addWidget(self.notice)

        # ---- chat
        self.chat = ChatView(self.math_renderer, self)
        v.addWidget(self.chat, 1)

        # ---- live partial
        self.partial_label = QLabel("")
        self.partial_label.setWordWrap(True)
        self.partial_label.setStyleSheet(
            "color: #abc8ff; background: #0d1729; border: 1px solid #22365c; border-radius: 10px;"
            "padding: 6px 10px; font-size: 11.5px; font-style: italic;"
        )
        self.partial_label.hide()
        v.addWidget(self.partial_label)

        # ---- background work
        self.work_panel = WorkPanel()
        v.addWidget(self.work_panel)

        # ---- pending attachment
        self.pending_strip = PendingStrip(self.assistant)
        v.addWidget(self.pending_strip)

        # ---- docs panel
        self.docs_panel = DocsPanel(self.assistant)
        v.addWidget(self.docs_panel)

        # ---- action row
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)
        self.mute_btn = QPushButton("Mute")
        self.mute_btn.setStyleSheet(MUTE_BTN_QSS)
        self.mute_btn.setToolTip("Mute or unmute the microphone (push-to-talk with F8 still works while muted)")
        self.mute_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.mute_btn.clicked.connect(self._mute_clicked)
        self.screen_btn = QPushButton("Screen")
        self.screen_btn.setToolTip("Capture your screen for the next question (F9)")
        self.screen_btn.setStyleSheet(ACTION_BTN_QSS)
        self.screen_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.screen_btn.clicked.connect(lambda: self.assistant.request_capture("screen"))
        self.book_btn = QPushButton("Book")
        self.book_btn.setToolTip("Use the webcam to look at the book page for your next question (F10)")
        self.book_btn.setStyleSheet(ACTION_BTN_QSS)
        self.book_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.book_btn.clicked.connect(lambda: self.assistant.request_capture("book"))
        self.docs_btn = QPushButton("Docs")
        self.docs_btn.setToolTip("Add PDFs and notes, and review your study library")
        self.docs_btn.setStyleSheet(ACTION_BTN_QSS)
        self.docs_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.docs_btn.clicked.connect(self._toggle_docs)
        self.board_btn = QPushButton("Board")
        self.board_btn.setToolTip("Open the Study Board window")
        self.board_btn.setStyleSheet(ACTION_BTN_QSS)
        self.board_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.board_btn.clicked.connect(self._show_board)
        for b in (self.mute_btn, self.screen_btn, self.book_btn, self.docs_btn, self.board_btn):
            b.setMinimumHeight(32)
            actions.addWidget(b, 1)
        v.addLayout(actions)

        # ---- type-to-chat fallback
        self.input = QLineEdit()
        self.input.setPlaceholderText("Or type a message and press Enter…")
        self.input.setStyleSheet(INPUT_QSS)
        self.input.returnPressed.connect(self._send_typed)
        v.addWidget(self.input)

        # ---- footer hint
        hint = QLabel("Hold F8 = push-to-talk  ·  F9 = screen  ·  F10 = book  ·  Esc = stop")
        hint.setAlignment(Qt.AlignCenter)
        hint.setStyleSheet("color: #6d7a98; font-size: 10px; background: transparent;")
        v.addWidget(hint)

    def _restore_position(self) -> None:
        screen = QGuiApplication.primaryScreen().availableGeometry()
        w = self.width()
        h = self.height()
        x = self.settings.window_x
        y = self.settings.window_y
        valid = (
            isinstance(x, int) and isinstance(y, int)
            and x + 80 >= screen.left() and x + w - 80 <= screen.right() + 1
            and y + 40 >= screen.top() and y + h - 40 <= screen.bottom() + 1
        )
        if not valid:
            x = screen.right() - w - 22
            y = screen.top() + 24
        self.move(int(x), int(y))

    # ---------------------------------------------------------------- hotkeys / UI-thread calls
    def _start_hotkeys(self) -> None:
        self._hotkeys = Hotkeys(self.assistant, on_error=self._hotkey_error)
        try:
            self._hotkeys.start()
        except Exception as e:
            log.warning("global hotkeys unavailable: %s", e)
            self.show_notice(f"Global hotkeys unavailable ({snippet(str(e), 80)}). Use the window buttons.", "warn", 5000)

    def _hotkey_error(self, message: str) -> None:
        log.warning("hotkey error: %s", message)

    @Slot(object)
    def _run_ui_call(self, fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception as e:
            log.warning("ui call failed: %s", e)

    def capture_screen_blocking(self, kind: str | None = None) -> str:
        """Called from worker threads: grab the screen on the UI thread and return a file path."""
        holder: dict[str, Any] = {}
        done = threading.Event()

        def job() -> None:
            try:
                holder["path"] = self._grab_screen_ui()
            except Exception as e:
                holder["err"] = e
            finally:
                done.set()

        self.ui_call.emit(job)
        if not done.wait(12.0):
            raise CaptureError("Screen capture timed out.")
        if "err" in holder:
            raise holder["err"]
        path = holder.get("path")
        if not path or not Path(path).is_file():
            raise CaptureError("Screen capture produced no image.")
        return str(path)

    def _grab_screen_ui(self) -> str:
        main_visible = self.isVisible()
        board_visible = self.board_window.isVisible()
        settings_visible = self.settings_dialog.isVisible()
        if main_visible:
            self.hide()
        if board_visible:
            self.board_window.hide()
        if settings_visible:
            self.settings_dialog.hide()
        QApplication.processEvents()
        time.sleep(0.22)
        QApplication.processEvents()
        try:
            screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
            if screen is None:
                raise CaptureError("No screen available to capture.")
            pix = screen.grabWindow(0)
            if pix.isNull() or pix.width() < 10:
                raise CaptureError("The screen could not be captured.")
            path = capture_path("screen").with_suffix(".png")
            if not pix.save(str(path), "PNG"):
                raise CaptureError("Could not save the screenshot.")
            return str(path)
        finally:
            if main_visible:
                self.show()
            if board_visible:
                self.board_window.show()
            if settings_visible:
                self.settings_dialog.show()

    # ---------------------------------------------------------------- status rendering
    def _apply_status(self) -> None:
        phase = self._phase
        muted = self._muted
        self.orb.set_state(phase, muted)
        state_color = "#f4f7ff"
        if muted:
            state_color = "#9aa6c2"
        elif phase == "listening":
            state_color = "#8ff0ec"
        elif phase == "thinking":
            state_color = "#ffd08f"
        elif phase == "speaking":
            state_color = "#c8bdff"
        elif phase in ("error", "stopped"):
            state_color = "#ff9aa6"
        self.state_label.setStyleSheet(
            f"color: {state_color}; font-size: 20px; font-weight: 700; background: transparent;"
        )
        if self._fatal_msg:
            self.state_label.setText("Can't start")
            self.state_sub.setText(self._fatal_msg)
            return
        if phase == "starting":
            self.state_label.setText("Starting up…")
            self.state_sub.setText(self._init_msg or "Loading voice models…")
        elif phase == "listening":
            if muted:
                self.state_label.setText("Muted")
                self.state_sub.setText("Mic is off — click Unmute to resume, or hold F8 for push-to-talk.")
            else:
                self.state_label.setText("Listening")
                self.state_sub.setText("Just start talking — or hold F8 for push-to-talk.")
        elif phase == "thinking":
            self.state_label.setText("Thinking…")
            self.state_sub.setText(self._turn_summary or "Working on your answer…")
        elif phase == "speaking":
            self.state_label.setText("Speaking…")
            self.state_sub.setText(self._turn_summary or "Answering out loud…")
        elif phase == "error":
            self.state_label.setText("Can't start")
            self.state_sub.setText(self._fatal_msg or "Something went wrong during startup.")
        elif phase == "stopped":
            self.state_label.setText("Stopped")
            self.state_sub.setText("The assistant has shut down.")
        else:
            self.state_label.setText(phase.title())
        self._apply_mute_button()

    def _apply_mute_button(self) -> None:
        if self._muted:
            self.mute_btn.setText("Unmute")
            self.mute_btn.setStyleSheet(MUTE_BTN_MUTED_QSS)
        else:
            self.mute_btn.setText("Mute")
            self.mute_btn.setStyleSheet(MUTE_BTN_QSS)

    def _refresh_agent_indicator(self) -> None:
        """Show a spinner pill only while a background sub-agent is actually working."""
        ai = getattr(self, "agent_indicator", None)
        if ai is None:
            return
        if not self._ready or self._fatal_msg:
            ai.hide()
            self._agent_active_count = 0
            return
        rwork = [j for j in self._research_jobs if j.get("status") == "working"]
        vwork = [j for j in self._visual_jobs if j.get("status") == "working"]
        n = len(rwork) + len(vwork)
        if n == 0:
            ai.hide()
            self._agent_active_count = 0
            return
        lines: list[str] = []
        for j in rwork:
            act = str(j.get("activity") or "").strip()
            line = "Web research: " + snippet(str(j.get("query", "")), 48)
            if act:
                line += f" — {act}"
            lines.append(line)
        for j in vwork:
            act = str(j.get("activity") or "").strip()
            ml = str(j.get("model_label") or "").strip()
            line = "Drawing sub-agent: " + snippet(str(j.get("query", "")), 36)
            if ml:
                line += f" ({ml})"
            if act:
                line += f" — {act}"
            lines.append(line)
        self._agent_tooltip = "\n".join(lines)
        self._agent_label = f"{n} sub-agents working…" if n > 1 else "Sub-agent working…"
        self._agent_active_count = n
        ai.setStyleSheet(
            "background: #2a2114; color: #ffd28a; border: 1px solid #6b4a22; border-radius: 9px;"
            "padding: 4px 8px; font-size: 9.5px; font-weight: 700;"
        )
        ai.setToolTip(self._agent_tooltip or "A background sub-agent is working")
        self._update_agent_indicator_text()
        ai.show()

    def _update_agent_indicator_text(self) -> None:
        ai = getattr(self, "agent_indicator", None)
        if ai is None or self._agent_active_count <= 0:
            return
        frames = "◐◓◑◒"
        ai.setText(f"{frames[self._agent_spin_idx % len(frames)]} {self._agent_label}")

    def _tick_agent_indicator(self) -> None:
        self.work_panel.animate()
        self._agent_spin_idx = (self._agent_spin_idx + 1) % 4
        self._update_agent_indicator_text()

    def _set_controls_enabled(self, enabled: bool) -> None:
        for w in (self.mute_btn, self.screen_btn, self.book_btn, self.docs_btn, self.input):
            w.setEnabled(enabled)
        for b in self.mode_btns.values():
            b.setEnabled(enabled)
        self.titlebar.new_btn.setEnabled(enabled)

    def _set_mode_buttons(self, mode: str) -> None:
        if mode not in self.mode_btns:
            mode = "auto"
        self._mode_override = mode
        for m, b in self.mode_btns.items():
            b.blockSignals(True)
            b.setChecked(m == mode)
            b.blockSignals(False)

    def _update_live_partial(self) -> None:
        text = " ".join(self._partial_text.split())
        if not text:
            self.partial_label.hide()
            return
        if len(text) > 240:
            text = "…" + text[-237:]
        self.partial_label.setText(f"“{text}”")
        self.partial_label.show()

    def _refresh_work(self) -> None:
        self.work_panel.set_jobs(self._research_jobs, self._visual_jobs)

    def _set_docs_button(self) -> None:
        if self._docs_importing:
            txt = "Docs …"
        elif self._docs_count:
            txt = f"Docs ({self._docs_count})"
        else:
            txt = "Docs"
        self.docs_btn.setText(txt)

    # ---------------------------------------------------------------- notices
    def show_notice(self, text: str, level: str = "info", timeout_ms: int = 5000) -> None:
        if not text:
            return
        colors = {
            "info": ("#101c2f", "#2a446b", "#cfe0ff"),
            "warn": ("#2b2114", "#6b4a22", "#ffe0ae"),
            "error": ("#301820", "#763242", "#ffd3da"),
        }
        bg, border, fg = colors.get(level, colors["info"])
        self.notice.setStyleSheet(
            f"background: {bg}; color: {fg}; border: 1px solid {border}; border-radius: 10px;"
            "padding: 7px 10px; font-size: 11.5px;"
        )
        self.notice.setText(text)
        self.notice.show()
        self._notice_timer.stop()
        if timeout_ms > 0:
            self._notice_timer.start(timeout_ms)

    def _hide_notice(self) -> None:
        self.notice.hide()

    # ---------------------------------------------------------------- event handling
    def _on_event(self, kind: str, payload: Any) -> None:
        p = payload if isinstance(payload, dict) else {}
        try:
            self._handle_event(kind, p)
        except Exception:
            log.exception("UI event handling failed for %s", kind)

    def _handle_event(self, kind: str, p: dict[str, Any]) -> None:
        if kind == "init_status":
            self._init_msg = p.get("message", "Starting up…")
            if self._phase == "starting" and not self._fatal_msg:
                self._apply_status()
        elif kind == "fatal":
            self._fatal_msg = p.get("message", "Unknown startup error.")
            self._ready = False
            self._phase = "error"
            self._set_controls_enabled(False)
            self.retry_btn.show()
            self.show_notice(self._fatal_msg, "error", 0)
            self._apply_status()
            self._refresh_agent_indicator()
            self.settings_dialog.sync()
        elif kind == "ready":
            self._fatal_msg = None
            self._ready = True
            self.retry_btn.hide()
            self._set_controls_enabled(True)
            self._hide_notice()
            self.settings_dialog.update_echo_status(self.assistant.route)
            self._apply_status()
            self._refresh_agent_indicator()
        elif kind == "web_status":
            self._web_available = bool(p.get("available", False))
            self._web_message = str(p.get("message", ""))
            if not self._web_available and self._ready:
                self.show_notice(f"Web lookup may be unavailable — {self._web_message}", "warn", 5000)
        elif kind == "phase":
            self._phase = p.get("phase", "listening")
            self._muted = bool(p.get("muted", False))
            new_safe = bool(p.get("speaker_safe", self._speaker_safe))
            if new_safe != self._speaker_safe:
                self._speaker_safe = new_safe
                self.settings_dialog.sync_speaker_safe(new_safe)
            if self._phase != "starting" and self._ready:
                self._fatal_msg = None
            self._apply_status()
        elif kind == "partial":
            self._partial_text = p.get("text", "") or ""
            self._update_live_partial()
        elif kind == "user_message":
            self._partial_text = ""
            self._update_live_partial()
            self.chat.add_message(int(p["id"]), "user", str(p.get("text", "")), str(p.get("meta", "")))
        elif kind == "assistant_begin":
            self.chat.add_message(int(p["id"]), "assistant", "", str(p.get("meta", "")), streaming=True)
        elif kind == "assistant_delta":
            self.chat.append_delta(int(p["id"]), str(p.get("delta", "")))
        elif kind == "assistant_final":
            self.chat.finalize(int(p["id"]), str(p.get("text", "")))
        elif kind == "assistant_cancelled":
            self.chat.cancel(int(p["id"]), str(p.get("text", "")), bool(p.get("had_text", False)))
        elif kind == "assistant_error":
            self.chat.error(int(p["id"]), str(p.get("message", "Unknown error")))
            self.show_notice("That answer didn't finish — see the message in the chat.", "warn", 5000)
        elif kind == "turn_started":
            model_full = str(p.get("model_full", "") or "")
            reason = str(p.get("reason", "") or "")
            if model_full and reason:
                summary = f"{model_full} · {reason}"
            elif model_full:
                summary = model_full
            elif reason:
                summary = reason
            else:
                summary = str(p.get("meta", ""))
            if summary:
                self._turn_summary = summary
            if self._phase in ("thinking", "speaking"):
                self._apply_status()
        elif kind == "mode_changed":
            self._set_mode_buttons(str(p.get("override", "auto")))
        elif kind == "research_update":
            self._research_jobs = list(p.get("jobs", []))
            self._refresh_work()
            self._refresh_agent_indicator()
        elif kind == "visual_update":
            self._visual_jobs = list(p.get("jobs", []))
            self._refresh_work()
            self._refresh_agent_indicator()
        elif kind == "pending_attachment":
            self.pending_strip.set_attachment(p.get("attachment"))
        elif kind == "docs_update":
            docs = list(p.get("docs", []))
            self._docs_importing = bool(p.get("importing", False))
            self._docs_count = len(docs)
            self.docs_panel.set_docs(docs, self._docs_importing)
            self._set_docs_button()
        elif kind == "board_show":
            self.board_window.show_beside(self)
            self.assistant.set_board_visible(self.board_window.isVisible())
        elif kind == "board_hide":
            self.board_window.hide()
            self.assistant.set_board_visible(False)
        elif kind == "board_update":
            payload = p.get("payload") or {"pages": [], "activeId": None}
            is_new = bool(p.get("new", False))
            self.board_window.set_board(payload, new=is_new)
            if is_new:
                if self.settings.auto_show_board:
                    self.board_window.show_beside(self)
                else:
                    self.show_notice("A new visual is ready on the Study Board.", "info", 4500)
        elif kind == "history":
            self.chat.clear(list(p.get("messages", [])))
        elif kind == "history_reset":
            self.chat.clear([])
            self.pending_strip.set_attachment(None)
            self._partial_text = ""
            self._update_live_partial()
        elif kind == "toast":
            self.show_notice(str(p.get("text", "")), str(p.get("level", "info")), 5200)
        elif kind == "speaker_safe_changed":
            self._speaker_safe = bool(p.get("enabled", False))
            self.settings_dialog.sync_speaker_safe(self._speaker_safe)
        # assistant_started / other events are intentionally ignored

    # ---------------------------------------------------------------- user actions
    def _mode_clicked(self, mode: str) -> None:
        if not self._ready:
            return
        self.assistant.set_mode_override(mode, announce=False)

    def _mute_clicked(self) -> None:
        if not self._ready:
            return
        self.assistant.set_muted(not self._muted)

    def _send_typed(self) -> None:
        text = self.input.text().strip()
        if not text or not self._ready:
            return
        self.input.clear()
        self.assistant.send_text(text)

    def _toggle_docs(self) -> None:
        vis = not self.docs_panel.isVisible()
        self.docs_panel.setVisible(vis)
        self.docs_btn.setStyleSheet(ACTION_BTN_QSS + ("QPushButton { background: #2d3f6f; border-color: #4c66a8; color: #ffffff; }" if vis else ""))

    def _show_board(self) -> None:
        self.board_window.show_beside(self)

    def _new_chat_clicked(self) -> None:
        if not self._ready:
            return
        self.assistant.new_session_async()

    def _open_settings(self) -> None:
        self.settings_dialog.sync()
        self.settings_dialog.show()
        self.settings_dialog.raise_()
        self.settings_dialog.activateWindow()

    def _retry_init(self) -> None:
        self._fatal_msg = None
        self._web_available = None
        self._web_message = ""
        self._research_jobs = []
        self._visual_jobs = []
        self._agent_active_count = 0
        self.retry_btn.hide()
        self.agent_indicator.hide()
        self._set_controls_enabled(False)
        self._hide_notice()
        self.assistant.initialize_async()

    def _pin_toggled(self, checked: bool) -> None:
        self.settings.always_on_top = bool(checked)
        save_settings(self.settings)
        flags = self.windowFlags()
        if checked:
            flags |= Qt.WindowStaysOnTopHint
        else:
            flags &= ~Qt.WindowStaysOnTopHint
        pos = self.pos()
        self.setWindowFlags(flags)
        self.show()
        self.move(pos)
        if self.board_window.isVisible():
            self.board_window.show()

    # ---------------------------------------------------------------- close / cleanup
    def closeEvent(self, event) -> None:  # noqa: N802
        self._run_shutdown()
        event.accept()

    def _run_shutdown(self) -> None:
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self._notice_timer.stop()
        self._spinner_timer.stop()
        if self._hotkeys is not None:
            self._hotkeys.stop()
        try:
            if self.settings_dialog.isVisible():
                self.settings_dialog.hide()
        except Exception:
            pass
        try:
            self.settings.window_x = int(self.x())
            self.settings.window_y = int(self.y())
            self.settings.window_w = int(self.width())
            self.settings.window_h = int(self.height())
            save_settings(self.settings)
        except Exception:
            pass
        try:
            self.board_window.prepare_close()
            self.board_window.close()
        except Exception:
            pass
        try:
            self.math_renderer.close()
        except Exception:
            pass
        try:
            self.assistant.shutdown()
        except Exception:
            log.exception("shutdown error")
        log.info("app shut down")
        app = QApplication.instance()
        if app is not None:
            QTimer.singleShot(0, app.quit)
