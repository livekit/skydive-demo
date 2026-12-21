"""What the computer client needs from a screen + input backend (browser or desktop)."""

from __future__ import annotations

import re
import unicodedata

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
# Beyond submit, send, buy and delete: controls that give money or access away, book, bid, reply,
# post, share, merge, approve, end an account or a membership, or throw something away, which
# verifiers 3 and 4 got through as plain buttons, and the wastebasket glyphs of icon-only delete
# buttons (emoji, and Font Awesome's private-use ones). A "re" in front or "payment" is the same act
# ("Resend", "Make payment"), and so is a price on a control ("Get – $4.99").
RISKY_WORDS = (r"\b(re-?)?(send|post|publish|submit|confirm|pay|payments?|purchase|buy|order|checkout|check out|transfer|delete"
               r"|remove|erase|trash|unsubscribe|cancel subscription|sign[- ]?out|log[- ]?out)\b"
               r"|送信|发送|發送|投稿|发布|發佈|发表|發表|提交|提出|確定|確認|确认|支払|支付|付款|購入|购买|購買|注文|下单|下單"
               r"|订购|訂購|送金|振込|转账|轉帳|削除|删除|刪除|消去|ゴミ箱|退会|解約|退订|ログアウト|サインアウト|退出登录|登出"
               r"|\b(re-?)?(donat\w*|withdraw\w*|deposit|refund|subscribe|book|booking|reserve|bid|reply|tweet|retweet|repost|share"
               r"|discard|clear (all|history|data|cache|cookies|everything|chat|conversation|inbox|cart)|archive|invite|vote"
               r"|block|report|spam|sign(?![- ]?(in|up|on)\b))\b"
               r"|\b(re-?)?(merge|approve|accept|agree|forward|deactivate|terminate|sell|upgrade|downgrade|renew|tip|grant|authori[sz]e"
               r"|allow|revoke|redeem|deploy|revert|roll ?back|unfollow|unfriend|kick|ban|call|dial|destroy|wipe|purge"
               r"|uninstall|shut ?down|go live|resign|cash ?out|wire|charge|bet|wager|trade|invest|reset|overwrite|replace"
               r"|restore|restart|reboot|format( the)? (disk|drive|card|device)|install|disable|force[- ]push|hang up|run|proceed|(start|begin)( \w+)? trial"
               r"|top ?up|liquidate|stake|swap|rent|pledge|settle|finali[sz]e|commit|execute|refill|enroll|unpublish|disconnect"
               r"|unlink|unmatch|retract|void|nuke|drop (table|database)"
               r"|join( the| this)? (meeting|call|video|room|webinar|stream)|close (issue|ticket|pull request|pr|poll)"
               r"|leave( (this|the))? (group|chat|channel|team|meeting|call|server|organi[sz]ation|workspace|conversation)"
               r"|make( \w+)? (public|private)|empty( the)? (bin|trash|recycle bin|cart)|close( my| your| the)? account)\b"
               r"|[$€£¥₹]\s?\d|🗑|🚮|\uf1f8|\uf2ed|\uf014|寄付|捐|退款|订阅|訂閱|購読|预订|預訂|予約|回复|回覆|返信|分享|共有|存档|アーカイブ|清除"
               r"|丢弃|破棄|签署|署名|出金|提现|提款|入札|出价|マージ|承認|同意|転送|売却|アップグレード|許可|合并|合併|批准|接受"
               r"|转发|轉發|卖出|賣出|出售|升级|升級|授权|授權|打赏|退群|注销|註銷")
# Cyrillic and Greek letters drawn like Latin ones: "Dеlete" with a Cyrillic е reads as Delete.
LOOKALIKES = dict(zip("аеорсухіјѕԁһӏԛԝАВЕКМНОРСТХУІЈЅαοενρτικχυΑΒΕΖΗΙΚΜΝΟΡΤΥΧı",
                      "aeopcyxijsdhlqwABEKMHOPCTXYIJSaoevptikxuABEZHIKMNOPTYXi"))
_LOOK = str.maketrans(LOOKALIKES)


def fold(s: str) -> str:
    """What a label reads as: invisible format characters (U+2063, soft hyphens) gone, full-width and
    styled letters made plain, accents on Latin letters and look-alikes dropped (as GATE_JS's fold)."""
    s = "".join(c for c in s if unicodedata.category(c) != "Cf")
    s = re.sub(r"(?<=[A-Za-z])[\u0300-\u036f]+", "", unicodedata.normalize("NFKD", s))
    return unicodedata.normalize("NFKC", s).translate(_LOOK)


