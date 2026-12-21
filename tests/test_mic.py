import asyncio
from types import SimpleNamespace

from sky import agent


def test_one_listener_across_resubscription(monkeypatch):
    active = []

    async def listen(ctrl, track):
        active.append(track)
        try:
            await asyncio.Future()
        finally:
            active.remove(track)

    monkeypatch.setattr(agent, "_instant_stt", listen)

    async def run():
        ctrl = agent.Controller.__new__(agent.Controller)
        ctrl.log = lambda *a, **kw: None
        first = SimpleNamespace(sid="mic")
        ctrl.listen(first)
        await asyncio.sleep(0)
        task = ctrl.listener
        ctrl.listen(first)
        assert ctrl.listener is task
        replacement = SimpleNamespace(sid="mic")
        ctrl.listen(replacement)
        await asyncio.sleep(0)
        assert task.cancelled() and len(active) == 1 and active[0] is replacement
        ctrl.listen(None)
        await asyncio.sleep(0)
        assert not active

    asyncio.run(run())
