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
from .qq_tools import PUBLIC, SCORES, public_reply, score_reply
from .qq_membership import identity_for, reconcile, verified_roster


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
    if not isinstance(message, str):
        return None
    command = message.strip()
    if command.upper() in SCORES:
        return uid, command.upper()
    if command in COMMANDS or command in PUBLIC:
        return uid, command
    if command.startswith("/查定数 ") and len(command) <= 75 and len(command.splitlines()) == 1:
        return uid, command
    return None


def create_app(database, key, token, group, bot, portal):
    app = web.Application()
    recent = {}
    seen = {}
    active = None
    image_slot = asyncio.Lock()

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

        async def call(action, **params):
            echo = secrets.token_hex(12)
            result = asyncio.get_running_loop().create_future()
            waiting[echo] = result
            try:
                await ws.send_json(dict(action=action, params=params, echo=echo))
                return await asyncio.wait_for(result, 35 if action == "send_private_msg" else 12)
            finally:
                waiting.pop(echo, None)

        async def send(action, **params):
            return (await call(action, **params)) is not None

        refresh = asyncio.Event()

        async def monitor():
            await asyncio.sleep(2)
            while active is ws and not ws.closed:
                refresh.clear()
                delay = 60
                try:
                    started = int(time.time())
                    info = await call("get_group_info", group_id=int(group), no_cache=True)
                    listing = await call("get_group_member_list", group_id=int(group), no_cache=True)
                    members = verified_roster(info, listing, group, bot)
                    if members is None:
                        logging.warning("Incomplete group roster; holds unchanged")
                    elif active is ws and not ws.closed and not refresh.is_set():
                        due = await asyncio.to_thread(reconcile, database, key, members, now=started)
                        logging.info("Group roster verified")
                        delay = min(300, max(1, due - time.time())) if due else 300
                except Exception as exc:
                    logging.warning("Group check failed: %s", type(exc).__name__)
                try:
                    await asyncio.wait_for(refresh.wait(), delay)
                except asyncio.TimeoutError:
                    pass

        async def respond(uid, command):
            try:
                if command in SCORES:
                    try:
                        if command == "/B50":
                            async with image_slot:
                                message = await asyncio.to_thread(score_reply, database, key, uid, command)
                        else:
                            message = await asyncio.to_thread(score_reply, database, key, uid, command)
                    except Exception as exc:
                        logging.warning("Private score query failed: %s", type(exc).__name__)
                        message = "查分暂时不可用，请稍后重试。"
                    for extra in ({}, {"group_id": int(group)}):
                        if await send("send_private_msg", user_id=int(uid), message=message,
                                      auto_escape=isinstance(message, str), **extra):
                            return
                    logging.warning("Private score delivery failed")
                    return
                if command.partition(" ")[0] in PUBLIC:
                    text = await public_reply(command, portal)
                    await send("send_group_msg", group_id=int(group), message=text, auto_escape=True)
                    return
                text = await asyncio.to_thread(handle_command, database, key, uid, command, portal)
                for extra in ({}, {"group_id": int(group)}):
                    if await send("send_private_msg", user_id=int(uid), message=text, auto_escape=True, **extra):
                        return
                await send("send_group_msg", group_id=int(group), message=[
                    {"type": "at", "data": {"qq": uid}},
                    {"type": "text", "data": {"text": " 私聊失败，请先添加机器人为好友，再重试指令。"}}])
            except Exception as exc:
                logging.warning("Invite request failed: %s", type(exc).__name__)

        monitor_task = asyncio.create_task(monitor())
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
                        ok = event.get("retcode") == 0 and event.get("status") == "ok"
                        future.set_result(event.get("data", {}) if ok else None)
                    continue
                if event.get("post_type") == "notice":
                    uid = str(event.get("user_id"))
                    if (str(event.get("self_id")) != bot or str(event.get("group_id")) != group
                            or uid == bot or not uid.isascii() or not uid.isdigit()
                            or not isinstance(event.get("time"), int) or abs(time.time()-event["time"]) > 120):
                        continue
                    if event.get("notice_type") == "group_decrease" and event.get("sub_type") in ("leave", "kick"):
                        refresh.set()
                        await asyncio.to_thread(reconcile, database, key, departed=identity_for(key, uid))
                    elif event.get("notice_type") == "group_increase":
                        refresh.set()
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
                action = command.partition(" ")[0]
                if (uid, action) in recent or mid in seen:
                    continue
                recent[uid, action] = now + 10
                seen[mid] = now + 240
                task = asyncio.create_task(respond(uid, command))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        finally:
            if active is ws:
                active = None
            monitor_task.cancel()
            await asyncio.gather(monitor_task, return_exceptions=True)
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
