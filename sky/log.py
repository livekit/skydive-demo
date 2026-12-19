import json
import time
from pathlib import Path


class EventLog:
    """Append-only JSONL timeline. Both processes run on one Mac, so wall clocks compare."""

    def __init__(self, path: str | None) -> None:
        self._f = None
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            self._f = open(path, "a", buffering=1)

    def __call__(self, kind: str, **kw) -> None:
        if self._f:
            self._f.write(json.dumps({"ts": time.time(), "kind": kind, **kw}, default=str) + "\n")
