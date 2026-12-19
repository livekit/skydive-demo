"""What the computer client needs from a screen + input backend (browser or desktop)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from PIL import Image

from .protocol import Command


@dataclass
class Frame:
    image: Image.Image  # RGB, exactly what the model will see
    capture_ts: float  # wall clock seconds


OnFrame = Callable[[Frame], Awaitable[None]]
OnUserInput = Callable[[str, float], Awaitable[None]]  # (kind, ts); kind "input" or "stop"

# Words on a control that make clicking it hard to undo.
RISKY_WORDS = r"\b(send|submit|buy|pay|order|delete|confirm|purchase|checkout)\b"


class NeedsOK(Exception):
    """The command would submit, send, buy or delete something; it needs the user's yes first."""


class Backend(Protocol):
    async def start(self, on_frame: OnFrame, on_user_input: OnUserInput) -> None:
        """Begin capture. Call on_frame on every screen change (and at least once a second),
        and on_user_input for every real user mouse or key event ("stop" for Esc twice)."""

    async def execute(self, cmd: Command, guard: bool = False) -> str:
        """Run one command and return a short result for the model. Raise on failure. With guard,
        raise NeedsOK instead of a click or Enter that would submit, send, buy or delete."""

    async def state(self) -> dict:
        """Facts for tests: url, title, scroll_y, form values, ..."""

    async def close(self) -> None: ...
