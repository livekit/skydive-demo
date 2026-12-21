"""Ctrl-C on ./run.sh's terminal ends everything it started within 3 s, also when run.sh starts with
SIGINT ignored, as a background job of a script does: the desktop series started it so on 12-20 04:00
UTC, and the computer stayed in its room, still clicking, for 20 minutes after Ctrl-C. run.sh runs in
a sandbox: pgrep says the LiveKit server and the agent are up, the page server is a sleep, and the
client joins no room."""

import contextlib
import fcntl
import os
import pty
import shlex
import signal
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path

import pytest

from tests.live_path import alive, tree

ROOT = Path(__file__).resolve().parent.parent
CLIENT = [sys.executable, str(ROOT / "tests" / "roomless_client.py")]


def ctrl_c(tmp: Path, args: list[str], client: list[str], ignore_sigint: bool) -> tuple[float, list[str], str]:
    """Seconds from Ctrl-C until run.sh and all it started are gone, what is left after 10 s, and the terminal."""
    stubs, venv = tmp / "stubs", tmp / ".venv" / "bin"
    stubs.mkdir()
    venv.mkdir(parents=True)
    (venv / "python").symlink_to(sys.executable)
    (venv / "activate").write_text(f'PATH="{stubs}:$PATH"\n')
    for name, body in {
        "pgrep": 'case "$*" in *"livekit-server --dev"*|*"sky.agent start"*) exit 0;; esac; exit 1',
        "pkill": "exit 1",
        "lsof": "exit 1",
        "python": f'''case "$1 $2" in
  "-m web.server") exec sleep 600;;
  "-m sky.client") shift 2; exec {shlex.join(client)} "$@";;
esac''',
    }.items():
        (stubs / name).write_text(f"#!/bin/bash\n{body}\n")
        (stubs / name).chmod(0o755)
    (tmp / "run.sh").write_bytes((ROOT / "run.sh").read_bytes())
    (tmp / "run.sh").chmod(0o755)

    def child():
        signal.signal(signal.SIGINT, signal.SIG_IGN if ignore_sigint else signal.SIG_DFL)
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    tty, slave = pty.openpty()
    env = {k: v for k, v in os.environ.items() if k != "SKY_DESKTOP_ONLY"} | {"PYTHONPATH": str(ROOT)}
    proc = subprocess.Popen([str(tmp / "run.sh"), *args], cwd=tmp, stdin=slave, stdout=slave, stderr=slave,
                            start_new_session=True, preexec_fn=child, env=env)
    os.close(slave)
    out = bytearray()

    def drain():
        with contextlib.suppress(OSError):
            while data := os.read(tty, 4096):
                out.extend(data)

    threading.Thread(target=drain, daemon=True).start()
    procs = {proc.pid}
    try:
        t = time.time()
        while b"computer ready" not in out and proc.poll() is None and time.time() - t < 60:
            time.sleep(0.05)
        assert b"computer ready" in out, out.decode(errors="replace")
        procs = tree(proc.pid)
        t = time.time()
        os.write(tty, b"\x03")
        while (proc.poll() is None or alive(procs)) and time.time() - t < 10:
            time.sleep(0.05)
        took, left = time.time() - t, alive(procs)
    finally:
        for line in alive(procs | tree(proc.pid)):
            os.kill(int(line.split()[0]), signal.SIGKILL)
    return took, left, out.decode(errors="replace")


@pytest.mark.parametrize("ignore_sigint", [False, True])
def test_ctrl_c_stops_everything(tmp_path, ignore_sigint):
    took, left, out = ctrl_c(tmp_path, ["desktop", "--fake-backend"], CLIENT, ignore_sigint)
    assert not left and took < 3, (took, left, out)
    assert "disconnected" in out  # the client closed itself, not killed


def test_a_client_that_does_not_close_is_killed(tmp_path):
    stuck = [sys.executable, "-c", "import signal, time; signal.signal(signal.SIGINT, signal.SIG_IGN); "
             "print('computer ready', flush=True); time.sleep(600)"]
    took, left, out = ctrl_c(tmp_path, ["desktop"], stuck, False)
    assert not left and took < 4, (took, left, out)


# Opt-in: on 12-20 04:33 UTC capture started here was declined ("The user declined TCCs") and then hung,
# while the desktop series' own capture was "stopped by the system".
@pytest.mark.skipif(not os.environ.get("SKY_DESKTOP_REAL"), reason="real screen capture and input tap; SKY_DESKTOP_REAL=1")
def test_ctrl_c_stops_the_desktop_capture_and_input_tap(tmp_path):
    took, left, out = ctrl_c(tmp_path, ["desktop"], CLIENT, True)
    assert not left and took < 3, (took, left, out)
    assert "disconnected" in out
