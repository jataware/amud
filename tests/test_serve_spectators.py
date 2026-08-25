"""Spectator stream backpressure: a subscriber that falls behind the bounded
queue is told why (a ``lagged`` frame) and its socket is closed promptly with
the "try again later" close code, instead of silently losing the rest of the
run while heartbeats keep flowing.
"""
import asyncio

import pytest

pytest.importorskip("fastapi.testclient")

import importlib  # noqa: E402

# `warren.serve.app` the *module* (the package exports an `app` factory
# attribute with the same name, which plain attribute imports would find)
serve_app = importlib.import_module("warren.serve.app")
LiveRun = serve_app.LiveRun
WS_CLOSE_LAGGED = serve_app.WS_CLOSE_LAGGED
spectator_stream = serve_app.spectator_stream


def make_run() -> LiveRun:
    return LiveRun("run-x", "scenario", 0, None)


def test_broadcast_overflow_unsubscribes_and_injects_lagged_sentinel():
    async def main():
        run = make_run()
        queue: asyncio.Queue = asyncio.Queue(maxsize=2)
        run.subscribers.append(queue)
        for n in range(3):                      # third record overflows
            run.broadcast({"kind": "event", "n": n})
        assert queue not in run.subscribers     # cut loose, not left dangling
        drained = [queue.get_nowait() for _ in range(queue.qsize())]
        assert drained[-1]["kind"] == "lagged"
        assert drained[-1]["cursor"] == 3       # resume point for ?since=

    asyncio.run(main())


class FakeWS:
    """Just enough of a WebSocket for spectator_stream."""

    def __init__(self):
        self.sent: list[str] = []
        self.closed: tuple[int, str] | None = None

    async def accept(self):
        pass

    async def send_text(self, text: str):
        self.sent.append(text)

    async def close(self, code: int = 1000, reason: str = ""):
        self.closed = (code, reason)


def test_lagged_spectator_socket_is_closed_promptly(monkeypatch):
    monkeypatch.setattr(serve_app, "SUBSCRIBER_QUEUE_LIMIT", 2)

    async def main():
        run = make_run()
        ws = FakeWS()
        task = asyncio.create_task(spectator_stream(ws, run))
        for _ in range(3):                      # let the handler subscribe
            await asyncio.sleep(0)
        assert len(run.subscribers) == 1

        # burst three records without yielding: the handler can't drain,
        # the two-slot queue overflows on the third
        for n in range(3):
            run.broadcast({"kind": "event", "n": n})

        await asyncio.wait_for(task, timeout=1.0)   # closes promptly, no 15s heartbeat wait
        assert ws.closed is not None
        code, reason = ws.closed
        assert code == WS_CLOSE_LAGGED
        assert "lagged" in reason
        assert any('"lagged"' in s for s in ws.sent)   # client told why
        assert run.subscribers == []

    asyncio.run(main())
