"""Replay recorded browser runs without a worker or GPU. See ROUND1.md."""

import argparse
import asyncio
import json
import os
import sys
import time
import wave
from contextlib import aclosing
from pathlib import Path

import av
import numpy as np
from livekit import rtc
from livekit.agents import APIConnectOptions, inference, stt, utils
from livekit.agents.utils import images

from sky import agent, fast, text_brain as brain

CANDIDATES = ("google/gemini-2.5-flash-lite", "openai/gpt-4.1-mini",
              "openai/gpt-4.1-nano", "google/gemini-2.5-flash")


def frame_at(path, timestamp):
    # Playwright closes the recording at the end of the run. Captions move the screen down.
    with av.open(str(path)) as video:
        at = timestamp - path.stat().st_mtime + video.duration / av.time_base
        if not 0 <= at < video.duration / av.time_base:
            raise ValueError(f"{path}: need the original video modification time")
        video.seek(int(at * av.time_base))
        page = next(f for f in video.decode(video=0) if f.time >= at).to_ndarray(format="rgba")
    rows = page[920:1090, 32:-32, :3].astype(float)
    edges = np.flatnonzero(np.abs(rows - page[-1, 32:-32, :3]).mean(axis=(1, 2)) > 4)
    bottom = 921 + edges[-1] if edges.size else 950
    frame = rtc.VideoFrame(1280, 840, rtc.VideoBufferType.RGBA, page[bottom-840:bottom, 16:1296].tobytes())
    return frame.convert(rtc.VideoBufferType.I420)


def recordings(root):
    audio, decisions, steps = [], [], []
    for log in sorted(root.glob("*-browser-*/agent.jsonl")):
        run = log.parent
        name = run.name.split("-")[0]
        lines = json.loads((run / "script.json").read_text())["lines"]
        if not audio and len(lines) >= 2:
            with wave.open(str(run / "mic.wav")) as wav:
                if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, 48000):
                    raise ValueError("expected a mono 48 kHz PCM16 scene recording")
                for line in lines[:2]:
                    start, end = line["audible"]
                    wav.setpos(round(start * 48000))
                    data = wav.readframes(round((end - start) * 16000) * 3)
                    pcm = np.frombuffer(data, "<i2").reshape(-1, 3).mean(axis=1).astype("<i2")
                    audio.append((line["text"], pcm.tobytes()))
        past, goal = [], ""
        took_decision = took_step = False
        for row in map(json.loads, log.read_text().splitlines()):
            kind = row["kind"]
            if kind == "cmd_sent":
                past.append((row["ts"], "you: " + ", ".join(row["lines"])))
            elif kind == "stt" and row["final"]:
                past.append((row["ts"], "user: " + row["text"]))
            elif kind in ("do", "fast_goal"):
                goal = row["goal"]
            elif (kind == "brain_decision" and row.get("path") == "image" and row.get("listed")
                  and not took_decision and len(decisions) < 5):
                at = row["ts"] - row["ms"] / 1000
                heard = row["heard"]
                timeline = []
                for t, text in reversed(past):
                    if text.startswith("user: ") and heard.endswith(text[6:]):
                        heard = heard.removesuffix(text[6:]).rstrip()
                    elif t < at:
                        timeline.append(f"- {at-t:.0f} s ago, {text}")
                status = f'the executor works on "{goal}"' if goal else "nothing runs on the screen."
                prompt = brain.prompt(timeline[:12][::-1], status, row["heard"], row["complete"], row["listed"], True)
                frame = frame_at(run / "voice-page.webm", row["frame_ts"])
                jpeg = images.encode(frame, brain.SMALL if brain.IMAGE == "low" else brain.JPEG)
                decisions.append((name, prompt, jpeg))
                took_decision = True
            elif (kind == "fast_step" and goal and not row["listed"] and row["line"]
                  and not took_step and len(steps) < 5):
                frame = frame_at(run / "voice-page.webm", row["frame_ts"])
                steps.append((name, goal, fast.to_jpeg(frame), row))
                took_step = True
    if not audio or len(decisions) != 5 or not steps:
        raise ValueError(f"insufficient recordings under {root}")
    return audio, decisions, steps


def report(case, model, first="-", total="-", agreement="-", detail=""):
    print(f"{case:<10} {model:<36} {first:>8} {total:>8} {agreement:>8}  {detail}", flush=True)


