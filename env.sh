# Sourced by run.sh and tests: local LiveKit dev server plus model keys.
# Keys come from the login Keychain when present (no prompt after the first "Always Allow"),
# otherwise from 1Password, which asks Roy to approve every time.
export LIVEKIT_URL=${LIVEKIT_URL:-ws://localhost:7880} LIVEKIT_API_KEY=${LIVEKIT_API_KEY:-devkey} LIVEKIT_API_SECRET=${LIVEKIT_API_SECRET:-secret}
_key() { security find-generic-password -s "$1" -w 2>/dev/null || op read "$2"; }
export GOOGLE_API_KEY=${GOOGLE_API_KEY:-$(_key sky-demo-gemini 'op://staging environment/inference/gemini_api_key')}
export DEEPGRAM_API_KEY=${DEEPGRAM_API_KEY:-$(_key sky-demo-deepgram 'op://staging environment/inference/deepgram_api_key')}
export SKY_FAST_URL=${SKY_FAST_URL:-$(cat "$(dirname "${BASH_SOURCE[0]}")/out/fast/url" 2>/dev/null)}
