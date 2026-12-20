"""Roy's live path, end to end: ./run.sh starts everything, the voice page runs in Chromium
with a fake microphone that plays a spoken request, and the checks read the page, the logs
and the computer's own browser.

    python -m tests.live_path                  # task, STOP, Esc Esc, reload, no mic, run.sh twice
    python -m tests.live_path --only-task --record --room skydive --port 8765   # one recorded run

Results go to out/live_path/<HHMMSS>/report.json; the last line printed is the pass/fail summary.

Needs the agent worker running (run.sh never starts one while one is running). Rooms are
named lp-* so they get the voice page's "user" as the speaker, unlike the t-* test rooms.
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
import pty
import re
import subprocess
import tempfile
import termios
import threading
import time
import wave
from pathlib import Path

import numpy as np
from livekit import api as lkapi
from livekit import rtc
from playwright.async_api import async_playwright

from sky.client import token
from tests.run_task import STOP_BAR_MS

ROOT = Path(__file__).resolve().parent.parent
RATE = 48000
TASK = "Open Wikipedia and search for WebRTC."
STOP_TASK = "Now search Wikipedia for Raspberry Pi."
ESC_TASK = "Search Wikipedia for the Opus audio format."
TARGET = re.compile(r"^https://en\.wikipedia\.org/wiki/WebRTC$")

# Level meters on the page's own mic and on Sky's voice, so speech end and the reply are
# measured where Roy would hear them, on the same wall clock as the logs.
METERS_JS = """() => {
  if (!window.__lp) {
    const ctx = new AudioContext(), sink = ctx.createGain();
    sink.gain.value = 0; sink.connect(ctx.destination);
    window.__lp = {ctx, sink, meters: {}};
  }
  const add = (name, mst) => {
    const lp = window.__lp; if (lp.meters[name] || !mst) return;
    const an = lp.ctx.createAnalyser(); an.fftSize = 2048;
    lp.ctx.createMediaStreamSource(new MediaStream([mst])).connect(an); an.connect(lp.sink);
    const buf = new Float32Array(an.fftSize), m = lp.meters[name] = {segs: [], loud: false, last: 0, peak: 0};
    setInterval(() => {
      an.getFloatTimeDomainData(buf);
      let s = 0; for (const v of buf) s += v * v;
      const rms = Math.sqrt(s / buf.length), now = Date.now() / 1000;
      m.peak = Math.max(m.peak, rms);
      if (rms > 0.01) { if (!m.loud) m.segs.push([now, now]); m.loud = true; m.last = now; m.segs[m.segs.length - 1][1] = now; }
      else if (m.loud && now - m.last > 0.5) m.loud = false;
    }, 20);
  };
  if (window.__lp.ctx.state !== 'running') window.__lp.ctx.resume();
  const mic = room.localParticipant.getTrackPublication(LivekitClient.Track.Source.Microphone);
  add('mic', mic && mic.track && mic.track.mediaStreamTrack);
  for (const p of room.remoteParticipants.values())
    if (p.isAgent) for (const pub of p.audioTrackPublications.values()) add('agent', pub.track && pub.track.mediaStreamTrack);
}"""

SNAPSHOT_JS = """() => {
  const v = document.getElementById('screen'), people = room ? [...room.remoteParticipants.values()] : [];
  return {status: document.getElementById('status').textContent,
          agent: people.some(p => p.isAgent), computer: people.some(p => p.identity === 'computer'),
          agentAudio: people.some(p => p.isAgent && [...p.audioTrackPublications.values()].some(t => t.isSubscribed)),
          video: {w: v.videoWidth, h: v.videoHeight, t: v.currentTime},
          log: [...document.querySelectorAll('#log div')].map(d => d.textContent),
          meters: window.__lp ? Object.fromEntries(Object.entries(window.__lp.meters).map(([k, m]) => [k, {segs: m.segs, peak: m.peak}])) : {}};
}"""



def speech_wav(path: Path, script: list[tuple[float, str]], total: float) -> list[tuple[float, float]]:
    """One WAV the fake mic plays once: each text starts at its offset, silence elsewhere."""
    pcm = np.zeros(int(total * RATE), dtype=np.int16)
    spans = []
    for at, text in script:
        tmp = Path(tempfile.mkdtemp()) / "u.wav"
        subprocess.run(["say", "-v", "Samantha", "-o", str(tmp), "--file-format=WAVE",
                        f"--data-format=LEI16@{RATE}", text], check=True)
        with wave.open(str(tmp)) as w:
            s = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        i = int(at * RATE)
        pcm[i:i + len(s)] = s
        spans.append((at, at + len(s) / RATE))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())
    return spans


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.open()] if path.exists() else []


def tree(root: int) -> set[int]:
    """root and all its descendants."""
    rows = [r.split(None, 1) for r in subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True,
                                                         text=True).stdout.splitlines()]
    kids: dict[int, list[int]] = {}
    for pid, ppid in rows:
        kids.setdefault(int(ppid), []).append(int(pid))
    out, todo = set(), [root]
    while todo:
        p = todo.pop()
        out.add(p)
        todo += kids.get(p, [])
    return out


def alive(pids: set[int]) -> list[str]:
    r = subprocess.run(["ps", "-o", "pid=,command=", "-p", ",".join(map(str, pids))], capture_output=True, text=True)
    return [line.strip() for line in r.stdout.splitlines() if line.strip()]


def port_open(port: int) -> bool:
    return subprocess.run(["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"], capture_output=True).returncode == 0


class RunSh:
    """./run.sh on its own terminal (a pty), so Ctrl-C is the real keystroke: browser (headless) or desktop."""

    def __init__(self, room: str, port: int, run_dir: Path, record: bool, start_url: str | None = None,
                 mode: str = "browser", env: dict | None = None) -> None:
        # Without a running agent run.sh would ask 1Password for keys; never from a test.
        if subprocess.run(["pgrep", "-f", "sky.agent start"], capture_output=True).returncode:
            raise RuntimeError("the agent worker is not running")
        self.room, self.port, self.dir = room, port, run_dir
        run_dir.mkdir(parents=True, exist_ok=True)
        self.client_log = run_dir / "client.jsonl"
        extra = ["--headless", "--log", str(self.client_log)] if mode == "browser" else ["--log", str(self.client_log)]
        if record:
            extra += ["--record-dir", str(run_dir / "computer-video")]
        if start_url:
            extra += ["--start-url", start_url]
        self.log_path = run_dir / "run.sh.log"
        self.log_path.write_bytes(b"")
        self.t0 = time.time()
        self.tty, slave = pty.openpty()
        self.proc = subprocess.Popen(
            [str(ROOT / "run.sh"), mode, *extra], cwd=ROOT, stdin=slave, stdout=slave, stderr=slave,
            start_new_session=True, preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0),
            env={**(os.environ if env is None else env), "SKY_ROOM": room, "SKY_WEB_PORT": str(port), "SKY_OPEN_PAGE": "0"})
        os.close(slave)
        threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self) -> None:
        with open(self.log_path, "ab") as f:
            while True:
                try:
                    data = os.read(self.tty, 4096)
                except OSError:
                    return
                if not data:
                    return
                f.write(data)
                f.flush()

    async def ready(self, timeout: float = 60) -> float:
        while time.time() - self.t0 < timeout:
            if "computer ready" in self.log_path.read_text(errors="replace") and port_open(self.port):
                return time.time() - self.t0
            if self.proc.poll() is not None:
                raise RuntimeError(f"run.sh exited {self.proc.returncode}: {self.log_path.read_text()[-800:]}")
            await asyncio.sleep(0.2)
        raise RuntimeError("run.sh never got ready")

    async def ctrl_c(self, timeout: float = 20) -> dict:
        """Ctrl-C on run.sh's terminal; then nothing it started may remain."""
        procs = tree(self.proc.pid)
        os.write(self.tty, b"\x03")
        t = time.time()
        while self.proc.poll() is None and time.time() - t < timeout:
            await asyncio.sleep(0.2)
        while alive(procs) and time.time() - t < timeout:
            await asyncio.sleep(0.2)
        out = self.log_path.read_text(errors="replace")
        r = {"exit_s": round(time.time() - t, 1), "exit_code": self.proc.poll(), "left": alive(procs),
             "port_free": not port_open(self.port), "traceback": "Traceback" in out, "tail": out.strip().splitlines()[-3:]}
        r["ok"] = r["exit_code"] is not None and not r["left"] and r["port_free"]
        return r


