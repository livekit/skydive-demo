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
        ctrl = agent.Controller(None, lambda *a, **kw: None, None)
        first = SimpleNamespace(sid="mic")
        ctrl.listen(first)
        await asyncio.sleep(0)
        task = ctrl.listener
        ctrl.listen(first)
        assert ctrl.listener is task
        replacement = SimpleNamespace(sid="mic")
        ctrl.talking = True
        ctrl.listen(replacement)
        await asyncio.sleep(0)
        assert not ctrl.talking
        assert task.cancelled() and len(active) == 1 and active[0] is replacement
        ctrl.listen(None)
        await asyncio.sleep(0)
        assert not active

    asyncio.run(run())
