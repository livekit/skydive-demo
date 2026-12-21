"""LiveKit's on-device end-of-turn model (livekit.local_inference) on the user's mic: at a pause, whether they are
done. A turn runs from its first loud frame until the model says it ended, or until a long quiet."""

from __future__ import annotations

import asyncio
import time

import numpy as np
from livekit import local_inference as li

QUIET_ENDS_S = 1.5  # after this much quiet the next words start a new turn, whatever the model said
# A pause the model was not sure of is asked about again once it lasted this much longer, still quiet: with more
# silence it says ended more often (scene WAVs: 92% of request ends at 0.1 s of quiet, 97% at 0.4 s).
RECHECK_S = 0.3


class TurnDetector:
    def __init__(self, model=None, language: str = "en") -> None:
        self.model = model or li.EOT()  # the first one loads the shared native model (~315 MB, ~0.2 s here)
        self.threshold = li.EOT_THRESHOLDS[language]
        self.max = li.EOT_MAX_SAMPLES
        self.pcm = np.zeros(0, np.int16)  # the turn's newest samples, at most 2 s
        self.samples = 0  # the turn's length so far; 0: no turn open
        self.quiet = 0  # samples since the last loud frame

    def push(self, pcm: np.ndarray, loud: bool) -> None:
        """One frame of 16 kHz int16 mic audio."""
        self.quiet = 0 if loud else self.quiet + len(pcm)
        if not self.samples and not loud or self.quiet > QUIET_ENDS_S * 16000:
            self.samples, self.pcm = 0, self.pcm[:0]
            return
        self.samples += len(pcm)
        self.pcm = np.concatenate([self.pcm, pcm])[-self.max:]

    async def check(self) -> tuple[bool, float, float]:
        """(ended, P(turn ended), ms) for the turn so far; an ended turn closes, and the next loud frame opens one."""
        pcm, samples, quiet = self.pcm, self.samples, self.quiet
        t0 = time.perf_counter()
        p = await asyncio.to_thread(self.model.predict, pcm, samples)
        ended = p >= self.threshold
        if ended and self.quiet >= quiet:  # no new words came meanwhile
            self.samples, self.pcm = 0, self.pcm[:0]
        return ended, p, 1000 * (time.perf_counter() - t0)
