from app.assistant import Assistant
from app.config import Settings
from app.events import EventBus
from app.opencode import OpenCodeClient, ServiceInfo


class _Resp:
    def __init__(self, data):
        self._data = data
        self.status_code = 200
        self.content = b"{}"

    def json(self):
        return self._data


def _client(routes):
    c = OpenCodeClient(ServiceInfo(url="http://127.0.0.1:0", password="test"))

    def fake_request(method, path, **kw):
        if path in routes:
            value = routes[path]
            if isinstance(value, Exception):
                raise value
            return _Resp({"data": value})
        raise RuntimeError(f"unexpected path {path}")

    c._request = fake_request
    return c


def test_model_available_checks_provider_and_model():
    c = _client({
        "/api/provider": [{"id": "opencode-go"}],
        "/api/model": [{"providerID": "opencode-go", "id": "deepseek-v4.1-flash"}],
    })
    assert c.model_available("opencode-go", "deepseek-v4.1-flash") is True
    assert c.model_available("claude-agent", "sonnet") is False

    c2 = _client({
        "/api/provider": [{"id": "opencode-go"}, {"id": "claude-agent"}],
        "/api/model": [{"providerID": "opencode-go", "id": "deepseek-v4.1-flash"}],
    })
    assert c2.model_available("claude-agent", "sonnet") is False

    c3 = _client({
        "/api/provider": [{"id": "claude-agent"}],
        "/api/model": [{"providerID": "claude-agent", "id": "sonnet"}],
    })
    assert c3.model_available("claude-agent", "sonnet") is True


def test_drawing_falls_back_to_flash_when_sonnet_unavailable():
    bus = EventBus()
    bus.keep_log = True
    a = Assistant(bus, Settings())
    a._sonnet_available = False
    a._visual_worker = lambda jid: None
    jid = a._create_visual_job("draw a triangle with labels", None, "sonnet")
    job = a.visual_jobs[jid]
    assert job["tier"] == "balanced"
    assert "Flash" in job["model_label"]
    assert "Flash" in job["fallback_notice"]
    toasts = [p.get("text", "") for _, ev, p in bus.log if ev == "toast"]
    assert any("Flash" in t for t in toasts)


def test_drawing_keeps_sonnet_when_available():
    a = Assistant(EventBus(), Settings())
    a._sonnet_available = True
    a._visual_worker = lambda jid: None
    jid = a._create_visual_job("draw a triangle", None, "sonnet")
    job = a.visual_jobs[jid]
    assert job["tier"] == "sonnet"
    assert "Sonnet" in job["model_label"]
    assert job["fallback_notice"] == ""
