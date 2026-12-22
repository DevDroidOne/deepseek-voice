"""Local neural text-to-speech (Kokoro-82M via kokoro-onnx) and streaming playback.

TTSPlayer runs two daemon workers:
  * synth worker turns text chunks into 24 kHz PCM using Kokoro;
  * playback worker streams each synthesized sentence to PipeWire/PulseAudio
    through `pacat`, so barge-in can stop audio instantly by killing pacat.
"""
from __future__ import annotations

import logging
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

import numpy as np

from .config import AUTO_LANGUAGE_VOICE, KOKORO_MODEL, KOKORO_VOICES, VOICE_LANG
from .text import detect_speech_language

log = logging.getLogger("dsv.tts")


def _is_english_voice(voice: str) -> bool:
    prefixes = {"af_", "am_", "bf_", "bm_"}
    return any(voice.startswith(p) for p in prefixes)


def _trim_silence(samples: np.ndarray, sr: int, threshold: float = 2e-4, pad: float = 0.03) -> np.ndarray:
    if samples.size == 0:
        return samples
    idx = np.flatnonzero(np.abs(samples) > threshold)
    if idx.size == 0:
        return samples
    pad_n = int(pad * sr)
    a = max(0, int(idx[0]) - pad_n)
    b = min(samples.size, int(idx[-1]) + pad_n + 1)
    return samples[a:b]


def _normalize_loudness(samples: np.ndarray, *, target_db: float = -21.0,
                        knee: float = 0.72, ceiling: float = 0.97,
                        max_gain: float = 3.2) -> np.ndarray:
    """Bring Kokoro's quiet raw output to a comfortable, non-startling speech loudness.

    Kokoro sentences come out around -22 dBFS RMS with peaks under 0.9.  We
    normalize RMS to about -21 dBFS (kept deliberately gentle because the app
    plays through digital outputs that can be at 100%) and use a smooth tanh
    limiter above 0.72 so peaks stay below the 0.97 ceiling without hard
    clipping.  Silence is left untouched.
    """
    if samples.size == 0:
        return samples
    x = samples.astype(np.float32, copy=False)
    rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2)))
    if rms < 1e-5:
        return x
    gain = min((10.0 ** (target_db / 20.0)) / rms, max_gain)
    y = x * gain
    a = np.abs(y)
    over = a > knee
    if np.any(over):
        span = ceiling - knee
        y[over] = np.sign(y[over]) * (knee + span * np.tanh((a[over] - knee) / span))
    return np.clip(y.astype(np.float32), -1.0, 1.0)


class TTSEngine:
    """Thin wrapper around Kokoro (loads lazily, serializes synthesis)."""

    def __init__(self, model_path=KOKORO_MODEL, voices_path=KOKORO_VOICES) -> None:
        self.model_path = str(model_path)
        self.voices_path = str(voices_path)
        self._kokoro = None
        self._lock = threading.Lock()

    def load(self) -> None:
        if self._kokoro is not None:
            return
        with self._lock:
            if self._kokoro is not None:
                return
            from kokoro_onnx import Kokoro
            t0 = time.monotonic()
            self._kokoro = Kokoro(self.model_path, self.voices_path)
            log.info("Kokoro loaded in %.2fs", time.monotonic() - t0)

    def synthesize(self, text: str, voice: str, speed: float = 1.05,
                   lang: str | None = None) -> tuple[np.ndarray, int]:
        self.load()
        lang = lang or VOICE_LANG.get(voice, "en-us")
        with self._lock:
            samples, sr = self._kokoro.create(text, voice=voice, speed=float(speed), lang=lang)
        samples = np.asarray(samples, dtype=np.float32).reshape(-1)
        samples = _trim_silence(samples, int(sr))
        samples = _normalize_loudness(samples)
        return samples, int(sr)


@dataclass
class _AudioItem:
    gen: int
    pcm: bytes
    sr: int
    text: str


@dataclass
class _TextItem:
    gen: int
    text: str


