import app.aec as aec


def test_headphone_detection_by_port_and_description(monkeypatch):
    def fake_pactl(*args, **kw):
        if args[:2] == ("list", "sinks"):
            return 0, (
                "Sink #1\n"
                "    Name: alsa_output.speaker\n"
                "    Description: Built-in Audio Analog Stereo\n"
                "    Active Port: analog-output-speaker\n"
                "Sink #2\n"
                "    Name: alsa_output.wired\n"
                "    Description: Built-in Audio Analog Stereo\n"
                "    Active Port: analog-output-headphones\n"
                "Sink #3\n"
                "    Name: alsa_output.usb\n"
                "    Description: USB Headset\n"
                "    Active Port: usb-output\n"
            )
        return 1, ""

    monkeypatch.setattr(aec, "_pactl", fake_pactl)
    assert aec._looks_like_headphones("alsa_output.speaker") is False
    assert aec._looks_like_headphones("alsa_output.wired") is True
    assert aec._looks_like_headphones("alsa_output.usb") is True
    assert aec._looks_like_headphones("bluez_output.AA_BB_CC_11_22") is True


def test_headphones_behind_easyeffects_skip_echo_cancel(monkeypatch):
    state = {"ee_paused": False, "resumed": 0, "loaded": []}
    outputs = {
        "alsa_input.mic": ("alsa_input.mic", "Mic"),
        "easyeffects_sink": ("easyeffects_sink", "EasyEffects"),
        "bluez_output.BT": ("bluez_output.BT", "Bluetooth Buds"),
    }

    def fake_pactl(*args, **kw):
        if args[0] == "get-default-source":
            return 0, "alsa_input.mic"
        if args[0] == "get-default-sink":
            return 0, "bluez_output.BT" if state["ee_paused"] else "easyeffects_sink"
        if args[:3] == ("list", "short", "sources"):
            return 0, "1\talsa_input.mic\tMic\n"
        if args[:3] == ("list", "short", "sinks"):
            lines = []
            if not state["ee_paused"]:
                lines.append("2\teasyeffects_sink\tEasyEffects")
            lines.append("3\tbluez_output.BT\tBluetooth Buds")
            return 0, "\n".join(lines) + "\n"
        if args[:3] == ("list", "short", "modules"):
            return 0, ""
        if args[0] == "load-module":
            state["loaded"].append(args)
            return 0, "42"
        if args[0] in ("set-default-source", "set-default-sink"):
            return 0, ""
        return 1, ""

    def pause_ee():
        state["ee_paused"] = True
        return True, True

    def resume_ee():
        state["resumed"] += 1
        state["ee_paused"] = False
        return True

    monkeypatch.setattr(aec, "_pactl", fake_pactl)
    monkeypatch.setattr(aec, "cleanup_stale", lambda **kw: None)
    monkeypatch.setattr(aec, "_effects_sink_present", lambda: not state["ee_paused"])
    monkeypatch.setattr(aec, "_pause_easyeffects", pause_ee)
    monkeypatch.setattr(aec, "_resume_easyeffects", resume_ee)

    ec = aec.EchoCancel()
    route = ec.start(enabled=True)
    assert route.headphones is True
    assert route.echo_cancel is False
    assert state["loaded"] == []
    assert state["ee_paused"] is False
    assert state["resumed"] == 1


import json

import pytest


@pytest.fixture
def fake_gsettings(monkeypatch):
    store = {
        (aec.EE_OUT_SCHEMA, aec.EE_OUT_DEVICE_KEY): "alsa_output.usb",
        (aec.EE_IN_SCHEMA, aec.EE_IN_DEVICE_KEY): "alsa_input.usb",
    }

    def get(schema, key):
        return store.get((schema, key), "")

    def put(schema, key, value):
        store[(schema, key)] = value
        return True

    monkeypatch.setattr(aec, "_gsettings_get", get)
    monkeypatch.setattr(aec, "_gsettings_set", put)
    return store


