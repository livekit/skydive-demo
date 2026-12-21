"""python app/guard.py CMD...: runs CMD in its own process group and stops it once our stdin closes.

Skydive.app holds the other end of that pipe, so CMD ends whenever the app does, a crash included:
the computer client must never stay in control of the Mac with no app left to stop it.
"""

import os
import signal
import subprocess
import sys
import threading
import time

GRACE_S = 3.0


def kill_group(pgid: int) -> None:
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def main() -> int:
    child = subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL, start_new_session=True)
    # A Ctrl-C or kill meant for the app must not take us down before the child: the app's exit closes stdin.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)

    def stop_on_eof() -> None:
        sys.stdin.buffer.read()
        child.send_signal(signal.SIGINT)  # the client closes its browser on SIGINT, as on Ctrl-C
        time.sleep(GRACE_S)
        kill_group(child.pid)

    threading.Thread(target=stop_on_eof, daemon=True).start()
    code = child.wait()
    kill_group(child.pid)  # a killed client's Playwright driver would outlive it
    return code


if __name__ == "__main__":
    sys.exit(main())
