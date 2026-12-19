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

# Words in a control's name that make pressing it hard to undo. Any length of name counts:
# "Confirm and pay now" is as much a payment as "Pay". Same syntax in Python and JavaScript.
RISKY_WORDS = (r"\b(send|post|publish|submit|confirm|pay|purchase|buy|order|checkout|check out|transfer|delete"
               r"|remove|erase|trash|unsubscribe|cancel subscription|sign[- ]?out|log[- ]?out)\b")


class NeedsOK(Exception):
    """The action would submit, send, buy or delete something; it needs the user's yes first.
    The message says exactly what would happen, and is what the user's yes approves."""


class DoublePress:
    """Fires on the second press within `window` seconds; a third press starts over."""

    def __init__(self, window: float = 1.0):
        self.window, self.last = window, None

    def press(self, ts: float) -> bool:
        fired = self.last is not None and ts - self.last <= self.window
        self.last = None if fired else ts
        return fired


class Backend(Protocol):
    async def start(self, on_frame: OnFrame, on_user_input: OnUserInput) -> None:
        """Begin capture. Call on_frame on every screen change (and at least once a second),
        and on_user_input for every real user mouse or key event ("stop" for Esc twice)."""

    async def execute(self, cmd: Command, allow: str | None = None) -> str:
        """Run one command and return a short result for the model. Raise on failure. Raise
        NeedsOK instead of a click or key that would submit, send, buy or delete, unless its
        description equals allow (the user said yes to exactly that)."""

    async def state(self) -> dict:
        """Facts for tests: url, title, scroll_y, form values, ..."""

    async def close(self) -> None: ...
