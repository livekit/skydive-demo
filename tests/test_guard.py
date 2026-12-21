"""app/guard.py: whatever ends the app (Stop, Quit, a crash) ends the computer client within the grace time."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

GUARD = Path(__file__).resolve().parents[1] / "app" / "guard.py"
# Prints its pid and its child's, then sleeps; with "stubborn" it ignores SIGINT, as a client whose close hangs.
CHILD = """
import signal, subprocess, sys, time
if sys.argv[1] == "stubborn":
    signal.signal(signal.SIGINT, signal.SIG_IGN)
kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
print(f"{__import__('os').getpid()} {kid.pid}", flush=True)
time.sleep(60)
"""


def start(kind: str):
    guard = subprocess.Popen([sys.executable, str(GUARD), sys.executable, "-c", CHILD, kind],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    return guard, [int(p) for p in guard.stdout.readline().split()]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A dead child of the guard stays a zombie only until the guard exits.
    return "Z" not in subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout


def test_stdin_closing_stops_the_child_and_its_group():
    guard, pids = start("polite")
    t0 = time.time()
    guard.stdin.close()
    guard.wait(5)
    assert time.time() - t0 < 1.5
    assert not any(alive(p) for p in pids)


def test_a_child_ignoring_sigint_is_killed_after_the_grace_time():
    guard, pids = start("stubborn")
    t0 = time.time()
    guard.stdin.close()
    guard.wait(6)
    assert 2.5 < time.time() - t0 < 4.5
    assert not any(alive(p) for p in pids)


def test_ctrl_c_to_the_guard_leaves_the_child_until_stdin_closes():
    guard, pids = start("polite")
    guard.send_signal(signal.SIGINT)
    time.sleep(0.5)
    assert all(alive(p) for p in pids)
    guard.stdin.close()
    guard.wait(5)
    assert not any(alive(p) for p in pids)
