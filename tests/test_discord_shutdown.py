"""Shutdown tests use a subprocess signal and an isolated notification database."""
import asyncio
import json
import os
import select
import signal
import subprocess
import sys
import textwrap

import httpx

from arms.discord_bot import GatewayLifecycle, deliver
from arms.notices import acknowledge, enqueue, lease
from arms.store import connect


def test_sigterm_drains_active_work_before_closing_and_rejects_new_events():
    program = textwrap.dedent("""
        import asyncio
        from arms.discord_bot import GatewayLifecycle

        async def main():
            lifecycle = GatewayLifecycle()
            finished = asyncio.Event()

            @lifecycle.track
            async def active():
                print("started", flush=True)
                await lifecycle.stopping.wait()
                await asyncio.sleep(.02)
                finished.set()
                print("receipt persisted", flush=True)

            @lifecycle.track
            async def late():
                raise AssertionError("Accepted work during shutdown")

            class Gateway:
                def __init__(self):
                    self.closed = asyncio.Event()

                async def start(self, token):
                    asyncio.create_task(active())
                    await lifecycle.stopping.wait()
                    await late()
                    await self.closed.wait()

                def is_ready(self):
                    return True

                async def close(self):
                    assert finished.is_set()
                    print("gateway closed", flush=True)
                    self.closed.set()

            await lifecycle.run(Gateway(), "fixture")

        asyncio.run(main())
    """)
    with subprocess.Popen([sys.executable, "-c", program], stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True) as bot:
        try:
            assert select.select([bot.stdout], [], [], 5)[0]
            assert bot.stdout.readline().strip() == "started"
            os.kill(bot.pid, signal.SIGTERM)
            remaining, _ = bot.communicate(timeout=5)
            assert bot.returncode == 0, remaining
            assert remaining.splitlines() == ["receipt persisted", "gateway closed"]
        finally:
            if bot.poll() is None:
                bot.kill()


def test_cancellation_after_accepted_send_reconciles_without_sending_twice(tmp_path):
    path = tmp_path / "arm.sqlite"
    now = 1_800_000_000
    target = {"guild": "11", "channel": "22"}
    remote_messages = []
    reached_send = asyncio.Event()

    async def run():
        with connect(path) as db, db:
            enqueue(db, "fixture", "test", {}, now)
            first = lease(db, now)

        async def discord(request):
            if request.method == "POST":
                sent = json.loads(request.content)
                remote_messages.append({"id": "17", "content": sent["content"], "author": {"id": "19"}})
                reached_send.set()
                await asyncio.Future()  # Discord recorded the message but the receipt never arrived.
            if request.url.path.endswith("/@me"):
                return httpx.Response(200, json={"id": "19"})
            return httpx.Response(200, json=remote_messages)

        def engine(request):
            receipt = json.loads(request.content)
            with connect(path) as db, db:
                assert acknowledge(db, receipt["id"], receipt["lease"], receipt["state"], now + 180,
                                   receipt["message"])
            return httpx.Response(200)

        async with (
            httpx.AsyncClient(base_url="http://engine.test/internal/discord/", transport=httpx.MockTransport(engine)) as api,
            httpx.AsyncClient(base_url="https://discord.test/api/v10", transport=httpx.MockTransport(discord)) as remote,
        ):
            lifecycle = GatewayLifecycle(drain_timeout=.01)
            active = lifecycle.track(deliver)

            class Gateway:
                def __init__(self):
                    self.closed = asyncio.Event()

                async def start(self, token):
                    asyncio.create_task(active(api, remote, target, first))
                    await reached_send.wait()
                    lifecycle.stopping.set()
                    await self.closed.wait()

                def is_ready(self):
                    return True

                async def close(self):
                    self.closed.set()

            await lifecycle.run(Gateway(), "fixture")
            with connect(path) as db, db:
                assert db.execute("SELECT state FROM notification_outbox").fetchone() == ("leased",)
                assert lease(db, now + 179) is None
                resumed = lease(db, now + 180)
                assert resumed["reconcile"] is True
            await deliver(api, remote, target, resumed)
            assert len(remote_messages) == 1
            with connect(path) as db, db:
                assert db.execute("SELECT state,receipt FROM notification_outbox").fetchone() == ("sent", "17")
                assert lease(db, now + 360) is None

    asyncio.run(run())


def test_shutdown_during_login_cancels_connection_and_closes_client():
    async def run():
        lifecycle = GatewayLifecycle()
        cancelled = asyncio.Event()

        class Connecting:
            async def start(self, token):
                lifecycle.stopping.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()

            def is_ready(self):
                return False

            async def close(self):
                assert cancelled.is_set()

        await lifecycle.run(Connecting(), "fixture")

    asyncio.run(run())
