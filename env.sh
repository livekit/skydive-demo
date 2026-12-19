# Sourced by run.sh and tests: local LiveKit dev server plus model keys read from 1Password at runtime.
export LIVEKIT_URL=ws://localhost:7880 LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret
export GOOGLE_API_KEY=${GOOGLE_API_KEY:-$(op read 'op://staging environment/inference/gemini_api_key')}
export DEEPGRAM_API_KEY=${DEEPGRAM_API_KEY:-$(op read 'op://staging environment/inference/deepgram_api_key')}