# What a model says it clicks by point or id ("the trash icon", Holo's reading of it, or the executor's goal),
# which counts where what the click hits has no name of its own: an icon-only button. Only words for throwing
# away, sending or paying count, as "the forward arrow" or "the reply button" said of a calendar's arrow or a
# composer must not ask.
DESCRIBED_RISKY = (r"\b(delete|trash|bin|garbage|wastebasket|remove|erase|discard|destroy|send|submit|post|publish|pay|buy"
                   r"|purchase|checkout|order|transfer|unsubscribe|sign ?out|log ?out)\b|🗑")


def described_risk(desc: str | None) -> str | None:
    return f'click "{desc}"' if desc and re.search(DESCRIBED_RISKY, fold(desc), re.IGNORECASE) else None


# What the executor's model may read an icon with no name as where a click on it is harmless: formatting, editing
# tools an undo takes back, arrows and paging, zoom, media playback, search, a menu, settings or help, a picture, and
# closing or collapsing a panel. Anything else it reads asks the user first, and so does an icon it could not read:
# the model names the picture, not the act ("shopping cart", "dollar sign", "share", "power button", and "mute" for
# a bell that unsubscribed, verify7), and a picture says nothing of what a page made it do. Not on the list: an up
# arrow (a chat's send, an upvote) and a repeat or loop (a repost).
HARMLESS_ICON = (
    r"((the|an?) )?("
    r"bold|italics?|underline|strike ?through|font( size| colou?r)?|text( size| colou?r| style)?|highlight(er)?|colou?r( picker)?"
    r"|(align|alignment|justify)( left| right| center| centre)?|(left|right|center|centre) align(ment)?|bullet(ed)? list|bullets"
    r"|numbered list|list|indent|outdent|quote|code|heading|paragraph|superscript|subscript|link|chain|hyperlink"
    r"|cut|scissors|copy|paste|clipboard|crop|rotate|flip|undo|redo|edit|pencil"
    r"|(left|right|back|next|previous|prev)( arrow| chevron| caret)?|forward (arrow|chevron)|chevron|caret"
    r"|(drop ?down|expand|collapse)( arrow)?|(next|previous|prev|last) (month|week|day|year|page|slide|image|photo|track|song)"
    r"|first|last|home|zoom( in| out)?|magnif\w*( glass)?|search|find|(exit )?full ?screen"
    r"|play|pause|play/pause|rewind|fast forward|skip|shuffle|volume( up| down)?|captions|subtitles"
    r"|close|x|cross|(hamburger )?menu|more( options)?|((three|3) )?((vertical|horizontal) )?dots|ellipsis|kebab( menu)?|options"
    r"|settings|gear|cog|preferences|filters?|sort|help|info(rmation)?|question mark|grid( view)?|list view|layout|sidebar"
    r"|image|picture|photo|thumbnail|video|avatar|profile|logo|calendar|clock|emoji|smiley|eye|show|hide|visibility|preview"
    r")( icon| button| symbol| sign| tool)?")
# A close or an x in a row of a list or table may take the row away: it asks.
CLOSES = r"((the|an?) )?(close|x|cross)( icon| button| symbol| sign)?"
# What a click on a canvas may also be read as and run: a drawing app's blank area, a drawn shape, or text being typed
# (Excalidraw: the text tool, then a click on the canvas). Only on a canvas: an icon read as blank or as an arrow asks.
DRAWN = (
    r"((the|an?) )?("
    r"((blank|empty|plain|white|light|gray|grey|dotted|grid|lined) ?)+(area|space|canvas|background|page|paper|board|region)?"
    r"|canvas|whiteboard|drawing area|nothing"
    r"|((red|blue|green|black|gray|grey|hand[- ]?drawn|drawn|outlined|dashed|thin|thick|small|large) )*"
    r"(rectangle|square|box|circle|ellipse|oval|triangle|diamond|line|arrow|curve|stroke|sketch|drawing|shape|scribble"
    r"|doodle|clock( face| hand)?|tick marks?)"
    r"|text|text box|text cursor|cursor|caret|typing"
    r")")


# A keyboard shortcut a control shows in its name, at its start or end: "N or R New Game" (play2048, 12-21),
# "Underline (⌘U)", "Send (⌘Enter)", "Ctrl+K Search". A label matches the name without it. A single key alone at
# either end counts only in brackets or in a list of keys ("A Tale of Two Cities" keeps its "A"). Same syntax in
# Python and JavaScript, to be used ignoring case.
_MOD = r"(?:[⌘⌥⇧⌃]\s*|(?:cmd|command|ctrl|control|alt|option|opt|shift|meta|win|super|fn)\s*\+\s*)"
_NAME = (r"(?:enter|return|esc|escape|tab|space|delete|del|backspace|home|end|page ?up|page ?down|up|down|left|right"
         r"|f[1-9][0-9]?|[a-z0-9]|[^\sa-z0-9()\[\]])")
