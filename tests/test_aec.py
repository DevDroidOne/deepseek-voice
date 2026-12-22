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