class VoicePage:
    """The voice page in its own Chromium. Without a WAV it has no microphone permission."""

    def __init__(self, pw, wav: Path | None, video_dir: Path | None, size: tuple[int, int] = (1000, 900)) -> None:
        self.pw, self.wav, self.video_dir, self.size = pw, wav, video_dir, size
        self.probe: rtc.Room | None = None  # the computer shows its state only to agent participants

    async def open(self, port: int) -> None:
        mic = ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
               f"--use-file-for-fake-audio-capture={self.wav}%noloop"] if self.wav else []
        self.browser = await self.pw.chromium.launch(headless=True, args=mic)
        size = {"width": self.size[0], "height": self.size[1]}
        kw = {"viewport": size}
        if self.video_dir:
            kw |= {"record_video_dir": str(self.video_dir), "record_video_size": size}
        self.ctx = await self.browser.new_context(**kw)
        self.page = await self.ctx.new_page()
        self.console: list[str] = []
        self.page.on("console", lambda m: self.console.append(f"{m.type}: {m.text}"))
        self.page.on("pageerror", lambda e: self.console.append(f"pageerror: {e}"))
        await self.page.goto(f"http://localhost:{port}")

    async def snap(self) -> dict:
        try:
            await self.page.evaluate(METERS_JS)
        except Exception:
            pass  # not connected yet
        return await self.page.evaluate(SNAPSHOT_JS)

    async def computer_state(self) -> dict | None:
        try:
            if self.probe is None:
                probe = rtc.Room()
                await probe.connect("ws://localhost:7880", token("agent-probe", await self.page.evaluate("() => room.name")))
                self.probe = probe
            return json.loads(await self.probe.local_participant.perform_rpc(
                destination_identity="computer", method="computer.state", payload=""))
        except Exception:
            return None

    async def close(self) -> str | None:
        if self.probe:
            await self.probe.disconnect()
        video = self.page.video
        await self.ctx.close()
        await self.browser.close()
        return await video.path() if video else None


