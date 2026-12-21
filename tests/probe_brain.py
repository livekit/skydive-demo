"""How long the text brain's decision takes on each Gemini Flash model, on canned requests. Needs GOOGLE_API_KEY in
the environment; it never prints it.

    python -m tests.probe_brain                                   # every Flash model the key serves, 1 run each
    python -m tests.probe_brain --models gemini-3.1-flash-lite,gemini-2.5-flash-lite --runs 3

The screens are the start page, the form and Wikipedia's main page in a headless browser: a screenshot and the
element list the computer sends. Step 1 finds which thinking and schema settings each model takes, and whether it
still thinks. Step 2 times each input (the list only, the list and a small screenshot, the full screenshot as in the
first live runs) on each request, streamed: first chunk and whole answer. Writes out/probe_brain/<time>.json.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import time
from pathlib import Path

from google import genai
from google.genai import errors, types
from PIL import Image

from sky import text_brain as tb
from sky.browser import ELEMENTS_JS

PAGES = Path(__file__).parent / "pages"
SCREENS = {"start": "file://" + str(PAGES / "start.html"), "form": "file://" + str(PAGES / "form.html"),
           "wiki": "https://en.wikipedia.org/wiki/Main_Page"}
OPENED = '- 1 s ago, you started on the words so far: act ["open wikipedia.org"]'
FORM = "Fill in this form. Name Ada Lovelace, email ada at example dot com, track Training. Don't submit it."
# (name, screen, timeline, heard, done speaking, right answer)
CASES = [
    ("t1 early", "start", [], "Open Wikipedia and", False, lambda d: d["kind"] == "act" and "open" in str(d.get("lines"))),
    ("t1 end", "start", [OPENED], "Open Wikipedia and search for WebRTC.", True, lambda d: d["kind"] in ("do", "act")),
    ("form early", "form", [], "Fill in this form. Name Ada Lovelace, email", False,
     lambda d: d["kind"] == "act" and str(d.get("lines")).startswith("['click")),
    ("form end", "form", [], FORM, True, lambda d: d["kind"] == "do"),
    ("wiki search", "wiki", [], "Search for Raspberry Pi.", True, lambda d: d["kind"] in ("do", "act")),
    ("to Sam", "wiki", [], "Hey Sam, can you open the window? It's really hot in here.", True,
     lambda d: d["kind"] in ("ignore", "wait")),
    ("podcast", "wiki", [], "Welcome back to the show. Last week my co-host opened Wikipedia and", False,
     lambda d: d["kind"] == "wait"),
]
THINKING = {"budget 0": types.ThinkingConfig(thinking_budget=0),
            "minimal": types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL), "default": None}
SYSTEM = tb.system(executor=True, desktop=False)


async def screens() -> dict[str, dict]:
    from playwright.async_api import async_playwright
    out = {}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 1280, "height": 800})
        for name, url in SCREENS.items():
            await page.goto(url, wait_until="load")
            await page.wait_for_timeout(500)
            full = await page.screenshot(type="jpeg", quality=80)
            listed = []
            for i, e in enumerate((await page.evaluate(ELEMENTS_JS))[:60], 1):
                x, y, w, h = e["box"]
                label = ' "{}"'.format(e["name"].replace('"', "'")) if e["name"] else ""
                listed.append(f'#{i} {e["role"]}{label}{" on" if e.get("on") else ""} '
                              f'{(x + w / 2) / 1.28:.0f},{(y + h / 2) / 0.8:.0f}')
            out[name] = {"full": full, "small": shrink(full), "listed": "\n".join(listed)}
        await browser.close()
    return out


def shrink(jpeg: bytes) -> bytes:
    import io
    img = Image.open(io.BytesIO(jpeg))
    img.thumbnail((768, 480))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=70)
    return buf.getvalue()


def config(think, schema: bool, low: bool = False) -> types.GenerateContentConfig:
    return types.GenerateContentConfig(
        system_instruction=SYSTEM, temperature=0.2, max_output_tokens=1024, response_mime_type="application/json",
        response_json_schema=tb.schema(True) if schema else None, thinking_config=think,
        media_resolution=types.MediaResolution.MEDIA_RESOLUTION_LOW if low else None)


def contents(case: tuple, screen: dict, variant: str) -> list[types.Content]:
    _, _, timeline, heard, done, _ = case
    image = {"list": None, "list+small": screen["small"], "full": screen["full"]}[variant]
    text = tb.prompt(timeline, "nothing runs on the screen.", heard, done, "" if variant == "full" else screen["listed"],
                     image is not None)
    parts = [types.Part.from_text(text=text)] + ([types.Part.from_bytes(data=image, mime_type="image/jpeg")] if image else [])
    return [types.Content(role="user", parts=parts)]


async def call(client, model: str, cfg, body) -> dict:
    t0 = time.time()
    first, text, usage = None, "", None
    async for chunk in await client.aio.models.generate_content_stream(model=model, contents=body, config=cfg):
        first = first or time.time()
        text += chunk.text or ""
        usage = chunk.usage_metadata or usage
    done = time.time()
    return {"first_ms": round(1000 * (first - t0)), "ms": round(1000 * (done - t0)), "text": text,
            "tokens": usage and [usage.prompt_token_count, usage.thoughts_token_count, usage.candidates_token_count]}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models")
    ap.add_argument("--runs", type=int, default=1)
    args = ap.parse_args()
    client = genai.Client(http_options=types.HttpOptions(timeout=20_000, api_version="v1beta"))
    if args.models:
        models = args.models.split(",")
    else:
        models = sorted([m.name.removeprefix("models/") async for m in await client.aio.models.list()
                         if "flash" in m.name and "generateContent" in (m.supported_actions or [])
                         and not re.search(r"live|tts|image|audio|eap", m.name)], key=tb._rank)
    shots = await screens()
    print("models:", ", ".join(models), "\nlist lines:", {k: v["listed"].count("\n") + 1 for k, v in shots.items()}, flush=True)
    report = {"models": {}}
    probe = CASES[1]
    for model in models:
        # Step 1: which settings it takes, and whether it still thinks
        settings = {}
        try:
            await call(client, model, config(None, True), contents(probe, shots[probe[1]], "list"))  # connection warm
        except errors.APIError as e:  # gemini-4-flash-compaction-eap: "only supports Interactions API"
            print(f"{model}: skipped, {e.code} {str(e)[:120]}", flush=True)
            continue
        for (tname, think) in THINKING.items():
            for schema in (True, False):
                key = f"{tname}, {'schema' if schema else 'json only'}"
                try:
                    r = await call(client, model, config(think, schema), contents(probe, shots[probe[1]], "list"))
                    settings[key] = {k: r[k] for k in ("ms", "first_ms", "tokens")}
                except errors.APIError as e:
                    settings[key] = {"error": f"{e.code} {str(e)[:120]}"}
                print(f"{model:28} {key:24} {settings[key]}", flush=True)
        # Step 2 uses the schema, as the brain does: without it the JSON came back without "kind" (12-20 probe).
        ok = [k for k, v in settings.items() if "error" not in v and k.endswith("schema")]
        if not ok:
            report["models"][model] = {"settings": settings}
            continue
        best = min(ok, key=lambda k: ((settings[k]["tokens"] or [0, 0])[1] or 0, settings[k]["ms"]))
        think, schema = THINKING[best.split(", ")[0]], True
        # Step 2: each input on each request
        rows = {}
        for variant in ("list", "list+small", "full"):
            ms, first, right, tokens = [], [], 0, []
            for case in CASES:
                for _ in range(args.runs):
                    try:
                        r = await call(client, model, config(think, schema, low=variant == "list+small"),
                                       contents(case, shots[case[1]], variant))
                        d = json.loads(r["text"])
                        right += bool(case[5](d))
                    except Exception as e:  # noqa: BLE001 - a probe reports what failed and goes on
                        print(f"  {model} {variant} {case[0]}: {e!r}"[:200], flush=True)
                        continue
                    ms.append(r["ms"])
                    first.append(r["first_ms"])
                    tokens.append(r["tokens"])
                    print(f"  {model} {variant:10} {case[0]:12} {r['ms']:5} ms  {r['tokens']}  {r['text'][:110]}", flush=True)
            n = len(CASES) * args.runs
            rows[variant] = {"p50_ms": statistics.median(ms) if ms else None, "max_ms": max(ms, default=None),
                             "p50_first_ms": statistics.median(first) if first else None, "right": f"{right}/{n}",
                             "prompt_tokens": statistics.median(t[0] for t in tokens if t) if tokens else None}
        report["models"][model] = {"settings": settings, "used": best, "inputs": rows}
    print("\n| model | input | p50 ms | max ms | p50 first chunk ms | right | prompt tokens |\n| --- | --- | --- | --- | --- | --- | --- |")
    for model, m in report["models"].items():
        for variant, r in m.get("inputs", {}).items():
            print(f"| {model} ({m['used']}) | {variant} | {r['p50_ms']} | {r['max_ms']} | {r['p50_first_ms']} | {r['right']} | "
                  f"{r['prompt_tokens']} |")
    out = Path("out/probe_brain") / f"{time.strftime('%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1))
    print("written", out)


if __name__ == "__main__":
    asyncio.run(main())
