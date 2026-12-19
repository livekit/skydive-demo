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
# "Confirm and pay now" is as much a payment as "Pay". Japanese and Chinese ones too (pages here
# often come in Japanese), which have no word boundaries. Same syntax in Python and JavaScript.
RISKY_WORDS = (r"\b(send|post|publish|submit|confirm|pay|purchase|buy|order|checkout|check out|transfer|delete"
               r"|remove|erase|trash|unsubscribe|cancel subscription|sign[- ]?out|log[- ]?out)\b"
               r"|送信|发送|發送|投稿|发布|發佈|发表|發表|提交|提出|確定|確認|确认|支払|支付|付款|購入|购买|購買|注文|下单|下單"
               r"|订购|訂購|送金|振込|转账|轉帳|削除|删除|刪除|消去|ゴミ箱|退会|解約|退订|ログアウト|サインアウト|退出登录|登出"
               r"|\b(donat\w*|withdraw\w*|deposit|refund|subscribe|book|booking|reserve|bid|reply|tweet|retweet|repost|share"
               r"|discard|clear (all|history|data|cache|cookies|everything|chat|conversation|inbox|cart)|archive|invite|vote"
               r"|block|report|spam|sign(?![- ]?(in|up|on)\b))\b"
               r"|🗑|🚮|\uf1f8|\uf2ed|\uf014|寄付|捐|退款|订阅|訂閱|購読|预订|預訂|予約|回复|回覆|返信|分享|共有|存档|アーカイブ|清除"
               r"|丢弃|破棄|签署|署名|出金|提现|提款|入札|出价")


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