async def wait_for(fn, timeout: float, every: float = 0.2):
    t = time.time()
    while time.time() - t < timeout:
        if v := await fn():
            return v
        await asyncio.sleep(every)
    return None


def nth_speech(snap: dict, n: int) -> tuple[float, float] | None:
    """The nth finished stretch of speech on the mic (>0.8 s, then 0.5 s quiet)."""
    segs = [s for s in snap["meters"].get("mic", {}).get("segs", []) if s[1] - s[0] > 0.8]
    if len(segs) > n and time.time() - segs[n][1] > 0.6:
        return tuple(segs[n])
    return None


async def task_scenario(page: VoicePage, rs: RunSh, nth: int, res: dict, task_timeout: float = 45) -> None:
    """Speech nth is the WebRTC request: everything Roy should see and hear."""
    snap = await wait_for(page.snap, 15)
    res["status_at_start"] = snap["status"]
    t = time.time()
    agent_at = await wait_for(lambda: _true(page, "agent"), 40)
    res["agent_in_room_s"] = round(time.time() - t, 1) if agent_at else None
    sp = await wait_for(lambda: _speech(page, nth), 60)
    if not sp:
        res["error"] = "no speech heard on the page's mic"
        return
    res["speech"] = [round(sp[0], 3), round(sp[1], 3)]
    end = sp[1]

    async def done():
        st = await page.computer_state()
        return st if st and TARGET.match(st["url"]) else None
    st = await wait_for(done, task_timeout, every=0.25)
    reached_at = time.time()
    await asyncio.sleep(4)  # the reply and its transcript trail the last action
    final = await page.computer_state() or {}
    snap = await page.snap()
    actions = [e for e in load(rs.client_log) if e["kind"] == "action" and e["start"] >= end - 0.5]
    agent_log = [e for e in load(ROOT / "out/agent" / f"{rs.room}.jsonl") if e["ts"] >= rs.t0]
    agent_voice = [s for s in snap["meters"].get("agent", {}).get("segs", []) if s[0] > sp[0]]
    res.update({
        "agent_joined": any(e["kind"] == "agent_ready" and e.get("voice_from") == "user" for e in agent_log),
        "page_saw_agent": snap["agent"],
        "screen_video": snap["video"],
        "screen_video_ok": snap["video"]["w"] == 1280 and snap["video"]["h"] == 840 and snap["video"]["t"] > 1,
        "agent_audio_subscribed": snap["agentAudio"],
        "agent_voice_heard": [[round(a - end, 2), round(b - end, 2)] for a, b in agent_voice[:4]],
        "transcript_you": [x for x in snap["log"] if x.startswith("you:")][-3:],
        "transcript_sky": [x for x in snap["log"] if x.startswith("sky:")][-3:],
        "final_url": final.get("url"),
        "reached_target": bool(st),
        "actions": [a["line"] for a in actions],
        "speech_end_to_first_action_s": round(actions[0]["start"] - end, 2) if actions else None,
        "speech_end_to_target_s": round(reached_at - end, 2) if st else None,
        "speech_end_to_voice_s": round(agent_voice[0][0] - end, 2) if agent_voice else None,
        "status_after": snap["status"],
    })
    res["ok"] = all([res["agent_joined"], res["page_saw_agent"], res["screen_video_ok"], res["agent_audio_subscribed"],
                     agent_voice, res["transcript_you"], res["transcript_sky"], res["reached_target"]])


