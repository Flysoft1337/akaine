"""Standalone SnowLuma reverse OneBot v11 listener. Run as python -m portal.qq_bot."""
import asyncio
import hmac
import json
import logging
import os
import secrets
import time

from aiohttp import web

from .qq_invites import COMMANDS, handle_command


def parse_event(event, group, bot):
    if (event.get("post_type") != "message" or event.get("message_type") != "group"
            or str(event.get("self_id")) != bot or str(event.get("group_id")) != group):
        return None
    uid = str(event.get("user_id"))
    if not uid.isascii() or not uid.isdigit() or not 5 <= len(uid) <= 12 or uid == bot:
        return None
    if not isinstance(event.get("time"), int) or abs(time.time() - event["time"]) > 120:
        return None
    message = event.get("message")
    if isinstance(message, list):
        if len(message) != 1 or not isinstance(message[0], dict) or message[0].get("type") != "text":
            return None
        data = message[0].get("data")
        message = data.get("text") if isinstance(data, dict) else None
    if isinstance(message, str) and message.strip() in COMMANDS:
        return uid, message.strip()
    return None


def create_app(database, key, token, group, bot, portal):
    app = web.Application()
    recent = {}
    seen = {}
    active = None

    async def connect(request):
        nonlocal active
        if (not hmac.compare_digest(request.headers.get("Authorization", "").encode(), b"Bearer " + token.encode())
                or request.headers.get("X-Self-ID") != bot or request.headers.get("X-Client-Role") != "Universal"):
            raise web.HTTPUnauthorized()
        ws = web.WebSocketResponse(heartbeat=30, compress=False, max_msg_size=4194304)
        await ws.prepare(request)
        previous, active = active, ws
        if previous is not None:
            await previous.close()
        logging.info("SnowLuma connected")
        waiting = {}

        async def send(action, **params):
            echo = secrets.token_hex(12)
            result = asyncio.get_running_loop().create_future()
            waiting[echo] = result
            try:
                await ws.send_json(dict(action=action, params=params, echo=echo))
                return await asyncio.wait_for(result, 12)
            finally:
                waiting.pop(echo, None)

        async def respond(uid, command):
            try:
                text = await asyncio.to_thread(handle_command, database, key, uid, command, portal)
                for extra in ({}, {"group_id": int(group)}):
                    if await send("send_private_msg", user_id=int(uid), message=text, auto_escape=True, **extra):
                        return
                await send("send_group_msg", group_id=int(group), message=[
                    {"type": "at", "data": {"qq": uid}},
                    {"type": "text", "data": {"text": " 私聊失败，请先添加机器人为好友，再重试指令。"}}])
            except Exception as exc:
                logging.warning("Invite request failed: %s", type(exc).__name__)

        tasks = set()
        try:
            async for packet in ws:
                if packet.type != web.WSMsgType.TEXT:
                    continue
                try:
                    event = json.loads(packet.data)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(event, dict):
                    continue
                echo = event.get("echo")
                if isinstance(echo, str) and echo in waiting:
                    future = waiting[echo]
                    if not future.done():
                        future.set_result(event.get("retcode") == 0 and event.get("status") == "ok")
                    continue
                parsed = parse_event(event, group, bot)
                if not parsed or len(tasks) >= 16:
                    continue
                uid, command = parsed
                now = time.monotonic()
                for cache in (recent, seen):
                    while cache and next(iter(cache.values())) <= now:
                        cache.pop(next(iter(cache)))
                mid = (uid, str(event.get("message_id", "")))
                if (uid, command) in recent or mid in seen:
                    continue
                recent[uid, command] = now + 10
                seen[mid] = now + 240
                task = asyncio.create_task(respond(uid, command))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        finally:
            if active is ws:
                active = None
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            logging.info("SnowLuma disconnected")
        return ws

    app.router.add_get("/bot/onebot", connect)
    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    env = os.environ
    web.run_app(create_app(env["GAME_DB"], bytes.fromhex(env["INVITE_SECRET"]), env["BOT_TOKEN"],
                           env["QQ_GROUP"], env["QQ_BOT"], env["PORTAL_URL"]),
                host="127.0.0.1", port=18084, access_log=None, shutdown_timeout=3)
