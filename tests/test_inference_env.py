import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("domain", ["livekit.cloud", "staging.livekit.cloud"])
@pytest.mark.parametrize("switch,missing,services", [
    ("", "", "gemini deepgram"),
    ("0", "", "gemini deepgram"),
    ("1", "", "key secret 2 2 3 3 4 4 url"),
    ("once,brain", "", "key secret 2 2 3 3 4 4 url deepgram"),
    ("stt", "", "key secret 2 2 3 3 4 4 url gemini"),
    ("executor", "", "key secret 2 2 3 3 4 4 url gemini deepgram"),
    ("1", "key", "key gemini deepgram"),
    ("1", "secret", "key secret gemini deepgram"),
])
def test_worker_env(switch, missing, services, domain, tmp_path):
    env = {
        "PATH": str(tmp_path), "SKY_FAST_URL": "fake", "MISSING": missing,
        "LIVEKIT_INFERENCE_API_SECRET": "stale", "LIVEKIT_INFERENCE_URL": "stale",
        "DOMAIN": domain,
    }
    if switch:
        env["SKY_INFERENCE"] = switch
    result = subprocess.run(["/bin/bash", "-euxc", """
        security() {
            local name=${3##*-}
            echo "$name" >&3
            [[ $name != "$MISSING" ]] || return 1
            if [[ $name == url ]]; then echo "wss://demo.$DOMAIN"; else echo "dummy-$name"; fi
        }
        exec 3>&1
        source ./env.sh
        /bin/bash -ec '
            [[ $LIVEKIT_API_KEY == devkey && $LIVEKIT_API_SECRET == secret ]]
            if [[ ${SKY_INFERENCE:-0} == 0 || -n $MISSING ]]; then
                [[ -z ${LIVEKIT_INFERENCE_API_KEY+x}${LIVEKIT_INFERENCE_API_SECRET+x}${LIVEKIT_INFERENCE_URL+x} ]]
            else
                [[ $LIVEKIT_INFERENCE_API_KEY == dummy-key && $LIVEKIT_INFERENCE_API_SECRET == dummy-secret ]]
                [[ $LIVEKIT_INFERENCE_API_KEY_4 == dummy-4 && $LIVEKIT_INFERENCE_API_SECRET_4 == dummy-4 ]]
                [[ $LIVEKIT_INFERENCE_URL == https://agent-gateway.$DOMAIN/v1 ]]
            fi
        '
    """], cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == services.split()
    assert "dummy-" not in result.stderr
    assert ("starting direct" in result.stderr) == bool(missing)
