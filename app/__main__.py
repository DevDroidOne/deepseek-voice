"""Entry point for the DeepSeek Voice desktop companion."""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import signal
import sys

# ---- Qt WebEngine environment must be set before importing/creating Qt ----
os.environ.setdefault("QT_OPENGL", "software")
_flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
for _flag in ("--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"):
    if _flag not in _flags:
        _flags = (_flags + " " + _flag).strip()
os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = _flags

from PySide6.QtCore import QCoreApplication, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from . import __version__  # noqa: E402
from .assistant import Assistant  # noqa: E402
from .config import LOG_DIR, ROOT, Settings, ensure_dirs, load_settings, save_settings  # noqa: E402
from .events import EventBus  # noqa: E402
from .ui import AssistantBridge, VoiceWindow  # noqa: E402

log = logging.getLogger("dsv")


def setup_logging(debug: bool = False) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    level = logging.DEBUG if debug else logging.INFO
    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S")
    fh = logging.handlers.RotatingFileHandler(LOG_DIR / "app.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    fh.setLevel(logging.DEBUG)
    root.addHandler(fh)
    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    sh.setLevel(level)
    root.addHandler(sh)
    logging.getLogger("dsv").setLevel(level)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="deepseek-voice", description="Hands-free DeepSeek study companion (via OpenCode Go)")
    ap.add_argument("--no-aec", action="store_true", help="Disable PipeWire echo cancellation for this launch (speaker-safe mode turns on)")
    ap.add_argument("--no-hotkeys", action="store_true", help="Disable global F8/F9/F10/Esc hotkeys")
    ap.add_argument("--debug", action="store_true", help="Verbose logging")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    ensure_dirs()
    setup_logging(args.debug)
    settings: Settings = load_settings()
    if args.no_aec:
        settings.echo_cancel = False
    settings.validate()

    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    app = QApplication(sys.argv[:1])
    app.setApplicationName("DeepSeek Voice")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("DeepSeekVoice")
    app.setStyle("Fusion")
    # Ubuntu/Noto are present on this Linux desktop; Qt falls back gracefully elsewhere.
    app.setFont(QFont("Ubuntu", 10))

    bus = EventBus()
    bridge = AssistantBridge()
    bus.subscribe(bridge.dispatch)

    assistant = Assistant(bus, settings)  # capture callback wired just below (needs the window)
    window = VoiceWindow(assistant, bridge, settings, bus, enable_hotkeys=not args.no_hotkeys)
    assistant.capture_screen_fn = window.capture_screen_blocking

    # Keep Python's signal handling responsive during Qt's event loop.
    app.setQuitOnLastWindowClosed(True)

    def _on_signal(signum, frame):
        log.info("received signal %s; closing", signum)
        window.close()

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)
    keepalive = QTimer()
    keepalive.timeout.connect(lambda: None)
    keepalive.start(400)

    app.aboutToQuit.connect(window._run_shutdown)
    window.show()
    rc = app.exec()
    log.info("DeepSeek Voice exited (%s)", rc)
    return int(rc)


if __name__ == "__main__":
    raise SystemExit(main())
