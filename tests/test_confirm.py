"""The model's confirmed flag reaches the computer only after the user said yes to its question."""

from __future__ import annotations

import asyncio
import time

import pytest

from tests.test_nudges import ctrl  # noqa: F401 - the fixture


@pytest.mark.parametrize("asked_ago, said, passes", [
    (2, ["Yes, submit it."], True),
    (2, ["Okay.", "Go ahead."], True),
    (2, ["No, don't submit it."], False),
    (None, ["Yes."], False),  # nothing was asked
    (2, [], False),  # asked, no answer yet
    (-1, ["Yes."], False),  # the yes answered an earlier question
])
def test_confirmed_needs_a_spoken_yes(ctrl, asked_ago, said, passes):
    sent = []

    async def send(lines, source, confirmed=False):
        sent.append(confirmed)
        return {"status": "ok", "results": ["clicked"], "timing": {}}

    async def main():
        ctrl.send = send
        if asked_ago is not None and asked_ago > 0:
            ctrl.asked_at = time.time() - asked_ago
        for text in said:
            await ctrl.on_transcript(text, final=True)
        if asked_ago == -1:
            ctrl.asked_at = time.time()
        await ctrl.act(['click "Submit registration"'], confirmed=True)
    asyncio.run(main())
    assert sent == [passes]
