"""PipeWire echo cancellation for open-mic barge-in.

We load `module-echo-cancel` with the WebRTC canceller and temporarily make
its virtual source/sink the defaults. EasyEffects (when running as the normal
background service) sits in front of every playback stream and would loop the
AEC playback back into its own sink, so it is paused for the duration of the
session and restarted when the companion exits. The user's original audio
devices and EasyEffects are restored on quit; a small state file lets the next
launch (or scripts/restore_audio.py) recover after a hard kill.
"""
from __future__ import annotations

import atexit
import json
import logging
import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import DATA_DIR

log = logging.getLogger("dsv.aec")

AEC_SOURCE = "dsv_voice_mic"
AEC_SINK = "dsv_voice_sink"
STATE_FILE = DATA_DIR / "audio_route.json"
EE_SINK = "easyeffects_sink"


@dataclass
class AudioRoute:
    echo_cancel: bool = False
    mic_source: str | None = None       # exact Pulse/PipeWire source name, None = default
    sink: str | None = None             # exact Pulse/PipeWire sink name, None = default
    module_id: str | None = None
    source_master: str = ""
    sink_master: str = ""
    message: str = ""
    ee_paused: bool = False             # we paused EasyEffects while running
    headphones: bool = False            # headphones/Bluetooth output: no AEC needed, barge-in ready


def _pactl(*args: str, timeout: float = 8.0) -> tuple[int, str]:
    try:
        out = subprocess.run(["pactl", *args], text=True, capture_output=True, timeout=timeout)
        return out.returncode, (out.stdout + out.stderr).strip()
    except Exception as e:
        return 1, str(e)


def _get_default(kind: str) -> str:
    code, out = _pactl("get-default-source" if kind == "source" else "get-default-sink")
    return out.strip() if code == 0 else ""


def _set_default(kind: str, name: str) -> bool:
    code, _ = _pactl("set-default-source" if kind == "source" else "set-default-sink", name)
    return code == 0


def _short_list(kind: str) -> list[tuple[str, str]]:
    """[(name, description)] for sources/sinks from `pactl list short`."""
    code, out = _pactl("list", "short", kind)
    if code != 0:
        return []
    names: list[tuple[str, str]] = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            names.append((parts[1], parts[2] if len(parts) > 2 else ""))
    return names


def _module_ids_matching(needles: tuple[str, ...]) -> list[str]:
    code, out = _pactl("list", "short", "modules")
    if code != 0:
        return []
    ids: list[str] = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            parts = line.split(None, 2)
        if len(parts) < 2:
            continue
        mid, mod = parts[0], parts[1]
        rest = " ".join(parts[2:])
        if mod == "module-echo-cancel" and any(n in rest for n in needles):
            ids.append(mid)
    return ids


# --------------------------------------------------------------------------- EasyEffects device settings
EE_OUT_SCHEMA = "com.github.wwmm.easyeffects.streamoutputs"
EE_IN_SCHEMA = "com.github.wwmm.easyeffects.streaminputs"
EE_OUT_DEVICE_KEY = "output-device"
EE_IN_DEVICE_KEY = "input-device"


def _gsettings(*args: str, timeout: float = 5.0) -> tuple[int, str]:
    try:
        out = subprocess.run(["gsettings", *args], text=True, capture_output=True, timeout=timeout)
        return out.returncode, (out.stdout + out.stderr).strip()
    except Exception as e:
        return 1, str(e)


def _gsettings_get(schema: str, key: str) -> str:
    code, out = _gsettings("get", schema, key)
    if code != 0:
        return ""
    val = out.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
        val = val[1:-1]
    return val


def _gsettings_set(schema: str, key: str, value: str) -> bool:
    code, _ = _gsettings("set", schema, key, value)
    return code == 0


def _is_stale_device(name: str) -> bool:
    return name.startswith("dsv_voice_")


def _ee_device_settings() -> dict[str, str]:
    return {
        "output_device": _gsettings_get(EE_OUT_SCHEMA, EE_OUT_DEVICE_KEY),
        "input_device": _gsettings_get(EE_IN_SCHEMA, EE_IN_DEVICE_KEY),
    }


def _repair_stale_ee_devices(saved: dict[str, Any] | None = None) -> None:
    """Point EasyEffects' stored devices back at real devices when they are stale dsv_voice_*."""
    ee_saved = (saved or {}).get("ee_devices") or {}
    pairs = (
        (EE_OUT_SCHEMA, EE_OUT_DEVICE_KEY, str(ee_saved.get("output_device", "")), "sink"),
        (EE_IN_SCHEMA, EE_IN_DEVICE_KEY, str(ee_saved.get("input_device", "")), "source"),
    )
    for schema, key, saved_val, kind in pairs:
        cur = _gsettings_get(schema, key)
        if not _is_stale_device(cur):
            continue
        target = saved_val if saved_val and not _is_stale_device(saved_val) else _get_default(kind)
        if target:
            _gsettings_set(schema, key, target)


