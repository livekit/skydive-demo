"""Serve one vision model with vLLM (or SGLang) on a Modal GPU in Japan (this Mac is ~20 ms from AWS Tokyo),
benchmark it inside the container, then keep it reachable through a tunnel for the Mac-side
benchmark and the fast executor. Ephemeral: stopping `modal run` stops the GPU.

    uvx modal run -e benchmarking modal_fast/serve.py::download --repos Hcompany/Holo-3.1-4B,...
    uvx modal run -e benchmarking modal_fast/serve.py --model holo4-a3b --minutes 20   (scripts/fast_up.sh)
    SKY_FAST_IMAGE=vllm/vllm-openai@sha256:63a160daa7b2c7eac713d2097c6d84d52d4ccf9a935788acdd610a563d39d286 \
        SKY_FAST_REGION=any uvx modal run -e benchmarking modal_fast/serve.py --model qwen4-a3b --extra --trust-remote-code
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import modal

ROOT = Path(__file__).resolve().parent.parent
MODELS = {
    "holo31-0.8b": ("Hcompany/Holo-3.1-0.8B", []),
    "holo31-4b": ("Hcompany/Holo-3.1-4B", []),
    "holo31-9b": ("Hcompany/Holo-3.1-9B", []),
    "holo4-a3b": ("Hcompany/Holo4-35B-A3B-FP8", []),
    "qwen4-a3b": ("Qwen/Qwen4-35B-A3B-FP8", []),
    "qwen3vl-8b": ("Qwen/Qwen3-VL-8B-Instruct-FP8", []),
}
GPU = os.environ.get("SKY_FAST_GPU", "H200")
REGION = os.environ.get("SKY_FAST_REGION", "jp")  # "any" when only engine numbers matter
ENGINE = os.environ.get("SKY_FAST_ENGINE", "vllm")  # or "sglang"
# vLLM v0.35.0 has no qwen4_moe; Qwen4 runs on the image #44 benchmarked it with.
BASE = os.environ.get("SKY_FAST_IMAGE", "vllm/vllm-openai:v0.35.0-x86_64" if ENGINE == "vllm" else "lmsysorg/sglang:v1.0.0")

image = (
    modal.Image.from_registry(BASE)
    # Modal probes `python`; the vLLM image only ships `python3`.
    .dockerfile_commands(['RUN [ -e /usr/bin/python ] || ln -s "$(command -v python3)" /usr/bin/python'])
    .entrypoint([])
    .env({"HF_HOME": "/cache/hf", "HF_XET_HIGH_PERFORMANCE": "1", "VLLM_CACHE_ROOT": "/cache/vllm",
          "FLASHINFER_WORKSPACE_BASE": "/cache/flashinfer",
          # The executor keeps one connection open between steps; the default closes it after 5 s idle.
          "VLLM_HTTP_TIMEOUT_KEEP_ALIVE": "600",
          # The container re-imports this file; it must see the same GPU and region.
          "SKY_FAST_GPU": GPU, "SKY_FAST_REGION": REGION, "SKY_FAST_IMAGE": BASE, "SKY_FAST_ENGINE": ENGINE})
    .add_local_dir(ROOT / "sky", "/root/sky")
    .add_local_dir(ROOT / "modal_fast", "/root/modal_fast")
    .add_local_dir(ROOT / "out/fast/grounding", "/grounding")
)
cache = modal.Volume.from_name("skydive-fast-cache", create_if_missing=True)
app = modal.App("skydive-fast", image=image)


@app.function(volumes={"/cache": cache}, cpu=8, memory=32768, timeout=3600)
def download(repo: str) -> str:
    from huggingface_hub import snapshot_download

    path = snapshot_download(repo)
    cache.commit()
    return path


@app.function(gpu=GPU, region=None if REGION == "any" else REGION, volumes={"/cache": cache}, cpu=8, memory=65536, timeout=6 * 3600)
def serve(model: str, extra: list, minutes: float, reps: int) -> dict:
    import asyncio
    import urllib.request

    from huggingface_hub import snapshot_download

    sys.path.insert(0, "/root")
    from modal_fast import bench

    repo, args = MODELS[model]
    path = snapshot_download(repo, local_files_only=True)
    t0 = time.time()
    if ENGINE == "vllm":
        cmd = ["vllm", "serve", path, "--served-model-name", "m", "--port", "8000", "--max-model-len", "16384",
               "--max-num-seqs", "4", "--gpu-memory-utilization", "0.85", "--enable-prefix-caching",
               "--enable-prompt-tokens-details", "--limit-mm-per-prompt", '{"image": 1, "video": 0}']
    else:
        cmd = ["python3", "-m", "sglang.launch_server", "--model-path", path, "--served-model-name", "m",
               "--host", "0.0.0.0", "--port", "8000", "--context-length", "16384", "--mem-fraction-static", "0.8",
               "--max-running-requests", "4"]
    proc = subprocess.Popen([*cmd, *args, *extra])
    while True:
        if proc.poll() is not None:
            raise RuntimeError(f"vllm exited with {proc.returncode}")
        try:
            urllib.request.urlopen("http://localhost:8000/health", timeout=2)
            break
        except OSError:  # not listening yet
            time.sleep(2)
    boot_s = round(time.time() - t0)
    cache.commit()  # keep compile caches for the next boot
    gpu = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], capture_output=True, text=True,
                         check=True).stdout.strip()
    where = {"model": model, "repo": repo, "engine": ENGINE, "gpu": gpu, "region": os.environ.get("MODAL_REGION"),
             "cloud": os.environ.get("MODAL_CLOUD_PROVIDER"), "boot_s": boot_s, "args": args + extra}
    result = {**where, "where": "container", **asyncio.run(bench.run("http://localhost:8000", Path("/grounding"), reps))}
    print("CONTAINER_BENCH " + json.dumps(result), flush=True)
    with modal.forward(8000) as tunnel:
        print(f"TUNNEL {tunnel.url}", flush=True)
        time.sleep(minutes * 60)
    proc.terminate()
    return {k: v for k, v in result.items() if k != "rows"}


@app.local_entrypoint()
def main(model: str = "holo4-a3b", minutes: float = 15, reps: int = 3, extra: str = "", repos: str = ""):
    if repos:
        for p in download.map(repos.split(",")):
            print(p)
        return
    print(json.dumps(serve.remote(model, extra.split(), minutes, reps), indent=1))