class TTSPlayer:
    """Streams sentences to speech with instant barge-in cancellation."""

    def __init__(self, engine: TTSEngine, *, sink: str | None = None,
                 on_error: Callable[[str], None] | None = None) -> None:
        self.engine = engine
        self.sink = sink or None
        self._on_error_cb = on_error

        self.cv = threading.Condition()
        self._gen = 0
        self._active = False
        self._input_done = True
        self._text_q: deque[_TextItem] = deque()
        self._audio_q: deque[_AudioItem] = deque()
        self._synth_busy = 0
        self._playing = False
        self._first_audio_sent = False
        self._proc: subprocess.Popen | None = None
        self._on_done: Callable[[int], None] | None = None
        self._on_first_audio: Callable[[int], None] | None = None
        self._voice = "af_heart"
        self._speed = 1.05
        self._volume = 0.75
        self._auto_language = True
        self._closing = False
        self._last_pacat_error = ""

        self._synth_thread = threading.Thread(target=self._synth_loop, name="tts-synth", daemon=True)
        self._play_thread = threading.Thread(target=self._play_loop, name="tts-play", daemon=True)
        self._synth_thread.start()
        self._play_thread.start()

    # ------------------------------------------------------------------ public API
    def set_sink(self, sink: str | None) -> None:
        self.sink = sink or None

    def begin(self, *, voice: str = "af_heart", speed: float = 1.05, volume: float = 0.75,
              auto_language: bool = True, on_done: Callable[[int], None] | None = None,
              on_first_audio: Callable[[int], None] | None = None) -> int:
        """Start a new spoken response, cancelling anything still queued/playing."""
        self.stop()
        with self.cv:
            self._gen += 1
            gen = self._gen
            self._active = True
            self._input_done = False
            self._first_audio_sent = False
            self._on_done = on_done
            self._on_first_audio = on_first_audio
            self._voice = voice
            self._speed = speed
            self._volume = volume
            self._auto_language = auto_language
            self._last_pacat_error = ""
            self.cv.notify_all()
        return gen

    def feed(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        with self.cv:
            if not self._active or self._input_done:
                return
            self._text_q.append(_TextItem(self._gen, text))
            self.cv.notify_all()

    def end(self) -> None:
        cb = None
        cb_gen = 0
        with self.cv:
            if not self._active:
                return
            self._input_done = True
            cb = self._take_done_locked()
            cb_gen = self._gen
            self.cv.notify_all()
        if cb is not None:
            self._finish_callback(cb, cb_gen)

    def stop(self) -> None:
        """Immediately silence playback and discard everything queued."""
        with self.cv:
            self._gen += 1
            self._active = False
            self._input_done = True
            self._text_q.clear()
            self._audio_q.clear()
            self._on_done = None
            self._on_first_audio = None
            self._playing = False
            self._first_audio_sent = False
            proc = self._proc
            self._proc = None
            self.cv.notify_all()
        self._kill(proc)

    @property
    def active(self) -> bool:
        with self.cv:
            return self._active

    def close(self) -> None:
        self.stop()
        with self.cv:
            self._closing = True
            self.cv.notify_all()
        for t in (self._synth_thread, self._play_thread):
            if t.is_alive() and t is not threading.current_thread():
                t.join(timeout=2.5)

    # ------------------------------------------------------------------ internals
    @staticmethod
    def _kill(proc: subprocess.Popen | None) -> None:
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.0)
        except Exception:
            pass

    def _take_done_locked(self) -> Callable[[int], None] | None:
        """Must hold self.cv. Returns on_done callback if the turn just finished."""
        if (self._active and self._input_done and not self._text_q and not self._audio_q
                and self._synth_busy == 0 and not self._playing and self._proc is None):
            self._active = False
            cb = self._on_done
            self._on_done = None
            self._on_first_audio = None
            return cb
        return None

    def _finish_callback(self, cb: Callable[[int], None], gen: int) -> None:
        if self._closing:
            return
        try:
            cb(gen)
        except Exception as e:
            log.warning("TTS completion callback failed: %s", e)

    def _notify_error(self, msg: str) -> None:
        if self._on_error_cb:
            try:
                self._on_error_cb(msg)
            except Exception:
                pass

    def _pick_voice(self, text: str) -> tuple[str, str]:
        voice = self._voice
        lang = VOICE_LANG.get(voice, "en-us")
        if self._auto_language and _is_english_voice(voice):
            detected = detect_speech_language(text)
            if detected and detected in AUTO_LANGUAGE_VOICE:
                return AUTO_LANGUAGE_VOICE[detected]
        return voice, lang

    def _synth_loop(self) -> None:
        while True:
            item: _TextItem | None = None
            with self.cv:
                while True:
                    if self._closing:
                        return
                    if self._active and self._text_q:
                        cand = self._text_q.popleft()
                        if cand.gen == self._gen:
                            item = cand
                            self._synth_busy += 1
                            break
                        continue  # stale item from an old turn
                    self.cv.wait(timeout=0.3)
            assert item is not None
            gen = item.gen
            samples = None
            sr = 24000
            try:
                voice, lang = self._pick_voice(item.text)
                samples, sr = self.engine.synthesize(item.text, voice, self._speed, lang)
            except Exception as e:
                log.warning("TTS synthesis failed: %s: %s", type(e).__name__, e)
                self._notify_error(f"Speech synthesis failed: {e}")

            cb = None
            cb_gen = 0
            with self.cv:
                self._synth_busy = max(0, self._synth_busy - 1)
                if samples is not None and samples.size and gen == self._gen and self._active and not self._closing:
                    pcm = (np.clip(samples * self._volume, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
                    self._audio_q.append(_AudioItem(gen, pcm, int(sr), item.text))
                    self.cv.notify_all()
                if gen == self._gen:
                    cb = self._take_done_locked()
                    cb_gen = self._gen
            if cb is not None:
                self._finish_callback(cb, cb_gen)

    def _spawn_pacat(self, sr: int) -> subprocess.Popen:
        cmd = [
            "pacat", "--playback", "--raw", "--format=s16le", f"--rate={sr}", "--channels=1",
            "--client-name=deepseek-voice", "--stream-name=DeepSeek Voice", "--latency-msec=40",
        ]
        if self.sink:
            cmd.append(f"--device={self.sink}")
        return subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _close_playback(self, proc: subprocess.Popen, gen: int) -> None:
        """Close a persistent pacat's stdin and wait for the queued audio to drain."""
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=180)
        except subprocess.TimeoutExpired:
            self._kill(proc)
        except Exception:
            pass
        if proc.returncode not in (0, None):
            with self.cv:
                current = gen == self._gen and self._active
            if current:
                msg = f"Audio playback failed (pacat exit {proc.returncode})."
                if msg != self._last_pacat_error:
                    self._last_pacat_error = msg
                    log.warning(msg)
                    self._notify_error(msg)

    def _play_loop(self) -> None:
        proc: subprocess.Popen | None = None
        proc_gen = -1
        proc_sr = 0
        while True:
            item: _AudioItem | None = None
            finish = False
            closing = False
            stale_proc: subprocess.Popen | None = None
            done_cb = None
            done_gen = 0
            first_cb = None
            first_gen = 0
            with self.cv:
                while True:
                    if self._closing:
                        closing = True
                        stale_proc, proc = proc, None
                        break
                    if proc is not None and (proc_gen != self._gen or not self._active):
                        stale_proc, proc = proc, None
                        continue
                    if self._active and self._audio_q:
                        cand = self._audio_q.popleft()
                        if cand.gen != self._gen:
                            continue
                        item = cand
                        self._playing = True
                        if not self._first_audio_sent:
                            self._first_audio_sent = True
                            first_cb = self._on_first_audio
                            first_gen = cand.gen
                        break
                    if (self._active and self._input_done and not self._text_q
                            and self._synth_busy == 0):
                        finish = True
                        break
                    self.cv.wait(timeout=0.3)

            if stale_proc is not None:
                self._kill(stale_proc)
                with self.cv:
                    if self._proc is stale_proc:
                        self._proc = None
                if closing:
                    return
                proc = None
                continue
            if closing:
                return

            if finish:
                if proc is not None:
                    self._close_playback(proc, proc_gen)
                    old, proc = proc, None
                    with self.cv:
                        if self._proc is old:
                            self._proc = None
                        if proc_gen == self._gen:
                            self._playing = False
                            done_cb = self._take_done_locked()
                            done_gen = self._gen
                else:
                    with self.cv:
                        self._playing = False
                        done_cb = self._take_done_locked()
                        done_gen = self._gen
                if done_cb is not None:
                    self._finish_callback(done_cb, done_gen)
                continue

            if item is None:
                continue

            # keep one pacat process per answer: no restart gap between sentences
            if proc is not None and (proc_gen != item.gen or proc_sr != item.sr):
                self._close_playback(proc, proc_gen)
                old, proc = proc, None
                with self.cv:
                    if self._proc is old:
                        self._proc = None
            try:
                if proc is None:
                    new_proc = self._spawn_pacat(item.sr)
                    stale = False
                    with self.cv:
                        if item.gen != self._gen or not self._active:
                            stale = True
                        else:
                            self._proc = new_proc
                    if stale:
                        self._kill(new_proc)
                        continue
                    proc, proc_gen, proc_sr = new_proc, item.gen, item.sr
                    if first_cb is not None:
                        try:
                            first_cb(first_gen)
                        except Exception:
                            pass
                assert proc.stdin is not None
                block = max(1024, int(item.sr * 2 * 0.08))  # ~80 ms of s16le mono
                wrote_any = False
                for off in range(0, len(item.pcm), block):
                    proc.stdin.write(item.pcm[off:off + block])
                    wrote_any = True
                if wrote_any:
                    proc.stdin.flush()
            except (BrokenPipeError, ValueError, OSError):
                # stopped/barge-in killed pacat, or the sink went away
                with self.cv:
                    stopped = item.gen != self._gen or not self._active
                if not stopped:
                    msg = "Audio playback failed (output stream closed)."
                    if msg != self._last_pacat_error:
                        self._last_pacat_error = msg
                        log.warning(msg)
                        self._notify_error(msg)
                if proc is not None:
                    self._kill(proc)
                    old, proc = proc, None
                    with self.cv:
                        if self._proc is old:
                            self._proc = None
            except Exception as e:
                log.warning("TTS playback failed: %s: %s", type(e).__name__, e)
                self._notify_error(f"Audio playback failed: {e}")
                if proc is not None:
                    self._kill(proc)
                    old, proc = proc, None
                    with self.cv:
                        if self._proc is old:
                            self._proc = None
