"""Where the time goes between a screen change and the next action, with no model in it.

A fake agent in its own process answers every new frame at once with a fixed click, and the
test page repaints on every click, so the loop runs by itself. Each hop is timestamped:

  page change (rAF) → Chrome swap → screencast event in Python → capture_ts (frame metadata)
  → capture_frame done → agent receives the decoded frame → JPEG for the model → RPC sent
  → client cmd_recv → action start → mousedown seen by the page

    python -m tests.profile_path [--seconds 30] [--headed]
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import statistics
import sys
import time
import uuid
from pathlib import Path

from livekit import api, rtc
from PIL import Image

from sky.browser import BrowserBackend
from sky.client import Computer, token
from sky.log import EventLog
from sky.protocol import RPC_ACT, RPC_STATE, RPC_STOP

URL = os.environ.get("LIVEKIT_URL", "ws://localhost:7880")
OUT = Path("out/fast")

# #loop: every mousedown repaints at once (counter + target moves), for the fixed-action probe.
# #react: a labelled button appears after a random pause at a random place; clicking it hides it.
# #spin: the same, but a spinner turns for a moment before the button appears, as pages do while
# loading. The button's first frame then follows an animation frame closely.
# Any other hash: nothing moves by itself.
PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Reaction</title><style>
body{margin:0;font:20px system-ui;background:#fafafa;height:100vh;overflow:hidden}
#n{position:fixed;left:16px;top:12px;color:#555}
#t{position:absolute;padding:14px 22px;border:0;border-radius:10px;background:#2563eb;color:#fff;font:600 20px system-ui;display:none}
#s{position:absolute;left:610px;top:360px;width:44px;height:44px;border:6px solid #ddd;border-top-color:#888;border-radius:50%;animation:r .7s linear infinite;display:none}
@keyframes r{to{transform:rotate(360deg)}}
</style></head><body><div id="n">clicks: 0</div><div id="s"></div><button id="t">Go</button><script>
const now = () => performance.timeOrigin + performance.now();
const t = document.getElementById('t'), n = document.getElementById('n'), s = document.getElementById('s');
const words = ['Apple','Orange','Delta','Submit','Next','Continue','Save','Open','Yes','Accept','Start','Done'];
const mode = location.hash.slice(1) || 'loop';
window.__marks = []; let clicks = 0, hits = 0;
function place() {
  t.textContent = words[Math.floor(Math.random() * words.length)];
  t.style.left = (40 + Math.random() * 1060) + 'px'; t.style.top = (80 + Math.random() * 620) + 'px';
  t.style.display = 'block';
  const r = t.getBoundingClientRect();
  requestAnimationFrame(() => __marks.push({kind: 'shown', t: now(), label: t.textContent,
    box: [r.left, r.top, r.right, r.bottom]}));
}
function spin() { s.style.display = 'block'; setTimeout(() => { s.style.display = 'none'; place(); }, 300 + Math.random() * 500); }
function later() { setTimeout(mode === 'spin' ? spin : place, 600 + Math.random() * 900); }
addEventListener('mousedown', e => {
  const hit = e.target === t; clicks++; if (hit) hits++;
  __marks.push({kind: 'down', t: now(), x: e.clientX, y: e.clientY, hit});
  n.textContent = `clicks: ${clicks}  hits: ${hits}`;
  if (mode === 'loop') place(); else if (hit && mode !== 'still') { t.style.display = 'none'; later(); }
}, true);
if (mode === 'loop') place(); else if (mode !== 'still') later();
</script></body></html>"""


def page_url(mode: str) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / "reaction.html"
    p.write_text(PAGE)
    return f"file://{p.resolve()}#{mode}"


async def private_room(name: str) -> None:
    # An explicit dispatch to an agent that does not exist keeps the Gemini worker out.
    async with api.LiveKitAPI(URL.replace("ws", "http"), "devkey", "secret") as lk:
        await lk.room.create_room(api.CreateRoomRequest(name=name, agents=[api.RoomAgentDispatch(agent_name="none")]))


class ProbeBackend(BrowserBackend):
    cdp_ts = cdp_arrival = 0.0
    cdp_new = False

    def _on_screencast(self, ev: dict) -> None:
        self.cdp_arrival = time.time()
        self.cdp_ts = ev["metadata"].get("timestamp", 0.0)
        self.cdp_new = True
        super()._on_screencast(ev)


