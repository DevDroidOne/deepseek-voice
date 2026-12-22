import numpy as np

from app.config import Settings
from app.tts import TTSPlayer, _normalize_loudness, TTSEngine


def _db(x: np.ndarray) -> float:
    return float(20.0 * np.log10(np.sqrt(np.mean(x.astype(np.float64) ** 2)) + 1e-12))


def test_loudness_normalizes_quiet_speech_to_target():
    rng = np.random.default_rng(0)
    # Quiet pseudo-speech around -24 dBFS RMS with peaks near 0.45.
    x = (rng.standard_normal(24000) * 0.06).astype(np.float32)
    x = np.clip(x, -0.45, 0.45)
    raw_db = _db(x)
    y = _normalize_loudness(x)
    assert raw_db < -22.0
    assert abs(_db(y) - (-21.0)) < 1.2
    assert float(np.max(np.abs(y))) <= 0.9701
    assert _db(y) > raw_db + 1.5  # meaningfully louder than the raw signal
    assert len(y) == len(x)


def test_loudness_soft_limits_high_peaks_without_clipping():
    t = np.linspace(0, 1, 24000, endpoint=False)
    x = (0.95 * np.sign(np.sin(2 * np.pi * 3 * t)) * np.abs(np.sin(2 * np.pi * 3 * t)) ** 0.05).astype(np.float32)
    y = _normalize_loudness(x)
    assert float(np.max(np.abs(y))) <= 0.9701
    assert abs(_db(y) - (-21.0)) < 1.5
    assert np.isfinite(y).all()


def test_default_voice_loudness_is_gentle():
    s = Settings()
    s.validate()
    assert s.volume == 0.75
    # TTSPlayer's own fallback default must match the gentle settings default.
    p = TTSPlayer(TTSEngine())
    try:
        assert p._volume == 0.75
    finally:
        p.close()


def test_player_reuses_one_pacat_per_turn_and_stops_on_barge_in(tmp_path, monkeypatch):
    import subprocess
    import threading
    import time
    from app.tts import TTSPlayer

    script = tmp_path / "fake_pacat.py"
    log = tmp_path / "pacat.log"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import sys, time, os\n"
        f"log = {str(log)!r}\n"
        "with open(log, 'a') as f:\n"
        "    f.write('spawn\\n')\n"
        "total = 0\n"
        "while True:\n"
        "    b = sys.stdin.buffer.read(4096)\n"
        "    if not b:\n"
        "        break\n"
        "    total += len(b)\n"
        "with open(log, 'a') as f:\n"
        "    f.write(f'bytes {{total}}\\n')\n"
    )
    script.chmod(0o755)

    class Eng:
        def synthesize(self, text, voice, speed=1.05, lang=None):
            x = np.zeros(int(24000 * 0.2), dtype=np.float32)
            x[::24] = 0.2
            return x, 24000

    p = TTSPlayer(Eng())
    spawned = []

    def fake_spawn(sr):
        spawned.append(sr)
        return subprocess.Popen([str(script)], stdin=subprocess.PIPE)

    monkeypatch.setattr(p, "_spawn_pacat", fake_spawn)
    done = []
    p.begin(voice="af_heart", on_done=lambda g: done.append(g))
    p.feed("One."); p.feed("Two."); p.feed("Three."); p.end()
    deadline = time.monotonic() + 5.0
    while not done and time.monotonic() < deadline:
        time.sleep(0.02)
    assert done, "on_done never fired"
    assert len(spawned) == 1, "each answer should keep one pacat stream open"
    lines = log.read_text().splitlines()
    assert lines.count("spawn") == 1
    assert lines[-1].startswith("bytes ")
    p.close()

    # barge-in during playback kills immediately and the next turn still plays
    p2 = TTSPlayer(Eng())
    killed = []

    class FakeProc:
        def __init__(self):
            self.stdin = self
            self.returncode = None
            self.running = True
        def write(self, data):
            if not self.running:
                raise BrokenPipeError()
        def flush(self):
            pass
        def close(self):
            pass
        def poll(self):
            return None if self.running else -9
        def wait(self, timeout=None):
            return self.returncode
        def kill(self):
            self.running = False
            self.returncode = -9
            killed.append(True)

    procs = []
    def fake_spawn2(sr):
        pr = FakeProc()
        procs.append(pr)
        return pr

    monkeypatch.setattr(p2, "_spawn_pacat", fake_spawn2)
    p2.begin(voice="af_heart")
    p2.feed("Hello.")
    deadline = time.monotonic() + 3.0
    while not procs and time.monotonic() < deadline:
        time.sleep(0.01)
    assert procs
    p2.stop()
    assert killed
    assert not p2.active
    p2.close()


def test_loudness_leaves_silence_alone_and_caps_gain():
    z = np.zeros(8000, dtype=np.float32)
    assert np.array_equal(_normalize_loudness(z), z)
    tiny = np.full(8000, 1e-4, dtype=np.float32)
    y = _normalize_loudness(tiny)
    assert float(np.max(np.abs(y))) <= 1e-4 * 3.2 + 1e-6  # gain cap keeps noise from blowing up
