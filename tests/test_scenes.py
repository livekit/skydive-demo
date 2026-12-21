"""tests/scenes.py offline: the mic WAV and its speech times, the numbers, verdicts, report and the desktop plumbing."""

import asyncio
import json
import shutil
import wave
from datetime import datetime, timezone

import numpy as np
import pytest

from sky.client import SAMPLE_RATE
from tests import scenes as sc


def meter(pcm: np.ndarray, t0: float, phase: float) -> list[list[float]]:
    """The voice page's level meter (tests/live_path.py METERS_JS): a 2048-sample window read every 20 ms, above 0.01
    RMS is sound, 0.5 s below it ends a stretch."""
    x = pcm.astype(np.float32) / 32768
    segs, loud, last, t = [], False, 0.0, phase
    while t * SAMPLE_RATE < len(x):
        w = x[max(0, int(t * SAMPLE_RATE) - 2048):int(t * SAMPLE_RATE)]
        now = t0 + t
        if len(w) and np.sqrt((w ** 2).mean()) > 0.01:
            if not loud:
                segs.append([now, now])
            loud, last = True, now
            segs[-1][1] = now
        elif loud and now - last > 0.5:
            loud = False
        t += 0.02
    return segs


def tone(seconds: float) -> np.ndarray:
    t = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
    return (8000 * np.sin(2 * np.pi * 220 * t)).astype(np.int16)


def test_every_scene_is_well_formed():
    assert list(sc.SCENES) == [f"S{k}" for k in range(9)] + ["S8b", "E1", "E2"]
    for s in sc.SCENES.values():
        assert s.default in s.modes
        for mode in s.modes:
            lines = s.script(mode)
            assert lines[0].at is not None and any(x.request for x in lines)
            assert all(x.who in sc.VOICES for x in lines)
            fixed = [x.at for x in lines if x.at is not None]
            assert fixed == sorted(fixed)
    assert sc.SCENES["S4"].modes == ("desktop",) and sc.SCENES["S6"].default == "desktop"
    assert [x.text for x in sc.SCENES["S1"].lines[1:12]] == [f"{w}." for w in sc.ARROWS]
    assert {x.who for x in sc.SCENES["S3"].lines if not x.request} == {"Ryan"}
    assert sc.SCENES["S6"].script("browser")[0].text != sc.SCENES["S6"].script("desktop")[0].text


