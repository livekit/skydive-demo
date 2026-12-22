# Sourced by run.sh and tests: local LiveKit dev server plus model keys.
set +x
export LIVEKIT_URL=${LIVEKIT_URL:-ws://localhost:7880} LIVEKIT_API_KEY=${LIVEKIT_API_KEY:-devkey} LIVEKIT_API_SECRET=${LIVEKIT_API_SECRET:-secret}
_key() { security find-generic-password -s "$1" -w 2>/dev/null; }

unset LIVEKIT_INFERENCE_API_KEY LIVEKIT_INFERENCE_API_SECRET LIVEKIT_INFERENCE_URL LIVEKIT_INFERENCE_API_{KEY,SECRET}_{2,3,4}
_routes=${SKY_INFERENCE:-0}
if [[ $_routes != 0 ]]; then
  if LIVEKIT_INFERENCE_API_KEY=$(_key sky-demo-livekit-inference-key) &&
     LIVEKIT_INFERENCE_API_SECRET=$(_key sky-demo-livekit-inference-secret) &&
     [[ -n $LIVEKIT_INFERENCE_API_KEY && -n $LIVEKIT_INFERENCE_API_SECRET ]]; then
    export LIVEKIT_INFERENCE_API_KEY LIVEKIT_INFERENCE_API_SECRET
    # More keys for the same project: Sky moves to the next one when a key hits its rate limit.
    for _n in 2 3 4; do
      _k=$(_key sky-demo-livekit-inference-key-$_n) _s=$(_key sky-demo-livekit-inference-secret-$_n)
      [[ -n $_k && -n $_s ]] && export LIVEKIT_INFERENCE_API_KEY_$_n=$_k LIVEKIT_INFERENCE_API_SECRET_$_n=$_s
    done
    # The gateway matches the project the key belongs to (Roy's is production, 12-22).
    [[ $(_key sky-demo-livekit-inference-url) == *.staging.livekit.cloud* ]] && _gw=agent-gateway.staging.livekit.cloud || _gw=agent-gateway.livekit.cloud
    export LIVEKIT_INFERENCE_URL=https://$_gw/v1
  else
    unset LIVEKIT_INFERENCE_API_KEY LIVEKIT_INFERENCE_API_SECRET
    echo "LiveKit Inference credentials incomplete; starting direct" >&2
    _routes=0
  fi
fi

if [[ $_routes != 1 && ,$_routes, != *,brain,* ]]; then
  GOOGLE_API_KEY=${GOOGLE_API_KEY:-$(_key sky-demo-gemini || op read 'op://staging environment/inference/gemini_api_key' 2>/dev/null)}
  [[ -n $GOOGLE_API_KEY ]] || return 1
  export GOOGLE_API_KEY
fi
if [[ $_routes != 1 && ,$_routes, != *,stt,* ]]; then
  DEEPGRAM_API_KEY=${DEEPGRAM_API_KEY:-$(_key sky-demo-deepgram || op read 'op://staging environment/inference/deepgram_api_key' 2>/dev/null)}
  [[ -n $DEEPGRAM_API_KEY ]] || return 1
  export DEEPGRAM_API_KEY
fi
export SKY_FAST_URL=${SKY_FAST_URL:-$(cat "$(dirname "${BASH_SOURCE[0]}")/out/fast/url" 2>/dev/null)}