def _source_exists(name: str) -> bool:
    return any(n == name for n, _ in _short_list("sources"))


def _sink_exists(name: str) -> bool:
    return any(n == name for n, _ in _short_list("sinks"))


# --------------------------------------------------------------------------- EasyEffects pause/resume
def _ee_processes() -> tuple[list[int], list[int]]:
    """Return (background-service pids, other/GUI pids) for EasyEffects."""
    service: list[int] = []
    gui: list[int] = []
    try:
        entries = list(Path("/proc").iterdir())
    except Exception:
        return service, gui
    for p in entries:
        if not p.name.isdigit():
            continue
        try:
            raw = (p / "cmdline").read_bytes()
        except Exception:
            continue
        if not raw:
            continue
        argv = [x.decode("utf-8", "replace") for x in raw.split(b"\0") if x]
        if not argv or os.path.basename(argv[0]) != "easyeffects":
            continue
        try:
            pid = int(p.name)
        except ValueError:
            continue
        if "--gapplication-service" in argv:
            service.append(pid)
        else:
            gui.append(pid)
    return service, gui


def _effects_sink_present() -> bool:
    return any(n == EE_SINK or "easyeffects" in n.lower() for n, _ in _short_list("sinks"))


def _looks_like_headphones(sink_name: str) -> bool:
    """True for Bluetooth headsets and wired outputs on a headphone/headset port.

    With headphones there is no speaker echo reaching the mic, so echo cancellation
    is unnecessary and open-mic voice barge-in can stay enabled without pausing
    EasyEffects or switching devices.
    """
    if not sink_name:
        return False
    low = sink_name.lower()
    if low.startswith("bluez_output"):
        return True
    code, out = _pactl("list", "sinks")
    if code != 0:
        return False
    in_block = False
    desc = ""
    for line in out.splitlines():
        s = line.strip()
        if line.startswith("Sink #"):
            in_block = False
            desc = ""
            continue
        if s == f"Name: {sink_name}":
            in_block = True
            continue
        if not in_block:
            continue
        low = s.lower()
        if low.startswith("active port:"):
            port = s.split(":", 1)[1].strip().lower()
            if ("headphone" in port) or ("headset" in port):
                return True
        elif low.startswith("description:") or low.startswith("device.description"):
            desc += " " + low
    # fall back to the device description for USB/Bluetooth headsets whose
    # active port is generic (e.g. "analog-output" or "usb-output")
    return any(w in desc for w in ("headphone", "headset", "earbud", "earphone", "buds"))


def _pause_easyeffects() -> tuple[bool, bool]:
    """Stop the EasyEffects background service if it is hijacking stream routing.

    Returns (success, attempted). We never kill an EasyEffects GUI window.
    """
    service, gui = _ee_processes()
    if not service:
        return False, False
    if gui:
        log.info("EasyEffects GUI is open; not pausing it automatically")
        return False, False
    log.info("Pausing EasyEffects service (pids=%s) for echo cancellation", service)
    for pid in service:
        try:
            os.kill(pid, signal.SIGTERM)
        except Exception:
            pass
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if not _ee_processes()[0]:
            break
        time.sleep(0.12)
    still, _ = _ee_processes()
    if still:
        for pid in still:
            try:
                os.kill(pid, signal.SIGKILL)
            except Exception:
                pass
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and _ee_processes()[0]:
            time.sleep(0.08)
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline and _sink_exists(EE_SINK):
        time.sleep(0.1)
    ok = (not _ee_processes()[0]) and (not _sink_exists(EE_SINK))
    if not ok:
        log.warning("EasyEffects did not pause cleanly (procs=%s sink=%s)", _ee_processes()[0], _sink_exists(EE_SINK))
    return ok, True


