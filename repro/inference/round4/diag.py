"""#59: why Flash through the gateway decides differently. Replays the no-screenshot cases (inf matched the logged
decision 62% there too, direct Flash 91%) through arms that each change one thing.

Run from wt/skydive-inf4 with env.sh sourced (SKY_INFERENCE=stt): python diag.py CASES OUT.jsonl
"""
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, ".")
from google import genai  # noqa: E402
from google.genai import types  # noqa: E402
from livekit.agents import inference  # noqa: E402
from livekit.agents.inference._utils import get_inference_headers  # noqa: E402
from livekit.agents.inference.llm import create_access_token  # noqa: E402

from sky import routes  # noqa: E402
from sky import text_brain as brain  # noqa: E402

direct = genai.Client(http_options=types.HttpOptions(timeout=20_000, api_version="v1beta"))
lk = inference.LLM(model="google/gemini-2.5-flash", reasoning="none")


async def flash(case, system_role=True, temperature=0.2):
    sys_text, schema = case["system"], brain.schema(case["executor"])
    parts = [types.Part.from_text(text=case["prompt"])]
    if not system_role:
        parts.insert(0, types.Part.from_text(text=sys_text))
    r = await direct.aio.models.generate_content(model="gemini-2.5-flash", contents=[types.Content(role="user", parts=parts)],
        config=types.GenerateContentConfig(
            system_instruction=sys_text if system_role else None, temperature=temperature, max_output_tokens=1024,
            response_mime_type="application/json", response_json_schema=schema,
            thinking_config=types.ThinkingConfig(thinking_budget=0)))
    return json.loads(r.text), r.model_version


async def gateway(case, system_role=True, temperature=0.2):
    sys_text, schema = case["system"], brain.schema(case["executor"])
    messages = ([{"role": "system", "content": sys_text}, {"role": "user", "content": case["prompt"]}] if system_role
                else [{"role": "user", "content": sys_text + "\n\n" + case["prompt"]}])
    routes.use_key(lk)
    lk._client.api_key = create_access_token(lk._opts.api_key, lk._opts.api_secret)
    stream = await lk._client.chat.completions.create(
        model="google/gemini-2.5-flash", messages=messages, temperature=temperature, max_tokens=1024,
        reasoning_effort="none", stream=True, stream_options={"include_usage": True},
        response_format={"type": "json_schema", "json_schema": {"name": "sky_decision", "schema": schema}},
        extra_headers=get_inference_headers())
    text, model = [], None
    async for chunk in stream:
        model = model or chunk.model
        text += [c.delta.content for c in chunk.choices if c.delta and c.delta.content]
    return json.loads("".join(text)), model


ARMS = {
    "gw": lambda c: gateway(c),
    "gw_sysuser": lambda c: gateway(c, system_role=False),
    "gw_t0": lambda c: gateway(c, temperature=0.0),
    "flash_sysuser": lambda c: flash(c, system_role=False),
    "flash_t1": lambda c: flash(c, temperature=1.0),
}


async def main(cases: Path, out: Path) -> None:
    files = [p for p in sorted(cases.glob("*.json")) if not json.loads(p.read_text())["image"]]
    gate = asyncio.Semaphore(6)
    f = open(out, "a")

    async def one(path, arm):
        case = json.loads(path.read_text())
        async with gate:
            t0 = time.perf_counter()
            try:
                (d, model), err = await ARMS[arm](case), None
            except Exception as e:  # noqa: BLE001 - one failed call is a row
                d, model, err = None, None, repr(e)[:300]
            f.write(json.dumps({"case": path.stem, "arm": arm, "kind": d and d.get("kind"), "decision": d, "model": model,
                                "ms": round(1000 * (time.perf_counter() - t0)), "error": err,
                                "live": case["decision"].get("kind")}) + "\n")
            f.flush()

    await asyncio.gather(*(one(p, a) for p in files for a in ARMS))
    print(len(files), "cases")


asyncio.run(main(Path(sys.argv[1]), Path(sys.argv[2])))