async def speech(audio):
    finals = []

    async def receive(stream):
        async for ev in stream:
            if ev.type == stt.SpeechEventType.FINAL_TRANSCRIPT and ev.alternatives and ev.alternatives[0].text:
                final = ev.alternatives[0]
                finals.append((time.monotonic(), final.end_time, final.text))
        raise RuntimeError("STT stream closed early")

    async with aclosing(agent.inference_stt()) as model, model.stream(
        conn_options=APIConnectOptions(max_retry=0)
    ) as stream:
        reader = asyncio.create_task(receive(stream))
        offset = 0
        try:
            for i, (expected, pcm) in enumerate(audio, 1):
                finals.clear()
                start = time.monotonic()
                end = start + len(pcm) / 32000
                data = pcm + bytes(32000 * 2)
                finalize_at = len(pcm) + 3200  # Same 100 ms quiet window as the worker.
                for pos in range(0, len(data), 640):
                    await asyncio.sleep(max(0, start + pos / 32000 - time.monotonic()))
                    if reader.done():
                        await reader
                    if finalize_at <= pos < finalize_at + 640:
                        agent.finalize_inference_stt(stream)
                    chunk = data[pos:pos+640]
                    stream.push_frame(rtc.AudioFrame(chunk, 16000, 1, len(chunk) // 2))
                current = [(ts, text) for ts, until, text in finals if not until or until > offset]
                offset += len(data) / 32000
                text = " ".join(t for _, t in current)
                delay = round(1000 * (current[-1][0] - end)) if current else "missing"
                report(f"STT {i}", "nova-3 same stream", "-", delay, "yes" if text else "no",
                       f"{expected!r} → {text!r}")
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)


async def compare(decisions, steps):
    timing = {}

    def log(kind, **kw):
        if kind == "text_model_inference":
            timing.update(kw)

    direct = brain.Flash(log, True)
    async with aclosing(direct.client.aio), aclosing(brain.InferenceFlash(log, True)) as gateway:
        await asyncio.gather(direct.warm(), gateway.warm())
        for name, prompt, jpeg in decisions:
            reference = None
            for model in (direct, gateway):
                route = "direct" if model is direct else "inf"
                start = time.monotonic()
                try:
                    result = await model(prompt, jpeg)
                    usage = result.pop("usage", None)
                    brain._decision(json.dumps(result), model.schema)
                    total = round(1000 * (time.monotonic() - start))
                    agreement = "-" if reference is None else "yes" if result == reference else "no"
                    report("brain " + name, route + ":" + model.names[0],
                           timing["first_ms"] if model is gateway else "-", total, agreement,
                           f"{result['kind']} tokens={usage}")
                    reference = result
                except Exception as e:
                    report("brain " + name, route + ":" + model.names[0], detail=type(e).__name__)
    for name, _, _, row in steps:
        first = round((row["first"] - row["jpeg_ready"]) * 1000) if row["first"] else "-"
        report("step " + name, "Holo (log)", first, round((row["reply"] - row["jpeg_ready"]) * 1000),
               detail=row["line"])
    for candidate in CANDIDATES:
        async with aclosing(inference.LLM(model=candidate)) as client:
            for name, goal, jpeg, row in steps:
                try:
                    s = await fast.inference_step(client, jpeg, goal, [])
                    report("step " + name, candidate, round(s.ttft_ms) if s.first else "-", round(s.total_ms),
                           "yes" if s.line == row["line"] else "no", s.line or "invalid")
                except Exception as e:
                    report("step " + name, candidate, detail=type(e).__name__)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, default=Path(sys.prefix).parent / "out/opt/final/A/run1")
    parser.add_argument("--offline", action="store_true", help="verify recordings without calling models")
    args = parser.parse_args()
    audio, decisions, steps = recordings(args.runs)
    print(f"Reconstructed replay: {len(audio)} turns, {len(decisions)} decisions, {len(steps)} steps.")
    if args.offline:
        return
    for key in ("LIVEKIT_INFERENCE_API_KEY", "LIVEKIT_INFERENCE_API_SECRET", "LIVEKIT_INFERENCE_URL", "GOOGLE_API_KEY"):
        if not os.getenv(key):
            parser.error(f"missing {key}")
    report("case", "route", "first_ms", "end_ms", "match", "STT match = received a nonempty final")
    async with utils.http_context.open():
        try:
            await speech(audio)
        except Exception as e:
            report("STT", "nova-3", detail=type(e).__name__)
        await compare(decisions, steps)


if __name__ == "__main__":
    asyncio.run(main())
