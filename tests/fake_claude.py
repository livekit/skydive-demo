#!/usr/bin/env python3
"""Stand-in for Claude Code in test rooms (t-*): speaks its stream-json, writes one script and
takes about 15 s, long enough that the voice loop has to keep going while it works."""

import json
import os
import time

NAME = "rename_screenshots.py"
CODE = '''from pathlib import Path
import datetime

for p in Path.home().joinpath("Desktop").glob("Screenshot*.png"):
    day = datetime.datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H.%M.%S")
    p.rename(p.with_name(f"Screenshot {day}.png"))
'''


def out(ev: dict) -> None:
    print(json.dumps(ev), flush=True)


out({"type": "system", "subtype": "init", "tools": ["Edit", "Read", "Write"]})
time.sleep(5)
open(NAME, "w").write(CODE)
out({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Write",
                                                   "input": {"file_path": os.path.abspath(NAME), "content": CODE}}]}})
time.sleep(10)
out({"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0,
     "result": f"I wrote {NAME}, a script that renames the screenshots on your desktop by the date they were taken. "
               f"Run it with python3 {NAME}."})