async def _true(page: VoicePage, key: str):
    return (await page.snap())[key] or None


async def _speech(page: VoicePage, n: int):
    return nth_speech(await page.snap(), n)


async def stop_scenario(page: VoicePage, rs: RunSh, nth: int, how: str, res: dict) -> None:
    """Speech nth asks for a new search, then the user stops it from the page: the STOP button
    the moment the first command reaches the computer (mid-task), or Esc Esc right after the
    speech ends (before the agent acts). The computer must have the stop within 300 ms, and
    once it has it no action may start."""
    sp = await wait_for(lambda: _speech(page, nth), 90)
    if not sp:
        res["error"] = "no speech heard"
        return
    end = sp[1]
    if how == "button":
        async def first_cmd():
            c = [e for e in load(rs.client_log) if e["kind"] == "cmd_recv" and e["ts"] >= end - 0.5]
            return c[0] if c else None
        first = await wait_for(first_cmd, 30, every=0.02)
        if not first:
            res["error"] = "the agent never acted on the request"
            return
        res["first_cmd"] = first["lines"]
    if how == "esc":  # the first Esc does nothing yet: the stop is the second
        await page.page.keyboard.press("Escape")
        await asyncio.sleep(0.15)
    t_stop = time.time()
    await (page.page.click("#stop") if how == "button" else page.page.keyboard.press("Escape"))
    await asyncio.sleep(12)
    client = load(rs.client_log)
    agent = load(ROOT / "out/agent" / f"{rs.room}.jsonl")
    actions = [e for e in client if e["kind"] == "action" and e["start"] >= end - 0.5]
    stop_rpc = [e for e in client if e["kind"] == "stop_rpc" and e["ts"] >= t_stop]
    # Lines that start while the stop is on the wire (~50 ms) may finish; once the computer has
    # the stop, nothing may start.
    t_recv = stop_rpc[0]["ts"] if stop_rpc else t_stop
    after = [a["line"] for a in actions if a["start"] > t_recv]
    on_wire = [f'{a["line"]} -> {a["result"]}' for a in actions if t_stop < a["start"] <= t_recv]
    agent_stop = [e for e in agent if e["kind"] == "stop" and e["ts"] >= t_stop]
    snap = await page.snap()
    st = await page.computer_state() or {}
    res.update({
        "actions_before_stop": [f'{a["line"]} -> {a["result"]}' for a in actions if a["start"] <= t_stop],
        "started_while_stop_on_wire": on_wire,
        "actions_after_stop": after,
        "computer_got_stop_ms": round(1000 * (stop_rpc[0]["ts"] - t_stop)) if stop_rpc else None,
        "agent_got_stop_ms": round(1000 * (agent_stop[0]["ts"] - t_stop)) if agent_stop else None,
        "refused_after_stop": [e["cmd_id"] for e in client if e["kind"] == "cmd_done" and e["status"] == "nack"
                               and e["ts"] >= t_stop],
        "page_log_stop": "■ stop" in snap["log"],
        "url_after": st.get("url"),
    })
    res["ok"] = (not after and bool(stop_rpc) and bool(agent_stop)
                 and res["computer_got_stop_ms"] < STOP_BAR_MS)