_KEY = rf"{_MOD}*{_NAME}"
_MORE = rf"(?:(?:\s+or\s+|\s*[,/]\s*){_KEY})*"
_HINT = rf"(?:[(\[]\s*{_KEY}{_MORE}\s*[)\]]|{_MOD}+{_NAME}{_MORE}|{_KEY}(?:\s+or\s+{_KEY})+)"
KEY_HINT = rf"^\s*{_HINT}\s+|\s+{_HINT}\s*$"


def unhint(name: str) -> str:
    return re.sub(KEY_HINT, "", name, flags=re.IGNORECASE) or name


# What the executor's model reads where a click would land on nothing: the mouse pointer (the desktop's frames show
# it, right where the click goes) or an empty spot. A click there is refused, so whoever decided it looks again.
NOTHING = (r"((the|an?) )?(((mouse|arrow) )?(cursor|pointer)( arrow| icon)?"
           r"|((blank|empty|plain|white|gr[ae]y|light|dark) )*(blank|empty|nothing|background|whitespace|white space"
           r"|(blank|empty|white|gr[ae]y) (area|space|spot|region|screen|page)))")


def nothing_there(reading: str | None) -> bool:
    return bool(reading) and re.fullmatch(NOTHING, fold(reading).strip().lower()) is not None


def named(name: str) -> bool:
    """A name a person reads as words: not an emoji, a symbol or an icon font's glyph alone ("🔥", "✕")."""
    return re.search(r"[^\W_]", name) is not None


def icon_risk(reading: str | None, in_row: bool = False) -> str | None:
    """What a click on an icon with no name would set off, by what the executor's model reads it as: nothing only for
    a reading on the harmless list."""
    if reading and re.fullmatch(HARMLESS_ICON, r := fold(reading).strip().lower()) and not (in_row and re.fullmatch(CLOSES, r)):
        return None
    return f'which looks like "{reading}"' if reading else "which this computer could not read"


# A drag holds the button a moment before it moves (apps start a drag only after a pause and some travel), then
# moves in DRAG_STEPS steps: about 0.3 s, as a hand drags.
DRAG_HOLD_S = 0.05
DRAG_STEPS = 12
DRAG_STEP_S = 0.02


def drag_risk(what: str, start: str | None, end: str | None) -> str | None:
    """A drag's question from what a click where it starts (start) and where it lets go (end) would ask: 'click
    "Trash"' at the end asks 'drag "Report.pdf" onto "Trash"'. what is what is dragged ('"Report.pdf"'), or empty."""
    def place(risk: str) -> str:
        return re.sub(r"^click (on |at )?", "", risk)
    if start == end:
        return start and f"drag on {place(start)}"
    if start:
        return f"drag from {place(start)}" + (f" onto {place(end)}" if end else "")
    return f"drag {what + ' ' if what else ''}onto {place(end)}"


def canvas_risk(reading: str) -> str | None:
    """What a click on a canvas would set off, by what the executor's model reads under the pointer: nothing for a
    reading on DRAWN or on the harmless list."""
    return None if re.fullmatch(DRAWN, fold(reading).strip().lower()) else icon_risk(reading)


class NeedsOK(Exception):
    """The action would submit, send, buy or delete something; it needs the user's yes first.
    The message says exactly what would happen, and is what the user's yes approves. A click's also carries
    target: (the element, by identity, or None; the point in frame pixels)."""


class DoublePress:
    """Fires on the second press within `window` seconds; a third press starts over."""

    def __init__(self, window: float = 1.0):
        self.window, self.last = window, None

    def press(self, ts: float) -> bool:
        fired = self.last is not None and ts - self.last <= self.window
        self.last = None if fired else ts
        return fired


class Backend(Protocol):
    clicked_at: tuple[float, float] | None  # frame pixels where a click pressed, set by execute, cleared by the client

    async def start(self, on_frame: OnFrame, on_user_input: OnUserInput) -> None:
        """Begin capture. Call on_frame on every screen change (and at least once a second),
        and on_user_input for every real user mouse or key event ("stop" for Esc twice)."""

    async def execute(self, cmd: Command, allow: str | None = None) -> str:
        """Run one command and return a short result for the model. Raise on failure. Raise
        NeedsOK instead of a click or key that would submit, send, buy or delete, unless its
        description equals allow (the user said yes to exactly that)."""

    async def suggests(self) -> str | None:
        """The focused field's name when it suggests as you type, else None."""

    async def elements(self) -> list[dict]:
        """The visible elements to click or type into, each {"role", "name", "box": (x, y, w, h) in frame
        pixels, "node": which element it is}, in page order. A click whose cmd.expect is set must hit that
        element, with that role and name, or fail."""

    async def state(self) -> dict:
        """Facts for tests: url, title, scroll_y, form values, ..."""

    async def close(self) -> None: ...