class ProbeComputer(Computer):
    """Computer with the publish options and frame pacing under test (client.py keeps its own)."""

    def __init__(self, *a, fps: float = 30, bitrate: int = 10_000_000, pace: bool = False, codec: str = "VP8",
                 **kw) -> None:
        super().__init__(*a, **kw)
        self.fps, self.bitrate, self.pace, self.codec = fps, bitrate, pace, codec
        self._pending = None
        self._last_push = 0.0

    async def start(self, url: str, with_mic: bool = False) -> None:
        await self.room.connect(url, token("computer", self.room_name))
        self.video = rtc.VideoSource(1280, 840)
        track = rtc.LocalVideoTrack.create_video_track("screen", self.video)
        opts = rtc.TrackPublishOptions(
            source=rtc.TrackSource.SOURCE_SCREENSHARE,
            video_encoding=rtc.VideoEncoding(max_bitrate=self.bitrate, max_framerate=self.fps),
            simulcast=False,
            video_codec=getattr(rtc.VideoCodec, self.codec),
        )
        opts.frame_metadata_features.append(rtc.FrameMetadataFeature.FMF_USER_TIMESTAMP)
        await self.room.local_participant.publish_track(track, opts)
        lp = self.room.local_participant
        lp.register_rpc_method(RPC_ACT, self._rpc_act)
        lp.register_rpc_method(RPC_STATE, self._rpc_state)
        lp.register_rpc_method(RPC_STOP, self._rpc_stop)
        await self.backend.start(self._on_frame, self._on_user_input)

    async def _on_frame(self, f) -> None:
        b = self.backend
        fresh, b.cdp_new = b.cdp_new, False  # False for heartbeat re-sends of an old page image
        if not self.pace:
            return self._push(f, fresh)
        # The encoder silently drops frames that come faster than max_framerate, and the
        # dropped one may be the last state of the screen. Coalesce to that rate instead and
        # always send the newest frame at the next slot.
        wait = self._last_push + 1 / self.fps - time.time()
        if wait <= 0 and self._pending is None:
            return self._push(f, fresh)
        if self._pending is None:
            asyncio.get_running_loop().call_later(max(wait, 0), self._flush)
        self._pending = (f, fresh or (self._pending is not None and self._pending[1]))

    def _flush(self) -> None:
        f, fresh = self._pending
        self._pending = None
        self._push(f, fresh)

    def _push(self, f, fresh: bool) -> None:
        b = self.backend
        self._last_push = time.time()
        img = f.image.convert("RGBA")
        self.frame_size = img.size
        self.video.capture_frame(rtc.VideoFrame(img.width, img.height, rtc.VideoBufferType.RGBA, img.tobytes()),
                                 metadata=rtc.FrameMetadata(user_timestamp=int(f.capture_ts * 1e6)))
        self.log("frame", capture=f.capture_ts, pushed=time.time(), cdp_ts=b.cdp_ts, cdp_arrival=b.cdp_arrival,
                 fresh=fresh)


def jpeg(frame: rtc.VideoFrame, quality: int = 80) -> bytes:
    rgba = frame.convert(rtc.VideoBufferType.RGBA)
    img = Image.frombuffer("RGBA", (rgba.width, rgba.height), bytes(rgba.data), "raw", "RGBA", 0, 1).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


async def fake_agent(room_name: str, seconds: float, log_path: str) -> None:
    log = EventLog(log_path)
    room = rtc.Room()
    busy = False
    done = asyncio.Event()

    async def act(frame: rtc.VideoFrame, cap: float, recv: float) -> None:
        nonlocal busy
        try:
            data = await asyncio.to_thread(jpeg, frame)
            ready = time.time()
            cid = uuid.uuid4().hex[:8]
            payload = {"cmd_id": cid, "lines": ["click 500 500"], "frame_ts": cap, "ready_ts": ready, "source": "probe"}
            resp = json.loads(await room.local_participant.perform_rpc(
                destination_identity="computer", method=RPC_ACT, payload=json.dumps(payload), response_timeout=10))
            log("act", cmd_id=cid, capture=cap, recv=recv, encoded=ready, jpeg_kb=round(len(data) / 1024),
                reply=time.time(), status=resp["status"])
        finally:
            busy = False

    async def read(track: rtc.Track) -> None:
        nonlocal busy
        async for ev in rtc.VideoStream(track):
            recv = time.time()
            cap = ev.metadata.user_timestamp / 1e6 if ev.metadata and ev.metadata.user_timestamp else 0.0
            log("frame_recv", capture=cap, recv=recv)
            if not busy and not done.is_set():
                busy = True
                asyncio.create_task(act(ev.frame, cap, recv))

    room.on("track_subscribed", lambda track, pub, p: asyncio.create_task(read(track))
            if track.kind == rtc.TrackKind.KIND_VIDEO else None)
    await room.connect(URL, token("agent-probe", room_name))
    await asyncio.sleep(seconds)
    done.set()
    await asyncio.sleep(1)
    await room.disconnect()


def load(p: Path) -> list[dict]:
    return [json.loads(line) for line in p.open()] if p.exists() else []


def pct(xs: list[float], q: float) -> float | None:
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * len(xs)))], 1) if xs else None


