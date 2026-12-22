import threading
import time

import numpy as np
import pytest

from app.listener import ListenerConfig, SpeechListener
from app.tts import TTSEngine


def _resample_16k(x: np.ndarray, sr: int) -> np.ndarray:
    if sr == 16000:
        return x.astype(np.float32)
    n = int(len(x) * 16000 / sr)
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


@pytest.fixture(scope="module")
def speech16():
    eng = TTSEngine()
    eng.load()
    x, sr = eng.synthesize("The acceleration is nine point eight meters per second squared.", "af_heart", 1.1)
    return _resample_16k(x, sr)


@pytest.fixture(scope="module")
def short16():
    eng = TTSEngine()
    eng.load()
    x, sr = eng.synthesize("One two three four five.", "af_heart", 1.1)
    return _resample_16k(x, sr)


@pytest.fixture(scope="module")
def whisper_listener():
    l = SpeechListener()
    l.load()
    return l


def test_decode_speech_and_never_hallucinates_on_silence_or_noise(whisper_listener, speech16):
    text = whisper_listener._decode(speech16)
    assert "acceleration" in text.lower() and "9.8" in text
    assert whisper_listener._decode(np.zeros(16000 * 3, dtype=np.float32)) == ""
    rng = np.random.default_rng(1)
    assert whisper_listener._decode((rng.standard_normal(16000 * 3) * 0.03).astype(np.float32)) == ""


def _run_worker_feeder(l: SpeechListener, clips: list[np.ndarray], start_signal: threading.Event | None = None):
    """Feed clips in real time with silence between them, like the microphone would."""
    stop = threading.Event()

    def push(a):
        for i in range(0, len(a), 800):
            if stop.is_set():
                return
            l._buf.append(a[i:i + 800], end_time=time.monotonic())
            time.sleep(0.05)

    def feeder():
        push(clips[0])
        if len(clips) > 1 and start_signal is not None:
            while not stop.is_set() and not start_signal.is_set():
                l._buf.append(np.zeros(800, dtype=np.float32), end_time=time.monotonic())
                time.sleep(0.05)
            push(clips[1])
        while not stop.is_set():
            l._buf.append(np.zeros(800, dtype=np.float32), end_time=time.monotonic())
            time.sleep(0.05)

    threading.Thread(target=feeder, daemon=True).start()
    th = threading.Thread(target=l._run, daemon=True)
    th.start()
    return stop, th


def test_speech_starting_during_final_decode_is_not_dropped(short16):
    l = SpeechListener(ListenerConfig(endpoint_silence=0.35, partial_interval=1000.0))
    utts = []
    decode_started = threading.Event()
    state = {"finals": 0}

    def fake_decode(audio):
        dur = len(audio) / 16000
        if dur > 0.8:
            state["finals"] += 1
            if state["finals"] == 1:
                decode_started.set()
                time.sleep(0.35)  # a real final Whisper decode also blocks the worker
                return "first"
            return "second"
        return "partial"

    l._decode = fake_decode
    l.on_utterance = lambda t, d: utts.append(t)
    stop, th = _run_worker_feeder(l, [short16, short16], decode_started)
    try:
        deadline = time.monotonic() + 7.0
        while len(utts) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert utts == ["first", "second"]
    finally:
        stop.set()
        l._stop.set()
        th.join(timeout=2)


def test_final_decode_failure_falls_back_to_live_partial(short16):
    l = SpeechListener(ListenerConfig(endpoint_silence=0.35, partial_interval=1000.0))
    utts = []
    l._decode = lambda audio: "heard that" if len(audio) / 16000 < 0.9 else ""
    l.on_utterance = lambda t, d: utts.append(t)
    stop, th = _run_worker_feeder(l, [short16])
    try:
        deadline = time.monotonic() + 4.0
        while not utts and time.monotonic() < deadline:
            time.sleep(0.05)
        assert utts == ["heard that"]
    finally:
        stop.set()
        l._stop.set()
        th.join(timeout=2)
