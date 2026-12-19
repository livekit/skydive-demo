"""sky.delegate: the runner's mechanics against a stand-in CLI, and one real Claude Code task.

    pytest tests/test_delegate.py                          # stand-in CLI only, no login, no spend
    SKY_DELEGATE_REAL=1 pytest tests/test_delegate.py -s   # plus one real task (Roy's Claude plan)
    python -m tests.test_delegate                          # the real task alone, prints its status
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import sys
import time

import pytest

from sky import delegate

DEMO_TASK = "Write me a Python script that renames all screenshots on my desktop by date."

# Speaks just enough of Claude Code's stream-json: one Write, then a result.
FAKE = """#!{python}
import json, os, sys, time
open(os.environ["FAKE_ARGS"], "w").write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(),
    "claude_env": sorted(k for k in os.environ if k.startswith(("CLAUDE", "ANTHROPIC")))}}))
def out(ev): print(json.dumps(ev), flush=True)
out({{"type": "system", "subtype": "init", "tools": ["Edit", "Read", "Write"]}})
time.sleep(float(os.environ.get("FAKE_SLEEP", "0.2")))
open("hello.py", "w").write("print('hi')\\n")
out({{"type": "assistant", "message": {{"content": [{{"type": "tool_use", "name": "Write",
    "input": {{"file_path": os.path.abspath("hello.py"), "content": "x" * 200000}}}}]}}}})
time.sleep(2)
out({{"type": "result", "subtype": "success", "is_error": False, "result": "I wrote hello.py.", "total_cost_usd": 0.01}})
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    cli = tmp_path / "claude"
    cli.write_text(FAKE.format(python=sys.executable))
    cli.chmod(0o755)
    monkeypatch.setattr(delegate, "OUT", tmp_path / "out")
    monkeypatch.setenv("SKY_CLAUDE", str(cli))
    monkeypatch.setenv("FAKE_ARGS", str(tmp_path / "args.json"))
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SIMPLE", "1")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "test-token")
    return tmp_path


def test_runs_in_background_and_reports(fake):
    async def main():
        done = asyncio.Event()
        got = {}

        async def on_done(st):
            got.update(st)
            done.set()

        t = time.perf_counter()
        jid = delegate.start("say hi", on_done=on_done)
        started_ms = 1000 * (time.perf_counter() - t)
        while delegate.status(jid)["step"] == "starting":
            await asyncio.sleep(0.05)
        mid = delegate.status(jid)
        await asyncio.wait_for(done.wait(), 10)
        return started_ms, mid, got

    started_ms, mid, st = asyncio.run(main())
    assert started_ms < 50
    assert mid["state"] == "running" and mid["step"] == "Write hello.py"
    assert st["state"] == "done" and st["summary"] == "I wrote hello.py." and st["files"] == ["hello.py"]
    assert st["cost_usd"] == 0.01 and st["step"] == ""
    args = json.loads((fake / "args.json").read_text())
    argv = args["argv"]
    assert argv[argv.index("--tools") + 1] == "Read,Write,Edit"
    assert argv[argv.index("--permission-prompts") + 1] == "none"
    assert args["cwd"] == os.path.realpath(st["dir"])
    assert args["claude_env"] == ["CLAUDE_CODE_OAUTH_TOKEN"]  # no bare mode, no host session


def test_timeout_kills_the_run(fake, monkeypatch):
    monkeypatch.setenv("FAKE_SLEEP", "30")

    async def main():
        done = asyncio.Event()
        got = {}

        async def on_done(st):
            got.update(st)
            done.set()

        delegate.start("say hi", on_done=on_done, timeout=1)
        await asyncio.wait_for(done.wait(), 5)
        return got

    st = asyncio.run(main())
    assert st["state"] == "timeout" and "ran out of time" in st["summary"] and st["files"] == []
    assert st["seconds"] < 3


def test_missing_cli_still_ends_the_job(fake, monkeypatch):
    monkeypatch.setenv("SKY_CLAUDE", str(fake / "nope"))

    async def main():
        got = asyncio.Future()
        delegate.start("say hi", on_done=lambda st: _set(got, st))
        return await asyncio.wait_for(got, 5)

    st = asyncio.run(main())
    assert st["state"] == "failed" and "could not run" in st["summary"]


async def _set(fut: asyncio.Future, st: dict) -> None:
    fut.set_result(st)


async def real_task(task: str = DEMO_TASK) -> dict:
    got = asyncio.Future()
    jid = delegate.start(task, on_done=lambda st: _set(got, st))
    while not got.done():
        print(json.dumps({k: delegate.status(jid)[k] for k in ("seconds", "step")}), flush=True)
        await asyncio.sleep(5)
    return got.result()


@pytest.mark.skipif(not os.environ.get("SKY_DELEGATE_REAL"), reason="real Claude Code run; SKY_DELEGATE_REAL=1")
def test_real_task():
    st = asyncio.run(real_task())
    print(json.dumps(st, indent=1))
    assert st["state"] == "done", st["summary"]
    scripts = [f for f in st["files"] if f.endswith(".py")]
    assert scripts, st["files"]
    code = open(os.path.join(st["dir"], scripts[0])).read()
    ast.parse(code)
    assert "Desktop" in code and ("rename" in code or "move" in code)
    # Spoken: short, plain, and names what it made.
    s = st["summary"]
    assert 10 < len(s) < 400 and "```" not in s and "/Users" not in s
    assert scripts[0] in s or "script" in s.lower()


if __name__ == "__main__":
    print(json.dumps(asyncio.run(real_task()), indent=1))
