import pytest

from sky.routes import Routes, resolve


@pytest.fixture(autouse=True)
def worker(monkeypatch):
    monkeypatch.setenv("SKY_BRAIN", "text")
    monkeypatch.setenv("LIVEKIT_INFERENCE_API_KEY", "fake")
    monkeypatch.setenv("LIVEKIT_INFERENCE_API_SECRET", "fake")
    monkeypatch.setenv("SKY_INFERENCE_EXECUTOR_MODEL", "test/model")
    monkeypatch.delenv("SKY_INFERENCE", raising=False)


def test_routes(monkeypatch):
    assert resolve(None) == Routes()
    monkeypatch.setenv("SKY_INFERENCE", "0")
    assert resolve(None) == Routes()
    monkeypatch.setenv("SKY_INFERENCE", "1")
    all_routes = resolve(None)
    assert not all_routes.holo
    assert all(v.startswith("inference:") for v in all_routes.describe("flash", False).values())
    monkeypatch.setenv("SKY_INFERENCE", "once,brain")
    hybrid = resolve(None)
    assert hybrid.holo and hybrid.brain and not hybrid.stt
    assert hybrid.describe("flash", True)["repeat"] == "direct:holo"
    assert hybrid.describe("flash", False)["executor"] == "inference:test/model"


@pytest.mark.parametrize("value", ["once,executor", "stt,", "other", "brain,brain", "1,stt"])
def test_invalid(monkeypatch, value):
    monkeypatch.setenv("SKY_INFERENCE", value)
    with pytest.raises(ValueError, match="SKY_INFERENCE"):
        resolve(None)


def test_missing_pair_and_realtime(monkeypatch):
    monkeypatch.setenv("SKY_INFERENCE", "stt")
    monkeypatch.delenv("SKY_BRAIN")
    with pytest.raises(ValueError, match="SKY_BRAIN"):
        resolve(None)
    monkeypatch.delenv("LIVEKIT_INFERENCE_API_SECRET")
    events = []
    assert resolve(lambda kind, **kw: events.append(kw)) == Routes()
    assert events[0]["fallback"] == "direct"
