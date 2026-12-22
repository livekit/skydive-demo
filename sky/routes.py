import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Routes:
    brain: bool = False
    stt: bool = False
    executor: str = ""
    once: bool = False

    @property
    def holo(self) -> bool:
        return not self.executor or self.once

    def describe(self, brain_model: str, holo_ready: bool) -> dict:
        holo = "direct:holo" if holo_ready else "unavailable"
        return {
            "brain": ("inference:" if self.brain else "direct:") + brain_model,
            "stt": "inference:deepgram/nova-3" if self.stt else "direct:nova-3",
            "executor": f"inference:{self.executor}" if self.executor else holo,
            "repeat": holo if self.holo else f"inference:{self.executor}",
        }


def resolve(log) -> Routes:
    value = os.getenv("SKY_INFERENCE")
    if not value or value == "0":
        return Routes()
    stages = ["brain", "stt", "executor"] if value == "1" else value.split(",")
    selected = set(stages)
    if (selected - {"brain", "stt", "executor", "once"} or len(selected) != len(stages)
            or {"executor", "once"} <= selected):
        raise ValueError("invalid SKY_INFERENCE: use 0, 1 or a subset of brain,stt,executor (once replaces executor)")
    if not all(os.getenv("LIVEKIT_INFERENCE_API_" + part) for part in ("KEY", "SECRET")):
        log("inference_unavailable", reason="missing inference credentials", fallback="direct")
        return Routes()
    if os.getenv("SKY_BRAIN") != "text":
        raise ValueError("SKY_INFERENCE requires SKY_BRAIN=text")
    model = ""
    if selected & {"executor", "once"}:
        model = os.getenv("SKY_INFERENCE_EXECUTOR_MODEL") or "google/gemini-2.5-flash-lite"
    return Routes("brain" in selected, "stt" in selected, model, "once" in selected)


_at = 0  # which project key signs Inference requests now


def keys() -> list[tuple[str, str]]:
    return [(k, s) for n in ("", "_2", "_3", "_4")
            if (k := os.getenv("LIVEKIT_INFERENCE_API_KEY" + n)) and (s := os.getenv("LIVEKIT_INFERENCE_API_SECRET" + n))]


def use_key(client) -> tuple[str, str] | None:
    """Sign the client's next request with the current key: the SDK makes a fresh token from _opts on every chat."""
    ks = keys()
    if not ks:
        return None
    used = ks[_at % len(ks)]
    client._opts.api_key, client._opts.api_secret = used
    return used


def rotate(used, log=lambda *a, **k: None) -> bool:
    """After a 429 on `used`, move to the next key (Roy, 12-22: rotate when a key's quota runs out), once even when
    several calls hit it together. False when there is no other key to try."""
    global _at
    ks = keys()
    if len(ks) < 2:
        return False
    if used == ks[_at % len(ks)]:
        _at += 1
        log("inference_key_rotated", key=_at % len(ks))
    return True
