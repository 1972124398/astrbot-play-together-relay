"""Single-AstrBot reverse relay. No model keys, game state or database here."""

import argparse
import asyncio
import base64
import hmac
import json
import logging
import os
import uuid
from http.cookies import SimpleCookie

from aiohttp import web, WSMsgType
from multidict import CIMultiDict

log = logging.getLogger("play-relay")
RELAY = web.AppKey("relay", object)
PAGE_HEADERS = {
    "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
                               "base-uri 'self'; frame-ancestors 'none'; form-action 'self'",
}


@web.middleware
async def boundary(request, handler):
    try:
        response = await handler(request)
    except web.HTTPException as error:
        error.headers.update(PAGE_HEADERS)
        raise
    if not response.prepared:
        response.headers.update(PAGE_HEADERS)
    return response


class Relay:
    def __init__(self, key, timeout=180):
        if not key or len(key) < 24:
            raise ValueError("PLAY_RELAY_KEY must be a random secret of at least 24 characters")
        self.key, self.timeout = key, timeout
        self.ws = None
        self.pending = {}

    def fail_pending(self):
        for future in self.pending.values():
            if not future.done():
                future.set_result(None)
        self.pending.clear()

    async def connect(self, request):
        if not hmac.compare_digest(request.headers.get("Authorization", "").encode(), ("Bearer " + self.key).encode()):
            return web.json_response({"error": "Relay key does not match"}, status=401)
        if self.ws is not None and not self.ws.closed:
            return web.json_response({"error": "An AstrBot is already connected"}, status=409)
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=16 * 1024 * 1024)
        await ws.prepare(request)
        self.ws = ws
        log.info("AstrBot connected")
        try:
            async for message in ws:
                if message.type == WSMsgType.TEXT:
                    try:
                        packet = json.loads(message.data)
                        future = self.pending.get(packet.get("id"))
                        if future is not None and not future.done():
                            future.set_result(packet)
                    except (ValueError, TypeError, AttributeError):
                        await ws.close(code=1003, message=b"Invalid relay packet")
                elif message.type == WSMsgType.ERROR:
                    break
        finally:
            if self.ws is ws:
                self.ws = None
                self.fail_pending()
            log.info("AstrBot disconnected")
        return ws

    def offline(self, request):
        message = "游戏伙伴暂时离线，进度还在。等本地 AstrBot 连回来后刷新，就能继续。"
        if request.path.startswith("/api/"):
            return web.json_response({"error": message}, status=503, headers={"Retry-After": "5"})
        return web.Response(status=503, content_type="text/html", charset="utf-8", text=(
            '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>陪它玩 · 等伙伴回来</title><body style="background:#f4f2ed;color:#4b6550;font:16px/1.9 sans-serif;'
            'padding:12vh 24px;text-align:center"><h2>给你留着位置。</h2><p>' + message + '</p>'
            '<a href="./" style="display:inline-block;padding:12px 24px;text-decoration:none;border-radius:12px;'
            'background:#416b55;color:white">重新连接</a></body></html>'))

    async def proxy(self, request):
        allowed = request.path in {"/", "/api/session", "/api/state", "/api/action"} or request.path.startswith("/assets/")
        if not allowed or request.method not in {"GET", "HEAD", "POST"}:
            raise web.HTTPNotFound()
        if request.path.startswith("/api/") and request.headers.get("Sec-Fetch-Site") == "cross-site":
            return web.json_response({"error": "请从原来的游戏链接进入。"}, status=403)
        ws = self.ws
        if ws is None or ws.closed:
            return self.offline(request)
        cookies = SimpleCookie()
        if request.cookies.get("play_room"):
            cookies["play_room"] = request.cookies["play_room"]
        if request.path in {"/api/state", "/api/action"} and "play_room" not in cookies:
            return web.json_response({"error": "用聊天里的游戏邀请链接，就能回到这里。"}, status=401)
        if len(self.pending) >= 128:
            return web.json_response({"error": "小屋这会儿有点忙，稍后重试，进度会保留。"}, status=503,
                                     headers={"Retry-After": "2"})
        headers = {name: value for name, value in request.headers.items()
                   if name.lower() in {"content-type", "origin", "sec-fetch-site"}}
        if "play_room" in cookies:
            headers["Cookie"] = cookies["play_room"].OutputString()
        identifier = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[identifier] = future
        try:
            body = await request.read()
            await ws.send_json({"id": identifier, "method": request.method, "path": request.raw_path,
                                "headers": headers,
                                "body": base64.b64encode(body).decode("ascii")})
            packet = await asyncio.wait_for(future, self.timeout)
            if packet is None:
                return self.offline(request)
            headers = CIMultiDict()
            for name, value in packet.get("headers", []):
                if name.lower() in {"content-type", "set-cookie", "cache-control", "referrer-policy"}:
                    headers.add(name, value)
            return web.Response(status=int(packet["status"]), headers=headers,
                                body=base64.b64decode(packet.get("body", ""), validate=True))
        except asyncio.TimeoutError:
            return web.json_response({"error": "伙伴还没有接上这一步，进度会保留，稍后可以重试。"}, status=504)
        except (ConnectionError, RuntimeError):
            return self.offline(request)
        finally:
            self.pending.pop(identifier, None)

    async def health(self, request):
        return web.json_response({"ok": True, "astrbot_connected": self.ws is not None and not self.ws.closed})

    async def close(self, app):
        self.fail_pending()
        if self.ws is not None:
            await self.ws.close(code=1001, message=b"Relay restarting")


def create_app(key, timeout=180):
    relay = Relay(key, timeout)
    app = web.Application(client_max_size=32 * 1024, middlewares=[boundary])
    app[RELAY] = relay
    app.router.add_get("/health", relay.health)
    app.router.add_get("/_relay/connect", relay.connect)
    app.router.add_route("*", "/{path:.*}", relay.proxy)
    app.on_shutdown.append(relay.close)
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AstrBot Play Together reverse relay")
    parser.add_argument("--host", default=os.environ.get("PLAY_RELAY_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PLAY_RELAY_PORT", "8787")))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    web.run_app(create_app(os.environ.get("PLAY_RELAY_KEY", "")), host=args.host, port=args.port, access_log=None)
