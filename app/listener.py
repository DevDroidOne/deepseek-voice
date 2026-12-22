"""Microphone capture, Silero VAD, endpointing and GPU streaming speech-to-text.

Utterances are decoded with faster-whisper (large-v3-turbo) on the GPU. While
you speak, partial hypotheses are decoded for live captions; when you pause,
one final decode is emitted as the completed utterance.

`paused` implements speaker-safe/half-duplex mode, while push-to-talk overrides
pausing for as long as the key is held.
"""
from __future__ import annotations

import ctypes
import glob
import importlib.util
import logging
import math
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable

import numpy as np

from .config import WHISPER_DIR

log = logging.getLogger("dsv.listener")
SR = 16000


# --------------------------------------------------------------------------- audio buffer
class AudioBuffer:
    """Growable mono float32 buffer on an audio-timeline clock."""

    def __init__(self, sr: int = SR, keep_seconds: float = 150.0):
        self.sr = sr
        self._lock = threading.Lock()
        self._buf = np.zeros(0, dtype=np.float32)
        self._buf_start = 0
        self._total = 0
        self._t0: float | None = None
        self._keep = int(keep_seconds * sr)
        self._last_append = 0.0

    def append(self, samples: np.ndarray, end_time: float | None = None) -> None:
        samples = np.ascontiguousarray(samples, dtype=np.float32).reshape(-1)
        n = samples.size
        if n == 0:
            return
        now = time.monotonic() if end_time is None else end_time
        with self._lock:
            n_before = self._total
            chunk_start = now - n / self.sr
            if self._t0 is None:
                self._t0 = chunk_start
            else:
                implied = chunk_start - n_before / self.sr
                err = implied - self._t0
                if abs(err) > 0.5:
                    self._t0 = implied
                else:
                    self._t0 += 0.05 * err
            if self._buf.size:
                self._buf = np.concatenate([self._buf, samples])
            else:
                self._buf = samples.copy()
            self._total += n
            if self._buf.size > self._keep:
                drop = self._buf.size - self._keep
                self._buf = self._buf[drop:]
                self._buf_start += drop
            self._last_append = now

    def now(self) -> float:
        with self._lock:
            if self._t0 is None:
                return time.monotonic()
            return self._t0 + self._total / self.sr

    def bounds(self) -> tuple[float, float]:
        with self._lock:
            if self._t0 is None:
                now = time.monotonic()
                return now, now
            return (self._t0 + self._buf_start / self.sr, self._t0 + self._total / self.sr)

    def read_time(self, t0: float, t1: float) -> np.ndarray:
        with self._lock:
            if self._t0 is None or t1 <= t0:
                return np.zeros(0, dtype=np.float32)
            s0 = int(round((t0 - self._t0) * self.sr))
            s1 = int(round((t1 - self._t0) * self.sr))
            lo = max(s0, self._buf_start)
            hi = min(s1, self._total)
            if hi <= lo:
                return np.zeros(0, dtype=np.float32)
            return self._buf[lo - self._buf_start:hi - self._buf_start].copy()

    def rms(self, t0: float, t1: float) -> float:
        a = self.read_time(t0, t1)
        if a.size == 0:
            return 0.0
        return float(np.sqrt(np.mean(a.astype(np.float64) ** 2) + 1e-12))


class _HighPass:
    """2nd-order Butterworth high-pass biquad (cuts mic rumble/fan noise)."""

    def __init__(self, cutoff_hz: float, sr: int = SR, q: float = 0.7071):
        self.enabled = cutoff_hz and cutoff_hz > 0
        if not self.enabled:
            return
        w0 = 2.0 * math.pi * cutoff_hz / sr
        cw, sw = math.cos(w0), math.sin(w0)
        alpha = sw / (2.0 * q)
        a0 = 1.0 + alpha
        self.b0 = ((1.0 + cw) / 2.0) / a0
        self.b1 = (-(1.0 + cw)) / a0
        self.b2 = ((1.0 + cw) / 2.0) / a0
        self.a1 = (-2.0 * cw) / a0
        self.a2 = (1.0 - alpha) / a0
        self.z1 = 0.0
        self.z2 = 0.0

    def process(self, x: np.ndarray) -> np.ndarray:
        if not self.enabled or x.size == 0:
            return x.astype(np.float32, copy=False)
        b0, b1, b2, a1, a2 = self.b0, self.b1, self.b2, self.a1, self.a2
        z1, z2 = self.z1, self.z2
        y = np.empty(x.size, dtype=np.float32)
        for i in range(x.size):
            xi = float(x[i])
            yi = b0 * xi + z1
            z1 = b1 * xi - a1 * yi + z2
            z2 = b2 * xi - a2 * yi
            y[i] = yi
        self.z1, self.z2 = z1, z2
        return y