def test_audible_is_the_first_and_last_loud_10_ms():
    pcm = np.concatenate([np.zeros(SAMPLE_RATE // 2, np.int16), tone(1.0), np.zeros(SAMPLE_RATE // 4, np.int16)])
    assert sc.audible(pcm) == pytest.approx((0.5, 1.5))


def test_wav_from_real_say_in_two_voices(tmp_path):
    lines = [sc.Line(1.0, "Left."), sc.Line(1.85, "Down."), sc.Line(None, "Speed matters.", who="Ryan", gap=0.5)]
    rows = sc.build_wav(tmp_path / "mic.wav", lines, tail=2.0)
    with wave.open(str(tmp_path / "mic.wav")) as w:
        assert (w.getframerate(), w.getnchannels()) == (SAMPLE_RATE, 1)
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    assert rows[-1]["wav_s"] == pytest.approx(len(pcm) / SAMPLE_RATE, abs=0.01)
    assert [r["voice"] for r in rows] == ["Samantha", "Samantha", "Daniel"]
    assert rows[2]["at"] > rows[1]["audible"][1] + 0.5
    for k, r in enumerate(rows):  # each line's audible span, measured again in the mixed file
        nxt = int(rows[k + 1]["at"] * SAMPLE_RATE) if k + 1 < len(rows) else len(pcm)
        a, b = sc.audible(pcm[int(r["at"] * SAMPLE_RATE):nxt])
        assert r["audible"] == pytest.approx([r["at"] + a, r["at"] + b], abs=0.011)
        assert r["at"] <= r["audible"][0] < r["audible"][1]


def test_overlapping_lines_are_refused(tmp_path):
    with pytest.raises(ValueError, match="before line 0 ends"):
        sc.build_wav(None, [sc.Line(1.0, "As fast as you possibly can."), sc.Line(1.5, "Left.")], tail=1)


def test_the_meter_finds_when_the_wav_started():
    rows, parts, at = [], [np.zeros(SAMPLE_RATE, np.int16)], 1.0
    for seconds, gap in ((0.4, 0.45), (0.4, 0.45), (0.4, 2.0), (2.5, 1.5), (1.2, 3.0)):
        rows.append({"audible": [round(at, 2), round(at + seconds, 2)]})
        parts += [tone(seconds), np.zeros(int(gap * SAMPLE_RATE), np.int16)]
        at += seconds + gap
    pcm = np.concatenate(parts)
    for phase in (0.0, 0.007, 0.013, 0.019):
        segs = meter(pcm, 1_000.0, phase)
        assert len(segs) == 3  # the first three lines are one stretch to the meter
        t0, matched = sc.align(segs, rows, 999.2)
        assert abs(t0 - 1_000.0) < 0.012 and len(matched) == 3
        t0, matched = sc.align(segs[1:], rows, 999.2)  # the meter started after the first words
        assert abs(t0 - 1_000.0) < 0.012 and len(matched) == 2
    assert sc.align([], rows, 999.2) == (None, [])
    assert sc.align(segs, rows, 900.0) == (None, [])  # no start that close to pressing Start talking


def speech(*spans, request=True):
    return [{"who": "Ari", "text": f"line {k}", "request": request, "start": a, "end": b} for k, (a, b) in enumerate(spans)]


def act(cid, recv, start, line="click 500 500", source="model"):
    return [{"kind": "cmd_recv", "cmd_id": cid, "ts": recv, "source": source},
            {"kind": "action", "cmd_id": cid, "line": line, "start": start, "end": start + 0.1, "result": "ok", "ts": start + 0.1}]


def test_numbers_time_each_line_to_its_first_action():
    sp = speech((10, 12), (20, 21), (30, 31))
    client = act("a", 12.5, 12.8, "wait 500") + act("b", 13.0, 13.4) + act("c", 13.5, 13.6) + act("d", 19.0, 19.2) \
        + [{"kind": "cmd_needs_ok", "ask": "click \"Send\""}]
    n = sc.numbers(sp, client)
    assert [r["first_action_s"] for r in n["lines"]] == [1.4, None, None]
    assert n["requests_answered"] == "1/3" and n["first_action_p50_s"] == 1.4
    assert n["held_for_ok"] == ['click "Send"'] and [a["line"] for a in n["actions"]][0] == "click 500 500"
    early = sc.numbers(speech((10, 12)), act("e", 11.0, 11.5))  # acted before the words were over
    assert early["lines"][0]["first_action_s"] == -0.5
    talk = sc.numbers(speech((10, 12), request=False), act("f", 12.5, 13.0))
    assert talk["first_action_p50_s"] is None and talk["lines"][0]["first_action_s"] == 1.0


def test_verdicts():
    fast, slow = {"first_action_p50_s": 1.2}, {"first_action_p50_s": 2.5}
    s1 = sc.SCENES["S1"]
    v = sc.verdict(s1, "browser", {"bars": {}, "note": "no judge"}, fast)
    assert v["ok"] is None and v["note"] == "no judge" and len(v["bars"]) == 1
    v = sc.verdict(s1, "browser", {"bars": {"arrows in order": True, "closed": {"ok": True, "value": "tab"}}}, fast)
    assert v["ok"] is True and v["bars"]["arrows in order"] == {"ok": True}
    assert sc.verdict(s1, "browser", {"bars": {"arrows in order": True}}, slow)["ok"] is False
    assert sc.verdict(s1, "browser", {"bars": {"arrows in order": False}}, fast)["ok"] is False
    assert sc.verdict(s1, "browser", {"ok": True, "bars": {"one content item": False}}, fast)["ok"] is True


def test_judge_without_scene_judges(monkeypatch):
    def gone(name):
        raise ModuleNotFoundError(name)
    monkeypatch.setattr(sc.importlib, "import_module", gone)
    assert sc.judge("S1", {}, [], [], [])["bars"] == {}


def test_a_judge_that_breaks_fails_its_run(monkeypatch):
    class Broken:
        @staticmethod
        def judge(*a):
            raise KeyError("score")
    monkeypatch.setattr(sc.importlib, "import_module", lambda name: Broken)
    assert sc.judge("S1", {}, [], [], [])["bars"]["judge ran"]["ok"] is False


def test_desktop_env_confines_each_scene():
    base = {"PATH": "/bin", "SKY_DESKTOP_ONLY": "1", "SKY_DESKTOP_APPS": "Finder"}
    s4 = sc.desktop_env(sc.SCENES["S4"], base, None)
    assert s4["SKY_DESKTOP_APPS"] == "Finder,QuickTime Player" and "SKY_DESKTOP_ONLY" not in s4 and s4["SKY_OVERLAY"] == "0"
    s0 = sc.desktop_env(sc.SCENES["S0"], base, 4242)
    assert s0["SKY_DESKTOP_ONLY"] == "4242" and "SKY_DESKTOP_APPS" not in s0 and s0["SKY_OVERLAY"] == "1"
    assert sc.desktop_env(sc.SCENES["S6"], base, None)["SKY_OVERLAY"] == "1"
    assert base["SKY_DESKTOP_ONLY"] == "1" and s0["PATH"] == "/bin"
    assert sc.SCENES["S4"].start_in("desktop") == "" and sc.SCENES["S6"].start_in("browser") == sc.EXCALIDRAW


def test_the_video_is_placed_only_where_nothing_else_is(tmp_path):
    src = tmp_path / "devday_demo.mov"
    src.write_bytes(b"ours")
    folder = tmp_path / "Videos"
    placed = sc.place_video(src, folder)  # no folder: both are ours
    assert (folder / "DevDay demo.mov").read_bytes() == b"ours" and placed == [folder / "DevDay demo.mov", folder]
    assert sc.place_video(src, folder) == placed  # left from an earlier batch: still ours
    sc.remove_placed(placed, src)
    assert not folder.exists()
    folder.mkdir()
    (folder / "holiday.mov").write_bytes(b"Roy's")
    placed = sc.place_video(src, folder)
    assert placed == [folder / "DevDay demo.mov"]
    sc.remove_placed(placed, src)
    assert [p.name for p in folder.iterdir()] == ["holiday.mov"]
    (folder / "DevDay demo.mov").write_bytes(b"Roy's own demo")
    with pytest.raises(FileExistsError):
        sc.place_video(src, folder)
    sc.remove_placed([folder / "DevDay demo.mov", folder], src)  # never what is not ours
    assert (folder / "DevDay demo.mov").read_bytes() == b"Roy's own demo"


def test_scenes_skip_what_is_not_there(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "PAGES", tmp_path)
    mail = sc.Scene("S2", "", sc.page("mail.html"), (sc.Line(1, "Hi."),))
    assert "is not there yet" in sc.missing(mail, "browser")
    (tmp_path / "mail.html").write_text("<p>")
    assert sc.missing(sc.Scene("S2", "", sc.page("mail.html"), (sc.Line(1, "Hi."),)), "browser") is None
    monkeypatch.setattr(sc, "ASSETS", tmp_path / "assets")
    assert "no devday_demo video" in sc.missing(sc.SCENES["S4"], "desktop")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets/devday_demo.mp4").write_bytes(b"ours")
    monkeypatch.setattr(sc, "VIDEOS", tmp_path / "Videos")
    (tmp_path / "Videos").mkdir()
    (tmp_path / "Videos/DevDay demo.mp4").write_bytes(b"Roy's")
    assert "not ours" in sc.missing(sc.SCENES["S4"], "desktop")
    shutil.rmtree(tmp_path / "Videos")
    monkeypatch.setattr(sc, "ROOT", tmp_path)
    (tmp_path / "sky").mkdir()
    (tmp_path / "sky/desktop.py").write_text("only_pid = None\n")
    assert "SKY_DESKTOP_APPS" in sc.missing(sc.SCENES["S6"], "desktop")
    assert sc.missing(sc.SCENES["S6"], "browser") is None
    (tmp_path / "sky/desktop.py").write_text("os.environ.get('SKY_DESKTOP_APPS')\n")
    assert sc.missing(sc.SCENES["S4"], "desktop") is None


def test_wait_until_is_today_utc():
    t = datetime.fromtimestamp(sc.deadline("21:30"), timezone.utc)
    assert (t.hour, t.minute, t.date()) == (21, 30, datetime.now(timezone.utc).date())
    assert sc.deadline(None) is None


def test_eval_rejudges_an_old_failure_separately_from_latency(tmp_path):
    d = tmp_path / "game"
    d.mkdir()
    (d / "verdict.json").write_text(json.dumps(dict(scene="E2", mode="browser", ok=False)))
    log = [dict(key=k, t=4 + i * 0.41) for i, k in enumerate(["ArrowDown", "ArrowLeft"] * 45)]
    (d / "page_state.json").write_text(json.dumps(dict(log=log, extra=dict(score=408))))
    (d / "script.json").write_text(json.dumps(dict(lines=[dict(start=0, end=1, text="Play")])))
    (d / "client.jsonl").write_text("".join(json.dumps(e) + "\n" for e in act("a", 3.9, 4.0)))
    assert sc.evaluate(tmp_path)["all"] == dict(passed=1, runs=1, timed_requests=1, first_action_p50_s=3)


def test_report_over_run_folders(tmp_path):
    def run(name, v):
        (tmp_path / name).mkdir()
        (tmp_path / name / "verdict.json").write_text(json.dumps(v))
    lat = "speech end → first action p50 ≤ 2.0 s"
    for i, ok in enumerate((True, True, False)):
        run(f"S1-browser-120000-{i}", {"scene": "S1", "mode": "browser", "ok": ok,
                                        "bars": {lat: {"ok": True}, "arrows in order": {"ok": ok}}})
    run("S7-browser-120500-0", {"scene": "S7", "mode": "browser", "ok": False, "error": "RuntimeError('the agent never joined')"})
    run("S3-browser-121000-0", {"scene": "S3", "mode": "browser", "ok": None, "bars": {lat: {"ok": False}}})
    sc.skip(tmp_path, "S4", "desktop", "the screen is locked")
    text = sc.report(tmp_path)
    rows = [r.split() for r in text.splitlines()]
    assert ["S1", "browser", "2/3", "speech"] == rows[1][:4] and rows[1][-1] == "3/3"
    assert rows[2][-2:] == ["order", "2/3"]
    assert "0/1 (1 not judged)" in text
    assert "agent never joined" in text and "S4 desktop: the screen is locked" in text


def test_dry_builds_the_wav_and_prints_the_command(tmp_path, capsys):
    asyncio.run(sc.main(["s8", "S0", "--mode", "desktop", "--dry", "--out", str(tmp_path)]))
    out = capsys.readouterr().out
    assert (tmp_path / "S8-desktop/mic.wav").exists() and (tmp_path / "S0-desktop/mic.wav").exists()
    assert "Click the blue button every time it appears." in out and "run.sh desktop --log" in out
    assert "SKY_DESKTOP_ONLY='<dedicated window pid>'" in out and "SKY_OVERLAY='1'" in out
    with pytest.raises(SystemExit, match="S4 runs only in desktop"):
        asyncio.run(sc.main(["S4", "--mode", "browser", "--dry", "--out", str(tmp_path)]))


def test_a_run_folder_from_its_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(sc.importlib, "import_module", lambda name: type("J", (), {"judge": staticmethod(
        lambda scene, state, log, client, speech: {"bars": {"keys logged": len(log) == 2, "speech": speech[1]["end"]}})}))
    rows = [{"who": "Ari", "voice": "Samantha", "text": "Press new game.", "request": True, "at": 6.0, "audible": [6.01, 7.2]},
            {"who": "Ari", "voice": "Samantha", "text": "Left.", "request": True, "at": 14.0, "audible": [14.01, 14.34],
             "wav_s": 30.0}]
    joined = 1000.0
    snap = {"meters": {"mic": {"segs": [[1006.53, 1007.2], [1014.53, 1014.8]]}}, "log": ["you: Press new game.", "sky: Done."]}
    (tmp_path / "client.jsonl").write_text("".join(json.dumps(e) + "\n" for e in act("a", 1007.0, 1008.0) + act("b", 1015.0, 1015.1)))
    state = {"url": "https://play2048.co/", "log": [{"key": "ArrowLeft"}, {"key": "ArrowLeft"}]}
    v = sc.finish(sc.SCENES["S1"], "browser", tmp_path, "sc-s1-1", rows, snap, joined, state)
    script = json.loads((tmp_path / "script.json").read_text())
    t0 = 1000.52 - sc.METER_LAG_S  # both stretches 6.53 - 6.01 s after the click
    assert script["t0"] == pytest.approx(t0) and script["alignment"]["method"] == "meter"
    assert script["lines"][1]["end"] == pytest.approx(t0 + 14.34, abs=0.001)
    nums = json.loads((tmp_path / "numbers.json").read_text())
    assert [r["first_action_s"] for r in nums["lines"]] == pytest.approx([1008.0 - t0 - 7.2, 1015.1 - t0 - 14.34], abs=0.006)
    assert nums["transcript"][1] == "sky: Done." and nums["room"] == "sc-s1-1"
    assert v["ok"] is True and v["bars"]["keys logged"] == {"ok": True}
    assert json.loads((tmp_path / "verdict.json").read_text()) == v
    assert json.loads((tmp_path / "page_state.json").read_text()) == state