def analyze(run: Path) -> dict:
    client = load(run / "client.jsonl")
    agent = load(run / "agent.jsonl")
    marks = json.loads((run / "marks.json").read_text())
    frames = {round(e["capture"], 6): e for e in client if e["kind"] == "frame"}
    recv = {round(e["capture"], 6): e["recv"] for e in agent if e["kind"] == "frame_recv"}
    acts = {e["cmd_id"]: e for e in agent if e["kind"] == "act"}
    cmd = {e["cmd_id"]: e for e in client if e["kind"] == "cmd_recv"}
    downs = sorted(m["t"] / 1000 for m in marks if m["kind"] == "down")
    shown = sorted(m["t"] / 1000 for m in marks if m["kind"] == "shown")

    seg: dict[str, list[float]] = {k: [] for k in (
        "change_to_capture_ts", "change_to_swap", "swap_to_cdp_event", "cdp_event_to_capture_ts", "capture_ts_to_published",
        "published_to_agent_recv", "agent_recv_to_jpeg_ready", "rpc_sent_to_client_recv", "client_recv_to_action_start",
        "action_start_to_page_mousedown", "capture_ts_to_action_start", "capture_ts_to_action_start_minus_jpeg",
        "change_to_page_mousedown", "rpc_round_trip")}
    for e in client:
        if e["kind"] != "action":
            continue
        a, c = acts.get(e["cmd_id"]), cmd.get(e["cmd_id"])
        if not a or not c:
            continue
        cap = round(c["frame_ts"], 6)
        f = frames.get(cap)
        if not f or cap not in recv:
            continue
        ms = lambda x, y: 1000 * (y - x)
        seg["capture_ts_to_published"].append(ms(f["capture"], f["pushed"]))
        seg["published_to_agent_recv"].append(ms(f["pushed"], recv[cap]))
        seg["agent_recv_to_jpeg_ready"].append(ms(a["recv"], a["encoded"]))
        seg["rpc_sent_to_client_recv"].append(ms(a["encoded"], c["ts"]))
        seg["client_recv_to_action_start"].append(ms(c["ts"], e["start"]))
        seg["capture_ts_to_action_start"].append(ms(f["capture"], e["start"]))
        seg["capture_ts_to_action_start_minus_jpeg"].append(ms(f["capture"], e["start"]) - ms(a["recv"], a["encoded"]))
        seg["rpc_round_trip"].append(ms(a["encoded"], a["reply"]))
        down = next((d for d in downs if d >= e["start"]), None)
        if down is not None and down - e["start"] < 1:
            seg["action_start_to_page_mousedown"].append(ms(e["start"], down))
        if f["fresh"]:
            seg["swap_to_cdp_event"].append(ms(f["cdp_ts"], f["cdp_arrival"]))
            seg["cdp_event_to_capture_ts"].append(ms(f["cdp_arrival"], f["capture"]))
            change = max((s for s in shown if s <= f["cdp_ts"]), default=None)
            if change is not None and f["cdp_ts"] - change < 1:
                seg["change_to_swap"].append(ms(change, f["cdp_ts"]))
                seg["change_to_capture_ts"].append(ms(change, f["capture"]))
                if down is not None and down - e["start"] < 1:
                    seg["change_to_page_mousedown"].append(ms(change, down))
    n_cap = sum(1 for e in client if e["kind"] == "frame")
    summary = {
        "actions": len(seg["capture_ts_to_action_start"]),
        "frames_captured": n_cap, "frames_received": len(recv),
        "jpeg_kb_median": statistics.median([a["jpeg_kb"] for a in acts.values()]) if acts else None,
        "segments_ms": {k: {"p50": pct(v, .5), "p95": pct(v, .95), "n": len(v)} for k, v in seg.items()},
    }
    return summary


async def run(args) -> Path:
    room_name = f"fast-profile-{int(time.time())}"
    run_dir = OUT / "profile" / room_name
    run_dir.mkdir(parents=True, exist_ok=True)
    await private_room(room_name)
    pc = ProbeComputer(ProbeBackend(headless=not args.headed, start_url=page_url("loop")), room_name,
                       EventLog(str(run_dir / "client.jsonl")), fps=args.fps, bitrate=int(args.mbps * 1e6),
                       pace=args.pace, codec=args.codec)
    (run_dir / "config.json").write_text(json.dumps(vars(args)))
    await pc.start(URL, with_mic=False)
    agent = await asyncio.create_subprocess_exec(sys.executable, "-m", "tests.profile_path", "--agent", room_name,
                                                 "--seconds", str(args.seconds), "--log", str(run_dir / "agent.jsonl"))
    await agent.wait()
    marks = await pc.backend.page.evaluate("() => window.__marks")
    (run_dir / "marks.json").write_text(json.dumps(marks))
    await pc.close()
    return run_dir


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--fps", type=float, default=30, help="max_framerate of the screen track (client.py: 30)")
    ap.add_argument("--mbps", type=float, default=10, help="max_bitrate of the screen track (client.py: 10)")
    ap.add_argument("--codec", default="VP8", choices=["VP8", "H264", "VP9", "AV1"])
    ap.add_argument("--pace", action="store_true", help="coalesce frames to --fps instead of letting the encoder drop")
    ap.add_argument("--agent", help=argparse.SUPPRESS)
    ap.add_argument("--log", help=argparse.SUPPRESS)
    ap.add_argument("--analyze", help="re-analyze an existing run directory")
    args = ap.parse_args()
    if args.agent:
        asyncio.run(fake_agent(args.agent, args.seconds, args.log))
        return
    run_dir = Path(args.analyze) if args.analyze else asyncio.run(run(args))
    summary = analyze(run_dir)
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
