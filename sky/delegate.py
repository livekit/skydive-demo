"""Hands a task to Claude Code, run headless in its own scratch folder, so the voice loop keeps
going while it works. Claude Code gets only Read, Write and Edit inside that folder: no shell,
no web, nothing outside out/delegate/<id>/.

    jid = start("write a script that ...", on_done=coro)   # returns at once
    status(jid)  # {"state": "running"|"done"|"failed"|"timeout", "step", "summary", "files", ...}

Login: Claude Code's own, or a `claude setup-token` token in the Keychain as sky-demo-claude
(or in CLAUDE_CODE_OAUTH_TOKEN).
"""

from __future__ import annotations

import asyncio
import glob
import json
import os
import shutil
import signal
import subprocess
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "out" / "delegate"
TIMEOUT_S = 300
MODEL = "sonnet"

SYSTEM = """You work for Sky, a voice assistant, on a task the user asked for out loud. Work only in the current folder and create the files the task needs here. You cannot run commands, so do not try to test anything. When done, reply with one or two short plain sentences that Sky will read aloud: what you made, its file name, and how to use it. Do not say where it is saved (Sky tells the user). No markdown, no code, no paths."""

_jobs: dict[str, dict] = {}
_tasks: set[asyncio.Task] = set()


def start(task: str, on_done: Callable[[dict], Awaitable[None]] | None = None, timeout: float = TIMEOUT_S) -> str:
    jid = time.strftime("%H%M%S-") + uuid.uuid4().hex[:4]
    folder = OUT / jid
    folder.mkdir(parents=True)
    _jobs[jid] = {"id": jid, "task": task, "dir": str(folder), "state": "running", "step": "starting",
                  "started": time.time(), "seconds": None, "summary": "", "files": [], "cost_usd": None}
    t = asyncio.create_task(_run(_jobs[jid], on_done, timeout))
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
    return jid


def status(jid: str) -> dict:
    job = dict(_jobs[jid])
    if job["state"] == "running":
        job["seconds"] = round(time.time() - job["started"], 1)
    return job


async def _run(job: dict, on_done, timeout: float) -> None:
    folder = Path(job["dir"])
    err_path = folder.parent / f"{job['id']}.err"
    result = None
    try:
        with open(folder.parent / f"{job['id']}.jsonl", "wb") as log, open(err_path, "wb") as err:
            proc = await asyncio.create_subprocess_exec(
                _claude(), "-p", job["task"], "--append-system-prompt", SYSTEM,
                "--output-format", "stream-json", "--verbose",
                "--tools", "Read,Write,Edit", "--permission-mode", "acceptEdits", "--permission-prompts", "none",
                "--restricted", "--safe-mode", "--disable-slash-commands", "--no-session-persistence",
                "--model", MODEL, "--effort", "low",
                cwd=folder, env=await asyncio.to_thread(_env), stdout=asyncio.subprocess.PIPE, stderr=err,
                start_new_session=True, limit=2**24)  # one stream-json line carries a whole written file
            try:
                async with asyncio.timeout(timeout):
                    async for raw in proc.stdout:
                        log.write(raw)
                        ev = json.loads(raw)
                        if ev["type"] == "assistant":
                            for c in ev["message"]["content"]:
                                if c["type"] == "tool_use":
                                    job["step"] = f'{c["name"]} {Path(c["input"].get("file_path", "")).name}'.strip()
                        elif ev["type"] == "result":
                            result = ev
                    await proc.wait()
            except TimeoutError:
                job["state"] = "timeout"
                job["summary"] = f"Claude Code ran out of time after {timeout:.0f} seconds."
            finally:
                if proc.returncode is None:
                    os.killpg(proc.pid, signal.SIGKILL)
                    await proc.wait()
        if job["state"] == "running":
            ok = result is not None and result.get("subtype") == "success" and not result.get("is_error")
            job["state"] = "done" if ok else "failed"
            job["summary"] = ((result or {}).get("result") or err_path.read_text()[-300:]).strip()
            job["cost_usd"] = (result or {}).get("total_cost_usd")
    except Exception as e:  # the caller is waiting to tell the user, so every failure must end the job
        job["state"], job["summary"] = "failed", f"Claude Code could not run: {e}"
    job["files"] = sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())
    job["seconds"] = round(time.time() - job["started"], 1)
    job["step"] = ""
    if on_done:
        await on_done(status(job["id"]))


def _claude() -> str:
    # The desktop app keeps its CLI under a versioned path and puts none on PATH.
    bundled = glob.glob(os.path.expanduser("~/Library/Application Support/Claude/claude-code/*/*/claude.app/Contents/MacOS/claude"))
    found = os.environ.get("SKY_CLAUDE") or shutil.which("claude") or max(bundled, key=os.path.getmtime, default=None)
    if not found:
        raise FileNotFoundError("no Claude Code CLI; set SKY_CLAUDE")
    return found


def _env() -> dict[str, str]:
    # A worker started from inside a Claude desktop session inherits that session's variables,
    # which put the child in bare mode against the host's own endpoint, where no login works.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC_BASE_URL"))}
    token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or subprocess.run(
        ["security", "find-generic-password", "-s", "sky-demo-claude", "-w"], capture_output=True, text=True).stdout.strip()
    if token:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    return env