def _base_pactl(state):
    def fake_pactl(*args, **kw):
        if args[0] == "get-default-source":
            return 0, state["default_source"]
        if args[0] == "get-default-sink":
            return 0, state["default_sink"]
        if args[:3] == ("list", "short", "sources"):
            return 0, "1\talsa_input.usb\tMic\n"
        if args[:3] == ("list", "short", "sinks"):
            return 0, "2\talsa_output.usb\tSpeaker\n"
        if args[:3] == ("list", "short", "modules"):
            return 0, "\n".join(f"{m}\tmodule-echo-cancel\tsource_name=dsv_voice_mic" for m in state["modules"]) + "\n"
        if args[0] == "unload-module":
            state["unloaded"].append(args[1])
            return 0, ""
        if args[0] in ("set-default-source", "set-default-sink"):
            state["default_source" if args[0].endswith("source") else "default_sink"] = args[1]
            return 0, ""
        return 1, ""

    return fake_pactl


def test_cleanup_repairs_stale_ee_devices_without_state(monkeypatch, tmp_path, fake_gsettings):
    state = {"default_source": "alsa_input.usb", "default_sink": "alsa_output.usb",
             "modules": ["7"], "unloaded": []}
    fake_gsettings[(aec.EE_OUT_SCHEMA, aec.EE_OUT_DEVICE_KEY)] = "dsv_voice_sink"
    fake_gsettings[(aec.EE_IN_SCHEMA, aec.EE_IN_DEVICE_KEY)] = "dsv_voice_mic"
    monkeypatch.setattr(aec, "_pactl", _base_pactl(state))
    monkeypatch.setattr(aec, "STATE_FILE", tmp_path / "audio_route.json")
    resumed = []
    monkeypatch.setattr(aec, "_resume_easyeffects", lambda: resumed.append(1) or True)

    aec.cleanup_stale(restore=True)

    assert state["unloaded"] == ["7"]
    assert fake_gsettings[(aec.EE_OUT_SCHEMA, aec.EE_OUT_DEVICE_KEY)] == "alsa_output.usb"
    assert fake_gsettings[(aec.EE_IN_SCHEMA, aec.EE_IN_DEVICE_KEY)] == "alsa_input.usb"
    assert resumed == []


def test_cleanup_restores_saved_ee_devices_before_resume(monkeypatch, tmp_path, fake_gsettings):
    state_file = tmp_path / "audio_route.json"
    state_file.write_text(json.dumps({
        "source": "alsa_input.usb", "sink": "alsa_output.usb",
        "ee_paused": True, "ee_devices": {"output_device": "alsa_output.usb", "input_device": "alsa_input.usb"},
    }))
    state = {"default_source": "dsv_voice_mic", "default_sink": "dsv_voice_sink",
             "modules": ["7"], "unloaded": []}
    fake_gsettings[(aec.EE_OUT_SCHEMA, aec.EE_OUT_DEVICE_KEY)] = "dsv_voice_sink"
    fake_gsettings[(aec.EE_IN_SCHEMA, aec.EE_IN_DEVICE_KEY)] = "dsv_voice_mic"
    order = []

    def resume():
        order.append((state["default_source"], state["default_sink"],
                      fake_gsettings[(aec.EE_OUT_SCHEMA, aec.EE_OUT_DEVICE_KEY)]))
        return True

    monkeypatch.setattr(aec, "_pactl", _base_pactl(state))
    monkeypatch.setattr(aec, "STATE_FILE", state_file)
    monkeypatch.setattr(aec, "_resume_easyeffects", resume)

    aec.cleanup_stale(restore=True)

    assert state["unloaded"] == ["7"]
    assert order == [("alsa_input.usb", "alsa_output.usb", "alsa_output.usb")]
    assert fake_gsettings[(aec.EE_IN_SCHEMA, aec.EE_IN_DEVICE_KEY)] == "alsa_input.usb"
    assert not state_file.exists()


