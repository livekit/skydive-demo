"""#59: which model the gateway really runs for each requested name. Run like diag.py."""
import asyncio
import sys

sys.path.insert(0, ".")
from livekit.agents import inference  # noqa: E402
from livekit.agents.inference._utils import get_inference_headers  # noqa: E402
from livekit.agents.inference.llm import create_access_token  # noqa: E402

from sky import routes  # noqa: E402

lk = inference.LLM(model="google/gemini-2.5-flash")


async def ask(model, provider=None):
    routes.use_key(lk)
    lk._client.api_key = create_access_token(lk._opts.api_key, lk._opts.api_secret)
    headers = get_inference_headers() | ({"X-LiveKit-Inference-Provider": provider} if provider else {})
    try:
        raw = await lk._client.chat.completions.with_raw_response.create(
            model=model, messages=[{"role": "user", "content": "Say OK."}], max_tokens=5, extra_headers=headers)
    except Exception as e:  # noqa: BLE001
        return print(f"{model:32} provider={provider}: {repr(e)[:160]}")
    r = raw.parse()
    hints = {k: v for k, v in raw.headers.items() if any(s in k.lower() for s in ("provider", "model", "fallback", "livekit", "route"))}
    print(f"{model:32} provider={provider}: served {r.model!r} {r.choices[0].message.content!r} {hints}")


async def main():
    for model in ("google/gemini-2.5-flash", "google/gemini-2.5-flash-lite", "google/gemini-3.5-flash-lite",
                  "google/gemini-3-flash-preview", "google/gemma-4-31b-it"):
        await ask(model)
    await ask("google/gemini-2.5-flash", provider="google")
    await ask("google/gemini-2.5-flash", provider="vertex")
    for _ in range(3):
        await ask("google/gemini-2.5-flash")


asyncio.run(main())