def _resume_easyeffects() -> bool:
    """Restart EasyEffects in the background and wait for its virtual sink."""
    _repair_stale_ee_devices()
    service, gui = _ee_processes()
    if service or gui:
        # already running; give the sink a moment if it is still starting
        for _ in range(20):
            if _sink_exists(EE_SINK):
                return True
            time.sleep(0.15)
        return True
    exe = shutil.which("easyeffects") or "/usr/bin/easyeffects"
    log.info("Restarting EasyEffects service")
    try:
        subprocess.Popen(
            [exe, "--gapplication-service"], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
    except Exception as e:
        log.warning("could not restart EasyEffects: %s", e)
        return False
    deadline = time.monotonic() + 7.0
    while time.monotonic() < deadline:
        if _sink_exists(EE_SINK):
            return True
        time.sleep(0.15)
    svc, gui = _ee_processes()
    ok = bool(svc or gui)
    if not ok:
        log.warning("EasyEffects restart failed or timed out")
    return ok


# --------------------------------------------------------------------------- recovery
def cleanup_stale(*, restore: bool = True) -> None:
    """Undo a previous run's echo-cancel routing (safe to call anytime)."""
    saved: dict[str, Any] = {}
    try:
        saved = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        saved = {}

    if restore:
        src_orig = saved.get("source", "")
        snk_orig = saved.get("sink", "")
        if _get_default("source") == AEC_SOURCE:
            if src_orig and _source_exists(src_orig):
                _set_default("source", src_orig)
            else:
                cand = next((n for n, _ in _short_list("sources")
                             if not n.endswith(".monitor") and not n.startswith("dsv_voice_") and "echo" not in n.lower()), "")
                if cand:
                    _set_default("source", cand)
        if _get_default("sink") == AEC_SINK:
            if snk_orig and _sink_exists(snk_orig):
                _set_default("sink", snk_orig)
            else:
                cand = next((n for n, _ in _short_list("sinks")
                             if not n.startswith("dsv_voice_") and "echo" not in n.lower()), "")
                if cand:
                    _set_default("sink", cand)

    ids = set(_module_ids_matching((f"source_name={AEC_SOURCE}", f"sink_name={AEC_SINK}")))
    if saved.get("module_id"):
        ids.add(str(saved["module_id"]))
    for mid in ids:
        _pactl("unload-module", mid)

    if restore:
        # Restore EasyEffects' own device settings, or at least replace stale
        # dsv_voice_* values with the real devices, before EE is restarted.
        _repair_stale_ee_devices(saved)

    if restore and saved.get("ee_paused"):
        ok = _resume_easyeffects()
        if ok:
            try:
                STATE_FILE.unlink(missing_ok=True)
            except Exception:
                pass
        else:
            log.warning("could not resume EasyEffects; run scripts/restore_audio.py")
    else:
        try:
            STATE_FILE.unlink(missing_ok=True)
        except Exception:
            pass


def _save_state(data: dict[str, Any]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


class EchoCancel:
    def __init__(self, *, mic_master: str = "", sink_master: str = "") -> None:
        self.requested_source = (mic_master or "").strip()
        self.requested_sink = (sink_master or "").strip()
        self.route = AudioRoute()
        self._active = False
        self._atexit_registered = False

    def start(self, enabled: bool = True) -> AudioRoute:
        cleanup_stale()
        if not enabled:
            self.route = AudioRoute(
                echo_cancel=False,
                mic_source=self.requested_source or None,
                sink=self.requested_sink or None,
                message="Echo cancellation off — use headphones for hands-free barge-in.",
            )
            self._active = False
            return self.route

        src = self.requested_source or _get_default("source")
        snk = self.requested_sink or _get_default("sink")

        def fallback(msg: str) -> AudioRoute:
            self.route = AudioRoute(
                echo_cancel=False,
                mic_source=self.requested_source or None,
                sink=self.requested_sink or None,
                message=msg,
            )
            self._active = False
            return self.route

        if not src or not snk:
            return fallback("No audio input/output found — check PipeWire/PulseAudio.")
        if src.startswith("dsv_voice_") or snk.startswith("dsv_voice_"):
            return fallback("Audio devices were left in an unexpected state; using system defaults.")
        if not _source_exists(src):
            return fallback(f"Microphone source not found: {src}")
        if not _sink_exists(snk):
            return fallback(f"Output sink not found: {snk}")

        # Headphones/Bluetooth: no speaker echo, so skip AEC (and leave EasyEffects
        # alone) and let open-mic voice barge-in work directly.
        if _looks_like_headphones(snk):
            self._active = False
            self.route = AudioRoute(
                echo_cancel=False, mic_source=self.requested_source or None,
                sink=self.requested_sink or None, headphones=True,
                source_master=src, sink_master=snk,
                message="Headphones detected — echo cancellation isn't needed; voice barge-in is ready.",
            )
            log.info("Headphone output detected (%s): direct playback, barge-in enabled", snk)
            return self.route

        ee_paused = False
        ee_devices = _ee_device_settings() if _effects_sink_present() else {}
        if _effects_sink_present():
            ok, attempted = _pause_easyeffects()
            if not attempted:
                return fallback("EasyEffects is running and can't be paused for echo cancellation. Playing directly through it instead.")
            if not ok or _effects_sink_present():
                if attempted:
                    _repair_stale_ee_devices({"ee_devices": ee_devices})
                    _resume_easyeffects()
                return fallback("EasyEffects could not be paused cleanly for echo cancellation. Playing directly through it instead.")
            ee_paused = True
            # After EE leaves, re-check the physical devices (defaults should be unchanged).
            if not self.requested_source:
                src = _get_default("source") or src
            if not self.requested_sink:
                snk = _get_default("sink") or snk
            # Defaults may still point at the removed EasyEffects sink/source; pick a real one.
            if not _source_exists(src):
                src = next((n for n, _ in _short_list("sources")
                            if not n.endswith(".monitor") and not n.startswith("dsv_voice_")
                            and "echo" not in n.lower() and n != "easyeffects_source"), src)
            if not _sink_exists(snk):
                snk = next((n for n, _ in _short_list("sinks")
                            if not n.startswith("dsv_voice_") and "easyeffects" not in n.lower()), snk)
            # EE often hides the real output behind easyeffects_sink: now that it is gone,
            # re-check headphones (BT/wired) before loading echo cancellation.
            if _looks_like_headphones(snk):
                _repair_stale_ee_devices({"ee_devices": ee_devices})
                _resume_easyeffects()
                self._active = False
                self.route = AudioRoute(
                    echo_cancel=False, mic_source=self.requested_source or None,
                    sink=self.requested_sink or None, headphones=True,
                    source_master=src, sink_master=snk,
                    message="Headphones detected — echo cancellation isn't needed; voice barge-in is ready.",
                )
                log.info("Headphone output detected after pausing EasyEffects (%s): direct playback, barge-in enabled", snk)
                return self.route
            if not _source_exists(src) or not _sink_exists(snk):
                if ee_paused:
                    _repair_stale_ee_devices({"ee_devices": ee_devices})
                    _resume_easyeffects()
                return fallback("No usable microphone or output device was found after pausing EasyEffects.")

        # Record originals before touching any device so a crash is recoverable.
        _save_state({"source": src, "sink": snk, "ee_paused": ee_paused, "ee_devices": ee_devices})

        module_id = ""

        def abort(message: str) -> AudioRoute:
            if module_id:
                _pactl("unload-module", module_id)
            if _get_default("source") == AEC_SOURCE:
                _set_default("source", src)
            if _get_default("sink") == AEC_SINK:
                _set_default("sink", snk)
            try:
                STATE_FILE.unlink(missing_ok=True)
            except Exception:
                pass
            if ee_paused:
                _repair_stale_ee_devices({"ee_devices": ee_devices})
                _resume_easyeffects()
            return fallback(message)

        cmd = [
            "pactl", "load-module", "module-echo-cancel",
            f"source_name={AEC_SOURCE}", f"sink_name={AEC_SINK}",
            f"source_master={src}", f"sink_master={snk}",
            "rate=48000", "channels=2", "aec_method=webrtc",
        ]
        try:
            res = subprocess.run(cmd, text=True, capture_output=True, timeout=10)
        except Exception as e:
            return abort(f"Echo cancellation unavailable ({e}).")
        module_id = (res.stdout or "").strip().splitlines()[-1].strip() if res.stdout.strip() else ""
        if res.returncode != 0 or not module_id.isdigit():
            detail = (res.stderr or res.stdout or "pactl failed").strip()[:160]
            module_id = ""
            return abort(f"Echo cancellation unavailable ({detail}).")

        ok_src = _set_default("source", AEC_SOURCE)
        ok_snk = _set_default("sink", AEC_SINK)
        time.sleep(0.35)
        if not (ok_src and ok_snk and _get_default("source") == AEC_SOURCE and _get_default("sink") == AEC_SINK):
            return abort("Echo cancellation module loaded, but routing could not be applied.")

        _save_state({
            "source": src, "sink": snk, "module_id": module_id,
            "aec_source": AEC_SOURCE, "aec_sink": AEC_SINK, "ee_paused": ee_paused,
            "ee_devices": ee_devices,
        })
        self._active = True
        msg = ("Echo cancellation active (PipeWire WebRTC; EasyEffects paused while running)."
               if ee_paused else "Echo cancellation active (PipeWire WebRTC).")
        self.route = AudioRoute(
            echo_cancel=True, mic_source=AEC_SOURCE, sink=AEC_SINK, module_id=module_id,
            source_master=src, sink_master=snk, message=msg, ee_paused=ee_paused,
        )
        if not self._atexit_registered:
            atexit.register(self._on_exit)
            self._atexit_registered = True
        log.info("Echo cancel active: mic=%s sink=%s module=%s ee_paused=%s", src, snk, module_id, ee_paused)
        return self.route

    def stop(self) -> None:
        if not self._active and not STATE_FILE.exists():
            return
        self._active = False
        try:
            cleanup_stale(restore=True)
        except Exception as e:
            log.warning("Echo cancel cleanup failed: %s", e)
        log.info("Echo cancel stopped; original audio devices restored")

    def _on_exit(self) -> None:
        try:
            self.stop()
        except Exception:
            pass