def test_start_saves_ee_devices_and_stop_repairs_them(monkeypatch, tmp_path, fake_gsettings):
    state_file = tmp_path / "audio_route.json"
    fake_gsettings[(aec.EE_OUT_SCHEMA, aec.EE_OUT_DEVICE_KEY)] = "alsa_output.usb"
    fake_gsettings[(aec.EE_IN_SCHEMA, aec.EE_IN_DEVICE_KEY)] = "alsa_input.usb"
    state = {"default_source": "alsa_input.usb", "default_sink": "easyeffects_sink",
             "modules": [], "unloaded": [], "loaded": []}

    def fake_pactl(*args, **kw):
        if args[0] == "load-module":
            state["loaded"].append(args)
            return 0, "9"
        if args[0] in ("set-default-source", "set-default-sink"):
            state["default_source" if args[0].endswith("source") else "default_sink"] = args[1]
            return 0, ""
        if args[:3] == ("list", "short", "sources"):
            return 0, "1\talsa_input.usb\tMic\n2\tdsv_voice_mic\tAEC\n"
        if args[:3] == ("list", "short", "sinks"):
            lines = ["2\talsa_output.usb\tSpeaker", "3\tdsv_voice_sink\tAEC"]
            if state["default_sink"] == "easyeffects_sink":
                lines.append("4\teasyeffects_sink\tEasyEffects")
            return 0, "\n".join(lines) + "\n"
        if args[:3] == ("list", "short", "modules"):
            return 0, ""
        if args[0] == "get-default-source":
            return 0, state["default_source"]
        if args[0] == "get-default-sink":
            return 0, state["default_sink"]
        return 1, ""

    def pause_ee():
        state["default_sink"] = "alsa_output.usb"
        return True, True

    def resume_ee():
        aec._repair_stale_ee_devices()
        state["default_sink"] = "easyeffects_sink"
        return True

    monkeypatch.setattr(aec, "_pactl", fake_pactl)
    monkeypatch.setattr(aec, "STATE_FILE", state_file)
    monkeypatch.setattr(aec, "_effects_sink_present", lambda: state["default_sink"] == "easyeffects_sink")
    monkeypatch.setattr(aec, "_pause_easyeffects", pause_ee)
    monkeypatch.setattr(aec, "_resume_easyeffects", resume_ee)
    monkeypatch.setattr(aec, "_looks_like_headphones", lambda name: False)
    monkeypatch.setattr(aec.time, "sleep", lambda s: None)

    ec = aec.EchoCancel()
    route = ec.start(enabled=True)
    assert route.echo_cancel is True
    saved = json.loads(state_file.read_text())
    assert saved["ee_devices"] == {"output_device": "alsa_output.usb", "input_device": "alsa_input.usb"}

    # Simulate EasyEffects having stored the AEC sink while the app was running.
    fake_gsettings[(aec.EE_OUT_SCHEMA, aec.EE_OUT_DEVICE_KEY)] = "dsv_voice_sink"
    fake_gsettings[(aec.EE_IN_SCHEMA, aec.EE_IN_DEVICE_KEY)] = "dsv_voice_mic"
    ec.stop()
    assert fake_gsettings[(aec.EE_OUT_SCHEMA, aec.EE_OUT_DEVICE_KEY)] == "alsa_output.usb"
    assert fake_gsettings[(aec.EE_IN_SCHEMA, aec.EE_IN_DEVICE_KEY)] == "alsa_input.usb"


def test_restore_audio_script_repairs_stale_ee_devices(monkeypatch, tmp_path, fake_gsettings, capsys):
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location("restore_audio", root / "scripts" / "restore_audio.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    state = {"default_source": "alsa_input.usb", "default_sink": "alsa_output.usb",
             "modules": [], "unloaded": []}
    fake_gsettings[(aec.EE_OUT_SCHEMA, aec.EE_OUT_DEVICE_KEY)] = "dsv_voice_sink"
    fake_gsettings[(aec.EE_IN_SCHEMA, aec.EE_IN_DEVICE_KEY)] = "dsv_voice_mic"
    monkeypatch.setattr(aec, "_pactl", _base_pactl(state))
    monkeypatch.setattr(aec, "STATE_FILE", tmp_path / "audio_route.json")

    assert mod.main() == 0
    assert fake_gsettings[(aec.EE_OUT_SCHEMA, aec.EE_OUT_DEVICE_KEY)] == "alsa_output.usb"
    assert fake_gsettings[(aec.EE_IN_SCHEMA, aec.EE_IN_DEVICE_KEY)] == "alsa_input.usb"