class MicCapture:
    """Spawns `parec` and feeds 16 kHz mono float32 chunks into an AudioBuffer."""

    def __init__(self, buf: AudioBuffer, source: str | None = None,
                 on_error: Callable[[Exception], None] | None = None,
                 highpass_hz: float = 90.0) -> None:
        self.buf = buf
        self.source = source or None
        self.on_error = on_error
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._reading = False
        self._hp = _HighPass(highpass_hz)
        self._skip = int(0.20 * SR)

    def start(self) -> None:
        cmd = [
            "parec", "--format=float32le", "--rate=16000", "--channels=1",
            "--latency-msec=30", "--client-name=deepseek-voice",
        ]
        if self.source:
            cmd.append(f"--device={self.source}")
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        time.sleep(0.15)
        if self._proc.poll() is not None:
            try:
                err = self._proc.stderr.read().decode(errors="replace").strip() if self._proc.stderr else ""
            except Exception:
                err = ""
            raise RuntimeError(f"parec failed to start: {err or 'unknown error'}")
        self._reading = True
        self._thread = threading.Thread(target=self._run, name="mic", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        fd = self._proc.stdout
        chunk_bytes = int(SR * 0.05) * 4
        try:
            while not self._stop.is_set():
                data = fd.read(chunk_bytes)
                if not data:
                    break
                while len(data) < chunk_bytes and not self._stop.is_set():
                    more = fd.read(chunk_bytes - len(data))
                    if not more:
                        break
                    data += more
                if len(data) < 4:
                    break
                samples = np.frombuffer(data[: len(data) // 4 * 4], dtype=np.float32)
                if self._skip > 0:
                    if samples.size <= self._skip:
                        self._skip -= samples.size
                        continue
                    samples = samples[self._skip:].copy()
                    self._skip = 0
                samples = self._hp.process(samples)
                self.buf.append(samples, end_time=time.monotonic())
        except Exception as e:
            if self.on_error and not self._stop.is_set():
                self.on_error(e)
        finally:
            self._reading = False

    @property
    def alive(self) -> bool:
        return self._reading

    def stop(self) -> None:
        self._stop.set()
        p = self._proc
        if p is not None and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=1.0)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        if self._thread is not None:
            self._thread.join(timeout=1.5)


# --------------------------------------------------------------------------- CUDA / Whisper helpers
_CUDA_LIBS_LOADED = False


def preload_cuda_libs() -> None:
    global _CUDA_LIBS_LOADED
    if _CUDA_LIBS_LOADED:
        return
    _CUDA_LIBS_LOADED = True
    for pkg_name, patterns in (("nvidia.cublas", ["libcublasLt.so", "libcublas.so"]),
                               ("nvidia.cudnn", ["libcudnn.so"])):
        spec = importlib.util.find_spec(pkg_name)
        if not spec or not spec.submodule_search_locations:
            continue
        for base in spec.submodule_search_locations:
            libdir = os.path.join(base, "lib")
            for pat in patterns:
                for so in sorted(glob.glob(os.path.join(libdir, pat + "*"))):
                    try:
                        ctypes.CDLL(so, mode=ctypes.RTLD_GLOBAL)
                    except OSError:
                        pass


_HALLUCINATION_TAG = re.compile(
    r"\[(?:blank_audio|silence|music|inaudible|noise|applause|laughter|sound|silent)\]"
    r"|\((?:silence|music|inaudible|noise|applause|laughter)\)|♪+",
    re.IGNORECASE,
)


def _clean_transcript(text: str) -> str:
    text = _HALLUCINATION_TAG.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    # drop empty quote/punctuation-only results
    if not re.search(r"[A-Za-z0-9À-ÿ\u0400-\u04FF\u0900-\u097F\u3040-\u30FF\u4e00-\u9fff]", text):
        return ""
    return text


@dataclass
class ListenerConfig:
    model_path: str = str(WHISPER_DIR)
    language: str = "en"             # "auto" lets Whisper detect any language
    endpoint_silence: float = 0.80
    partial_interval: float = 0.42
    max_utterance: float = 32.0
    highpass_hz: float = 90.0
    vad_threshold: float = 0.5
    vad_min_silence_ms: int = 200
    min_speech_rms: float = 0.012   # ignore very quiet chunks (AEC echo residue, fan noise)


class SpeechListener:
    """VAD-gated utterance detector + command-window recognizer."""

    def __init__(self, cfg: ListenerConfig | None = None, *,
                 on_partial: Callable[[str], None] | None = None,
                 on_speech_start: Callable[[], None] | None = None,
                 on_utterance: Callable[[str, float], None] | None = None,
                 on_error: Callable[[Exception], None] | None = None) -> None:
        self.cfg = cfg or ListenerConfig()
        self.source: str | None = None
        self.on_partial = on_partial or (lambda text: None)
        self.on_speech_start = on_speech_start or (lambda: None)
        self.on_utterance = on_utterance or (lambda text, dur: None)
        self.on_error = on_error or (lambda e: log.warning("listener error: %s", e))

        self._buf = AudioBuffer()
        self._cap: MicCapture | None = None
        self._worker: threading.Thread | None = None
        self._stop = threading.Event()
        self._model = None
        self._device_used = None
        self._compute_used = None

        self._state_lock = threading.Lock()
        self._paused = False
        self._ptt = False
        self._in_speech = False
        self._voiced_rms = 0.0

    # ------------------------------------------------------------------ model
    def load(self) -> None:
        if self._model is not None:
            return
        path = self.cfg.model_path
        if not (os.path.isdir(path) and os.path.isfile(os.path.join(path, "model.bin"))):
            path = "turbo"  # let faster-whisper resolve/download the alias
        device, compute = "cuda", "int8_float16"
        from faster_whisper import WhisperModel
        model = None
        try:
            preload_cuda_libs()
            import ctranslate2
            if ctranslate2.get_cuda_device_count() < 1:
                raise RuntimeError("no CUDA device visible")
            model = WhisperModel(path, device="cuda", compute_type=compute)
        except Exception as e:
            log.warning("CUDA Whisper unavailable (%s); using CPU int8", e)
            device, compute = "cpu", "int8"
            model = WhisperModel(path, device="cpu", compute_type="int8")
        self._model = model
        self._device_used = device
        self._compute_used = compute
        self._path = path
        # warm up lazy kernels
        try:
            self._decode(np.zeros(int(SR * 0.4), dtype=np.float32))
        except Exception as e:
            log.warning("Whisper warmup warning: %s", e)
        log.info("Whisper ready on %s/%s", device, compute)

    def _fallback_to_cpu(self, err: Exception) -> bool:
        if self._device_used != "cuda":
            return False
        try:
            log.warning("GPU decode failed (%s); switching Whisper to CPU", str(err)[:160])
            self._model = None
            import gc
            gc.collect()
            from faster_whisper import WhisperModel
            self._model = WhisperModel(self._path, device="cpu", compute_type="int8")
            self._device_used, self._compute_used = "cpu", "int8"
            return True
        except Exception as e:
            log.warning("CPU fallback failed: %s", e)
            return False

    @staticmethod
    def _speech_extent(audio: np.ndarray) -> tuple[int, int] | None:
        """Silero VAD sanity check; returns voiced (start, end) samples or None.

        Whisper happily hallucinates "you" / "Thank you." on silence, noise or
        room echo, so never transcribe audio that VAD finds no speech in.
        """
        try:
            from faster_whisper.vad import VadOptions, get_speech_timestamps
            opts = VadOptions(threshold=0.5, min_speech_duration_ms=100,
                              min_silence_duration_ms=200, speech_pad_ms=60)
            segs = get_speech_timestamps(audio, opts)
        except Exception:
            return (0, int(audio.size))
        if not segs:
            return None
        return int(segs[0]["start"]), int(segs[-1]["end"])

    def _decode(self, audio: np.ndarray) -> str:
        if self._model is None:
            raise RuntimeError("listener model is not loaded")
        if audio.size < int(SR * 0.15):
            return ""
        audio = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
        extent = self._speech_extent(audio)
        if extent is None:
            return ""
        start, end = extent
        # trim leading/trailing silence: shorter decode, no silence hallucinations
        if start > int(0.15 * SR) or end < audio.size - int(0.15 * SR):
            audio = audio[max(0, start - int(0.06 * SR)): min(audio.size, end + int(0.10 * SR))]
            if audio.size < int(SR * 0.15):
                return ""
        lang = None if (not self.cfg.language or self.cfg.language == "auto") else self.cfg.language
        try:
            segments, info = self._model.transcribe(
                np.ascontiguousarray(audio, dtype=np.float32),
                language=lang, beam_size=1, best_of=1, temperature=0.0,
                condition_on_previous_text=False, word_timestamps=False,
                vad_filter=False, without_timestamps=True,
                no_speech_threshold=0.6, log_prob_threshold=-1.0,
            )
            parts = []
            for seg in segments:
                if seg.no_speech_prob > 0.85 and seg.avg_logprob < -0.7:
                    continue
                t = (seg.text or "").strip()
                if t:
                    parts.append(t)
        except Exception as e:
            if self._fallback_to_cpu(e):
                return self._decode(audio)
            raise
        return _clean_transcript(" ".join(parts))

    # ------------------------------------------------------------------ lifecycle
    def start(self, source: str | None = None) -> None:
        if self._model is None:
            self.load()
        self.source = source or None

        def cap_err(e: Exception) -> None:
            if not self._stop.is_set():
                self.on_error(e)

        self._cap = MicCapture(self._buf, source=self.source, on_error=cap_err, highpass_hz=self.cfg.highpass_hz)
        self._cap.start()
        self._stop.clear()
        self._worker = threading.Thread(target=self._run, name="listener", daemon=True)
        self._worker.start()
        log.info("Listening on %s", self.source or "default source")

    def stop(self) -> None:
        self._stop.set()
        if self._cap is not None:
            self._cap.stop()
        if self._worker is not None and self._worker.is_alive():
            self._worker.join(timeout=3.0)
        self._worker = None

    def close(self) -> None:
        self.stop()
        self._model = None

    # ------------------------------------------------------------------ controls
    def set_paused(self, paused: bool) -> None:
        with self._state_lock:
            self._paused = bool(paused)

    def begin_ptt(self) -> None:
        with self._state_lock:
            self._ptt = True

    def end_ptt(self) -> None:
        with self._state_lock:
            self._ptt = False

    @property
    def paused(self) -> bool:
        with self._state_lock:
            return self._paused and not self._ptt

    def is_speaking(self) -> bool:
        """True while an utterance or push-to-talk recording is in progress."""
        return bool(self._in_speech)

    @property
    def voiced_rms(self) -> float:
        """RMS amplitude of the speech that just started this utterance."""
        return float(self._voiced_rms)

    def _flags(self) -> tuple[bool, bool]:
        with self._state_lock:
            return self._paused, self._ptt

    # ------------------------------------------------------------------ worker
    def _make_vad(self):
        try:
            from faster_whisper.vad import VadOptions, get_speech_timestamps
            opts = VadOptions(threshold=self.cfg.vad_threshold, min_speech_duration_ms=100,
                              min_silence_duration_ms=self.cfg.vad_min_silence_ms, speech_pad_ms=80)
            return get_speech_timestamps, opts
        except Exception as e:
            log.warning("Silero VAD unavailable (%s); using RMS gate", e)
            return None, None

    def _run(self) -> None:
        cfg = self.cfg
        buf = self._buf
        vad_fn, vad_opts = self._make_vad()
        seen_upto = buf.now() - 0.05
        speech_active = False
        win_start: float | None = None
        last_voice_end = -1e9
        utt_wall_start = 0.0
        last_partial_done = 0.0
        last_partial_text = ""
        was_paused = False
        ptt_recording = False
        ptt_start = 0.0
        ptt_last_partial = 0.0
        ptt_last_text = ""
        noise_floor: float | None = None

        def emit_partial(text: str) -> None:
            nonlocal last_partial_text
            if text != last_partial_text:
                last_partial_text = text
                try:
                    self.on_partial(text)
                except Exception as e:
                    log.debug("on_partial error: %s", e)

        def reset_normal(clear_text: bool = True) -> None:
            nonlocal speech_active, win_start, last_voice_end
            speech_active = False
            self._in_speech = False
            win_start = None
            last_voice_end = -1e9
            if clear_text:
                emit_partial("")

        while not self._stop.is_set():
            time.sleep(0.035)
            try:
                paused, ptt = self._flags()
                avail_start, avail_end = buf.bounds()
                now = buf.now()
                if now <= seen_upto:
                    continue

                # ---- push-to-talk: record from press to release, ignoring normal endpointing
                if ptt:
                    if not ptt_recording:
                        ptt_recording = True
                        self._in_speech = True
                        ptt_start = max(avail_start, now - 0.06)
                        ptt_last_partial = 0.0
                        ptt_last_text = ""
                        reset_normal(clear_text=False)
                        self._in_speech = True
                        try:
                            self.on_speech_start()
                        except Exception:
                            pass
                    seen_upto = now
                    if now - ptt_start >= 0.35 and (time.monotonic() - ptt_last_partial) >= cfg.partial_interval:
                        chunk = buf.read_time(ptt_start, now)
                        try:
                            txt = self._decode(chunk)
                        except Exception as e:
                            log.warning("partial decode failed: %s", e)
                            txt = ptt_last_text
                        ptt_last_text = txt
                        emit_partial(txt)
                        ptt_last_partial = time.monotonic()
                    if now - ptt_start > 45.0:
                        # safety cap: finalize and stop recording until the next press
                        chunk = buf.read_time(ptt_start, now)
                        try:
                            txt = self._decode(chunk)
                        except Exception as e:
                            log.warning("PTT final decode failed: %s", e)
                            txt = ""
                        if not txt:
                            txt = ptt_last_text
                        ptt_recording = False
                        self._in_speech = False
                        ptt_last_text = ""
                        emit_partial("")
                        if txt:
                            try:
                                self.on_utterance(txt, now - ptt_start)
                            except Exception as e:
                                log.warning("on_utterance error: %s", e)
                    continue

                if ptt_recording and not ptt:
                    # key was released -> final decode of the held window
                    ptt_recording = False
                    self._in_speech = False
                    end_t = now
                    chunk = buf.read_time(max(avail_start, ptt_start), end_t)
                    txt = ""
                    if now - ptt_start >= 0.22 and chunk.size >= int(0.15 * SR):
                        try:
                            txt = self._decode(chunk)
                        except Exception as e:
                            log.warning("PTT final decode failed: %s", e)
                    if not txt:
                        txt = ptt_last_text
                    ptt_last_text = ""
                    emit_partial("")
                    if txt:
                        try:
                            self.on_utterance(txt, now - ptt_start)
                        except Exception as e:
                            log.warning("on_utterance error: %s", e)
                    continue

                # ---- speaker-safe pause: discard mic audio while the assistant talks
                if paused:
                    if not was_paused:
                        reset_normal(clear_text=True)
                    was_paused = True
                    seen_upto = now
                    continue
                if was_paused and not paused:
                    was_paused = False
                    reset_normal(clear_text=True)
                    seen_upto = now
                    continue

                a0 = max(seen_upto, avail_start)
                a1 = now
                seen_upto = a1
                if a1 - a0 < 0.03:
                    continue

                # Quiet-chunk gate: AEC echo residue, fan noise and room rumble sit far
                # below real speech energy (~0.02-0.2 RMS). Skipping VAD on quiet 50 ms
                # chunks stops the mic from transcribing the assistant's own faint echo.
                gate_ok = buf.rms(a0, a1) >= cfg.min_speech_rms

                voiced_any = False
                first_voice = None
                chunk_voice_end = None

                if gate_ok and vad_fn is not None:
                    v0 = max(avail_start, a0 - 0.30)
                    chunk = buf.read_time(v0, a1)
                    if chunk.size >= int(0.20 * SR):
                        try:
                            segs = vad_fn(chunk, vad_opts)
                        except Exception as e:
                            log.warning("VAD failed (%s); switching to RMS gate", e)
                            vad_fn = None
                            segs = []
                        for seg in segs:
                            s_abs = v0 + seg["start"] / SR
                            e_abs = min(a1, v0 + seg["end"] / SR)
                            if e_abs <= a0:
                                continue
                            voiced_any = True
                            if first_voice is None:
                                first_voice = max(a0, s_abs)
                            chunk_voice_end = max(chunk_voice_end or -1e9, e_abs)
                if gate_ok and vad_fn is None:
                    chunk = buf.read_time(a0, a1)
                    n = (chunk.size // 320) * 320
                    if n >= 320:
                        frames = chunk[:n].reshape(-1, 320)
                        rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1) + 1e-12)
                        flags = []
                        for r in rms:
                            r = float(r)
                            if noise_floor is None:
                                # seed low so starting with loud speech doesn't raise the gate
                                noise_floor = min(r, 0.008)
                            if r < noise_floor * 1.6:
                                noise_floor += 0.06 * (r - noise_floor)
                            else:
                                noise_floor += 0.0005 * noise_floor
                            flags.append(r >= max(0.008, noise_floor * 2.6))
                        idx = [i for i, f in enumerate(flags) if f]
                        if idx:
                            voiced_any = True
                            first_voice = a0 + idx[0] * 320 / SR
                            chunk_voice_end = a0 + (idx[-1] + 1) * 320 / SR

                if voiced_any and chunk_voice_end is not None:
                    last_voice_end = max(last_voice_end, chunk_voice_end)

                # Only start on voice that is still present in the current audio; the
                # VAD window reaches 0.3 s back and can hold a stale click/echo segment.
                voice_recent = chunk_voice_end is not None and (a1 - chunk_voice_end) <= 0.15
                if not speech_active and voiced_any and voice_recent:
                    speech_active = True
                    self._in_speech = True
                    win_start = max(avail_start, (first_voice if first_voice is not None else a0) - 0.28)
                    utt_wall_start = time.monotonic()
                    last_partial_done = 0.0
                    last_partial_text = ""
                    try:
                        seg0 = max(avail_start, (first_voice if first_voice is not None else a0) - 0.04)
                        self._voiced_rms = float(buf.rms(seg0, now))
                    except Exception:
                        self._voiced_rms = 0.0
                    try:
                        self.on_speech_start()
                    except Exception as e:
                        log.debug("on_speech_start error: %s", e)

                if not speech_active:
                    continue

                assert win_start is not None
                # live partial transcript
                if now - win_start >= 0.32 and (time.monotonic() - last_partial_done) >= cfg.partial_interval:
                    chunk = buf.read_time(win_start, now)
                    try:
                        txt = self._decode(chunk)
                    except Exception as e:
                        log.warning("partial decode failed: %s", e)
                        txt = last_partial_text
                    emit_partial(txt)
                    last_partial_done = time.monotonic()

                silence = now - last_voice_end
                expired = (time.monotonic() - utt_wall_start) >= cfg.max_utterance
                if silence >= cfg.endpoint_silence or expired:
                    # final decode trims most trailing silence
                    end_t = min(now, last_voice_end + 0.30) if not expired else now
                    start_t = max(avail_start, win_start)
                    chunk = buf.read_time(start_t, max(end_t, start_t + 0.15))
                    txt = ""
                    try:
                        txt = self._decode(chunk)
                    except Exception as e:
                        log.warning("final decode failed: %s", e)
                    if not txt:
                        # never drop what was already clearly heard in the live caption
                        txt = last_partial_text
                    duration = now - win_start
                    reset_normal(clear_text=True)
                    if txt:
                        try:
                            self.on_utterance(txt, duration)
                        except Exception as e:
                            log.warning("on_utterance error: %s", e)
                    # Keep seen_upto at endpoint time: speech that started during the
                    # (blocking) final decode stays in the buffer and is processed next.
            except Exception as e:  # pragma: no cover
                log.warning("listener worker error: %s: %s", type(e).__name__, e)
                time.sleep(0.1)
