"""Loopback-only Discord Gateway fixture for the optional image's SIGTERM smoke test."""
import asyncio
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from aiohttp import ClientSession, web
import discord
from discord import app_commands
from discord.gateway import DiscordWebSocket

from arms.discord_api import COMMANDS
from arms.discord_bot import main


async def fixture():
    disconnected = asyncio.Event()
    polls = 0

    async def websocket(request):
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for _ in socket:
            pass
        if socket.close_code == 1000:
            print("gateway close code 1000", flush=True)
        disconnected.set()
        return socket

    async def lease(request):
        nonlocal polls
        polls += 1
        print("poller ready", flush=True)
        return web.json_response({"item": None})

    app = web.Application()
    app.router.add_get("/mock-gateway", websocket)
    app.router.add_post("/internal/discord/lease", lease)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]

    async def register(tree, *, guild):
        assert {cmd.name for cmd in tree.get_commands(guild=guild)} == {*COMMANDS, "test"}
        return []

    async with ClientSession() as session:
        async def start(client, token):
            await client._async_setup_hook()
            await client.setup_hook()
            socket = await session.ws_connect(f"http://127.0.0.1:{port}/mock-gateway")
            client.ws = DiscordWebSocket(socket, loop=asyncio.get_running_loop())
            client._ready.set()
            await client.on_ready()
            await disconnected.wait()

        discord.Client.start = start
        app_commands.CommandTree.sync = register
        try:
            with TemporaryDirectory() as folder:
                root = Path(folder)
                (root / "token").write_text("fixture-token")
                (root / "api").write_text("fixture-management-secret-only-for-testing")
                os.environ.update(ARMS_DISCORD_API=f"http://127.0.0.1:{port}",
                                  ARMS_DISCORD_BOT_TOKEN_FILE=str(root / "token"),
                                  ARMS_DISCORD_API_SECRET_FILE=str(root / "api"),
                                  ARMS_DISCORD_GUILD="11", ARMS_DISCORD_OPERATIONS_CHANNEL="22",
                                  ARMS_DISCORD_TEST_CHANNEL="22", ARMS_DISCORD_USERS="33",
                                  ARMS_DISCORD_TEST_ONLY="1", ARMS_DISCORD_ALLOW_TEST="1")
                await main()
        finally:
            await runner.cleanup()
    assert polls == 1 and disconnected.is_set()
    print("poller stopped", flush=True)


if __name__ == "__main__":
    asyncio.run(fixture())
