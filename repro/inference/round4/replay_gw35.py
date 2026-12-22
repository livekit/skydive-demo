"""#59: the fair pair. Direct "gemini-2.5-flash" is served by Google as gemini-3.5-flash-lite, while the gateway's
google/gemini-2.5-flash is LiveKit's Gemma 4 31B. So ask the gateway for google/gemini-3.5-flash-lite by name and
compare with the direct arm of exact.jsonl. Run like diag.py: python replay_gw35.py CASES OUT.jsonl
"""
import asyncio
import base64
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, ".")
from livekit.agents import inference  # noqa: E402
from livekit.agents.inference._utils import get_inference_headers  # noqa: E402
from livekit.agents.inference.llm import create_access_token  # noqa: E402

from sky import routes  # noqa: E402
from sky import text_brain as brain  # noqa: E402

MODEL = "google/gemini-3.5-flash-lite"
lk = inference.LLM(model=MODEL)


async def gateway(case, jpeg, effort):
    user = [{"type": "text", "text": case["prompt"]}]
    if jpeg:
        user.append({"type": "image_url", "image_url": {
            "url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode(), "detail": "low"}})
    routes.use_key(lk)
    lk._client.api_key = create_access_token(lk._opts.api_key, lk._opts.api_secret)
    stream = await lk._client.chat.completions.create(
        model=MODEL, messages=[{"role": "system", "content": case["system"]}, {"role": "user", "content": user}],
        temperature=0.2, max_tokens=1024, stream=True, stream_options={"include_usage": True},
        response_format={"type": "json_schema", "json_schema": {"name": "sky_decision", "schema": brain.schema(case["executor"])}},
        extra_headers=get_inference_headers(), **({"reasoning_effort": effort} if effort else {}))
    text, model, usage = [], None, None
    async for chunk in stream:
        model = model or chunk.model
        usage = chunk.usage or usage
        text += [c.delta.content for c in chunk.choices if c.delta and c.delta.content]
    return json.loads("".join(text)), model, usage and [usage.prompt_tokens, usage.completion_tokens]


async def main(cases: Path, out: Path) -> None:
    files = sorted(cases.glob("*.json"))
    effort = "minimal"
    try:
        await gateway(json.loads(files[0].read_text()), None, effort)
    except Exception as e:  # noqa: BLE001 - the model may refuse this effort
        print("minimal refused:", repr(e)[:200])
        effort = None
    print("effort", effort)
    gate = asyncio.Semaphore(1)  # one at a time, as the direct arm ran, so latencies compare
    f = open(out, "a")

    async def one(path):
        case = json.loads(path.read_text())
        jpeg = path.with_suffix(".jpg").read_bytes() if case["image"] else None
        async with gate:
            t0 = time.perf_counter()
            try:
                (d, model, usage), err = await gateway(case, jpeg, effort), None
            except Exception as e:  # noqa: BLE001
                d, model, usage, err = None, None, None, repr(e)[:300]
            f.write(json.dumps({"case": path.stem, "arm": "gw35", "ms": round(1000 * (time.perf_counter() - t0)),
                                "error": err, "model": model, "usage": usage, "decision": d}) + "\n")
            f.flush()

    await asyncio.gather(*map(one, files))
    print(len(files), "cases")


asyncio.run(main(Path(sys.argv[1]), Path(sys.argv[2])))