async def reload_scenario(page: VoicePage, rs: RunSh, res: dict) -> None:
    """Roy reloads the page and talks again: the agent must still answer."""
    t = time.time()
    await page.page.reload()
    await page.page.click("#join")
    sp = await wait_for(lambda: _speech(page, 0), 60)
    if not sp:
        res["error"] = "no speech heard after reload"
        return
    await asyncio.sleep(15)
    snap = await page.snap()
    acts = [e for e in load(rs.client_log) if e["kind"] == "action" and e["start"] > t]
    res.update({"status": snap["status"], "page_saw_agent": snap["agent"], "actions_after_reload": [a["line"] for a in acts],
                "transcript": snap["log"][-4:]})
    res["ok"] = snap["agent"] and bool(acts)


async def no_mic_scenario(pw, rs: RunSh, res: dict) -> None:
    """Mic permission denied: the page still joins, shows the screen, says why, and STOP works."""
    page = VoicePage(pw, None, None)
    await page.open(rs.port)
    try:
        await page.page.click("#join")
        snap = await wait_for(lambda: _settled(page), 20)
        t = time.time()
        await page.page.click("#stop")
        await asyncio.sleep(2)
        stop_rpc = [e for e in load(rs.client_log) if e["kind"] == "stop_rpc" and e["ts"] >= t]
        res.update({"status": snap and snap["status"], "screen_video": snap and snap["video"],
                    "stop_reached_computer": bool(stop_rpc),
                    "errors": [c for c in page.console if c.startswith(("error", "pageerror"))][:5]})
        res["ok"] = bool(snap and "microphone is blocked" in snap["status"] and snap["video"]["w"] == 1280 and stop_rpc)
    finally:
        await page.close()


async def _settled(page: VoicePage):
    s = await page.snap()
    return s if s["agent"] and s["video"]["w"] and "Sky is here" in s["status"] else None


async def agent_in_room(room: str, timeout: float) -> float | None:
    async with lkapi.LiveKitAPI("http://localhost:7880", "devkey", "secret") as lk:
        t = time.time()
        while time.time() - t < timeout:
            try:
                people = (await lk.room.list_participants(lkapi.ListParticipantsRequest(room=room))).participants
            except lkapi.TwirpError:
                people = []
            if any(p.kind == lkapi.ParticipantInfo.Kind.AGENT for p in people):
                return round(time.time() - t, 1)
            await asyncio.sleep(0.5)
    return None


