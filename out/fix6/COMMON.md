# Fix round 6: rules for workers Q, R, S (23:40 UTC 12-19 → 01:00 UTC 12-20)

Project: /Users/roy/Desktop/livekit/skydive-demo (own git repo, venv .venv, Python 3.12). A voice agent (sky/agent.py, Gemini Live + a fast executor model on a Modal GPU) drives a computer client (sky/client.py) over LiveKit; browser mode (sky/browser.py, Playwright Chromium) and desktop mode (sky/desktop.py, the real Mac). README.md explains the parts and "Check it" the harness.

Input: out/verify5/REPORT.md, the latest verifier's findings. Its probes are in out/verify5/ (probes5.py, gate_probes5.py, answer_probe5.py, okayscan.py, confirmscan.py, locked.sh, pages/). Copy what you change into out/fix6/<you>/ and write outputs there.

- Commit only files you own (listed in your brief), small commits, message says what changed. End each commit message with: Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>. A change someone else's file needs goes to out/fix6/<you>-patches/<name>.diff; tell its owner in out/fix6/<you>-to-<them>.txt (append, with the UTC time).
- Every live run (joins the room with the agent, the executor or the desktop) takes the shared lock: `mkdir out/.live.lock` succeeds = yours; `rmdir out/.live.lock` when done; if taken, wait. Keep each hold short (one batch). Worker J's desktop series may take it if Roy leaves the Mac unlocked; that's expected.
- Agent worker: `pgrep -f "sky.agent start"`; restart with scripts/await_keys_and_start_agent.sh (Keychain keys, no prompt). Agent code changes take effect in new job processes.
- GPU: an H100 is up (out/fast/url) until about 02:55 UTC. Only the lead starts or stops it. Never run scripts/fast_up.sh or scripts/fast_down.sh (its pkill ends every local modal process). If the URL dies, say so and do headless work.
- Check `uptime` before latency runs and record the load. An unrelated job (`lggrpo...value_probe fit`, another session's) sometimes loads the Mac to 20-40; leave it alone and do latency runs when load < 4.
- Code style: as light as possible; comments say why, never what; no checks for cases that can't happen; no single-use helpers that add no meaning.
- Boundaries: no pushes, PRs, posts or messages to people; don't run `op` or read secrets, keychains or other processes' environments; don't kill processes you didn't start; desktop input only through tests/run_desktop.py (it gates on Roy idle ≥ 300 s and a locked screen) — run only the pure desktop tests (tests/test_desktop_pure.py).
- Deliver by 01:00 UTC; stop live runs by then whatever state they are in: reply with a table per item (before → after, the command or file that shows it), your commits, your decisions numbered one line each, and what still gets through. Say plainly what you did not reach.
- A fresh verifier starts at 01:05 UTC on whatever is committed. Commit each fix as soon as it is checked; nothing uncommitted counts.
- Run `.venv/bin/python -m pytest tests -q` before your last commit; it must stay green (418 passed now).