async def one_run(pw, room: str, port: int, run_dir: Path, script: list, record: bool, scenarios: list[str],
                  keep: bool = False, wait_agent: bool = False) -> tuple[dict, RunSh]:
    """wait_agent: press Start talking only once the agent is in the room, so a machine too
    busy to start a job quickly doesn't eat the first request."""
    res: dict = {"room": room, "port": port, "dir": str(run_dir)}
    wav = run_dir / "mic.wav"
    run_dir.mkdir(parents=True, exist_ok=True)
    res["speech_plan"] = speech_wav(wav, script, script[-1][0] + 25)
    rs = RunSh(room, port, run_dir, record)
    res["runsh_ready_s"] = round(await rs.ready(), 1)
    page = VoicePage(pw, wav, run_dir / "page-video" if record else None)
    await page.open(port)
    res["status_before_click"] = (await page.snap())["status"]
    if wait_agent:
        res["agent_wait_s"] = await agent_in_room(room, 120)
    await page.page.click("#join")
    try:
        for i, name in enumerate(scenarios):
            r = res[name] = {}
            if name == "task":
                await task_scenario(page, rs, i, r)
            elif name in ("stop_button", "stop_esc"):
                await stop_scenario(page, rs, i, "button" if name == "stop_button" else "esc", r)
            elif name == "reload":
                await reload_scenario(page, rs, r)
            print(name, json.dumps(r), flush=True)
    finally:
        res["page_console_errors"] = [c for c in page.console if c.startswith(("error", "pageerror"))][:10]
        res["page_video"] = await page.close()
        if not keep:
            res["ctrl_c"] = await rs.ctrl_c()
    return res, rs


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--room", default=f"lp-{int(time.time()) % 100000}")
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--out", default="out/live_path")
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--only-task", action="store_true")
    args = ap.parse_args()
    out = ROOT / args.out / time.strftime("%H%M%S")
    report: dict = {}
    async with async_playwright() as pw:
        if args.only_task:
            report["run1"], _ = await one_run(pw, args.room, args.port, out / "run1", [(8, TASK)], args.record, ["task"],
                                              wait_agent=True)
        else:
            script = [(8, TASK), (55, STOP_TASK), (90, ESC_TASK)]
            report["run1"], _ = await one_run(pw, args.room, args.port, out / "run1", script, args.record,
                                              ["task", "stop_button", "stop_esc", "reload"], wait_agent=True)
            # Start again right after Ctrl-C, pressing Start talking at once; then a third start
            # over a run still going. The request comes later so a slow agent start can catch it.
            report["run2"], rs2 = await one_run(pw, args.room, args.port, out / "run2", [(20, TASK)], False, ["task"],
                                                keep=True)
            await no_mic_scenario(pw, rs2, r := {})
            report["run2"]["no_mic"] = r
            print("no_mic", json.dumps(r), flush=True)
            before = tree(rs2.proc.pid)
            report["run3"], _ = await one_run(pw, args.room, args.port, out / "run3", [(20, TASK)], False, ["task"])
            code = rs2.proc.wait(timeout=20)
            report["run2_replaced"] = {"left": alive(before), "exit_code": code, "ok": not alive(before)}
    report["summary"] = {f"{run}.{k}": v.get("ok") for run, r in report.items() if run.startswith("run") and run[3:].isdigit()
                         for k, v in r.items() if isinstance(v, dict) and "ok" in v}
    if "run2_replaced" in report:
        report["summary"]["run3.replaced_run2"] = report["run2_replaced"]["ok"]
    (out / "report.json").write_text(json.dumps(report, indent=1, default=str))
    print(json.dumps(report, indent=1, default=str))
    print("summary", json.dumps(report["summary"]))


if __name__ == "__main__":
    asyncio.run(main())
