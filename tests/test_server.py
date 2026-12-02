import asyncio
import base64
import sys
import unittest
from pathlib import Path

from aiohttp import ClientSession, WSServerHandshakeError
from aiohttp.test_utils import TestServer
from yarl import URL

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import GAME_API_HEADER, RELAY, create_app

KEY = "test-relay-secret-at-least-32-chars"


class RelayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = create_app(KEY, timeout=.25)
        self.server = TestServer(self.app)
        await self.server.start_server()
        self.client = ClientSession()
        self.addAsyncCleanup(self.server.close)
        self.addAsyncCleanup(self.client.close)
        self.url = str(self.server.make_url(""))

    async def test_offline_page_and_state_are_recoverable(self):
        async with self.client.get(self.url + "/health") as response:
            self.assertFalse((await response.json())["astrbot_connected"])
        async with self.client.get(self.url + "/") as response:
            self.assertEqual(response.status, 503)
            self.assertIn("进度还在", await response.text())
        async with self.client.get(self.url + "/api/state") as response:
            self.assertEqual(response.status, 503)
            self.assertIn("error", await response.json())

    async def test_bad_key_and_second_backend_are_rejected(self):
        with self.assertRaises(WSServerHandshakeError) as wrong:
            await self.client.ws_connect(self.url + "/_relay/connect", headers={"Authorization": "Bearer wrong"})
        self.assertEqual(wrong.exception.status, 401)
        async with self.client.ws_connect(self.url + "/_relay/connect", headers={"Authorization": "Bearer " + KEY}):
            with self.assertRaises(WSServerHandshakeError) as second:
                await self.client.ws_connect(self.url + "/_relay/connect", headers={"Authorization": "Bearer " + KEY})
            self.assertEqual(second.exception.status, 409)

    async def test_only_game_endpoints_are_forwarded_and_responses_keep_cookies(self):
        async with self.client.ws_connect(self.url + "/_relay/connect", headers={"Authorization": "Bearer " + KEY}) as ws:
            async with self.client.get(self.url + "/api/v1/plugins") as response:
                self.assertEqual(response.status, 404)
            async def backend():
                packet = await ws.receive_json()
                self.assertEqual(packet["path"], "/api/session")
                self.assertEqual(base64.b64decode(packet["body"]), b'{"token":"test"}')
                self.assertNotIn("Authorization", packet["headers"])
                await ws.send_json({"id": packet["id"], "status": 200,
                                    "headers": [["Content-Type", "application/json"], ["Set-Cookie", "a=1; Path=/; HttpOnly"],
                                                ["Set-Cookie", "b=2; Path=/; HttpOnly"]],
                                    "body": base64.b64encode(b'{"ok":true}').decode()})
            worker = asyncio.create_task(backend())
            async with self.client.post(self.url + "/api/session", data=b'{"token":"test"}',
                                        headers={"Content-Type": "application/json", "Authorization": "private-browser-data"}) as response:
                self.assertEqual(response.status, 200)
                self.assertTrue((await response.json())["ok"])
                self.assertEqual(len(response.headers.getall("Set-Cookie")), 2)
            await worker

    async def test_timed_out_backend_and_disconnect_do_not_leave_pending_requests(self):
        self.client.headers["Cookie"] = "play_room=test-session"
        async with self.client.ws_connect(self.url + "/_relay/connect", headers={"Authorization": "Bearer " + KEY}) as ws:
            async with self.client.get(self.url + "/api/state") as response:
                self.assertEqual(response.status, 504)
            self.assertFalse(self.app[RELAY].pending)
            async def close_backend():
                await ws.receive_json()  # timed out request
                await ws.receive_json()  # next request
                await ws.close()
            closer = asyncio.create_task(close_backend())
            async with self.client.get(self.url + "/api/state") as response:
                self.assertEqual(response.status, 503)
            await closer
            self.assertFalse(self.app[RELAY].pending)

    async def test_headers_and_missing_session_are_handled_without_backend_work(self):
        async with self.client.ws_connect(self.url + "/_relay/connect", headers={"Authorization": "Bearer " + KEY}):
            async with self.client.get(self.url + "/api/state") as response:
                self.assertEqual(response.status, 401)
                self.assertEqual(response.headers["X-Frame-Options"], "DENY")
                self.assertIn("script-src 'self'", response.headers["Content-Security-Policy"])
            self.assertFalse(self.app[RELAY].pending)

    async def test_only_the_game_cookie_is_forwarded(self):
        async with self.client.ws_connect(self.url + "/_relay/connect", headers={"Authorization": "Bearer " + KEY}) as ws:
            async def backend():
                packet = await ws.receive_json()
                self.assertEqual(packet["headers"]["Cookie"], "play_room=game-cookie")
                self.assertNotIn("unrelated-secret", str(packet))
                await ws.send_json({"id": packet["id"], "status": 200, "headers": [], "body": ""})
            worker = asyncio.create_task(backend())
            async with self.client.get(self.url + "/api/state", headers={"Cookie": "gfpg_session=unrelated-secret; play_room=game-cookie"}) as response:
                self.assertEqual(response.status, 200)
            await worker

    async def test_overloaded_relay_does_not_grow_its_pending_queue(self):
        async with self.client.ws_connect(self.url + "/_relay/connect", headers={"Authorization": "Bearer " + KEY}):
            self.app[RELAY].pending.update({str(i): asyncio.get_running_loop().create_future() for i in range(128)})
            async with self.client.get(self.url + "/", headers={"Cookie": "play_room=test"}) as response:
                self.assertEqual(response.status, 503)
                self.assertEqual(response.headers["Retry-After"], "2")
            self.assertEqual(len(self.app[RELAY].pending), 128)

    async def test_game_namespace_requires_capability_and_room_cookie(self):
        target = "/api/games/puzzle/level?tag=a%2Bb&tag=c"
        authorization = {"Authorization": "Bearer " + KEY}
        async with self.client.ws_connect(self.url + "/_relay/connect", headers=authorization):
            async with self.client.get(self.url + target) as response:
                self.assertEqual(response.status, 404)

        async with self.client.ws_connect(self.url + "/_relay/connect", headers={**authorization, GAME_API_HEADER: "1"}) as ws:
            async with self.client.get(self.url + target) as response:
                self.assertEqual(response.status, 401)
            async with self.client.patch(self.url + target, headers={"Sec-Fetch-Site": "cross-site"}) as response:
                self.assertEqual(response.status, 403)
            outbound = asyncio.create_task(self.client.patch(URL(self.url + target, encoded=True), data=b"level-data",
                                                           headers={"Cookie": "play_room=room; other=private",
                                                                    "If-Match": '"revision-1"'}))
            packet = await ws.receive_json(timeout=1)
            self.assertEqual(packet["method"], "PATCH")
            self.assertEqual(packet["path"], target)
            self.assertEqual(packet["headers"]["If-Match"], '"revision-1"')
            self.assertEqual(packet["headers"]["Cookie"], "play_room=room")
            self.assertEqual(base64.b64decode(packet["body"]), b"level-data")
            await ws.send_json({"id": packet["id"], "status": 204, "headers": [["ETag", '"revision-2"']]})
            async with await outbound as response:
                self.assertEqual(response.status, 204)
                self.assertEqual(response.headers["ETag"], '"revision-2"')

    async def test_game_namespace_does_not_expose_other_routes(self):
        headers = {"Authorization": "Bearer " + KEY, GAME_API_HEADER: "1"}
        async with self.client.ws_connect(self.url + "/_relay/connect", headers=headers):
            for target in ("/api/v1/plugins", "/api/games/", "/api/games-old/puzzle", "/api/games/%2e%2e/state",
                           "/assets/%2e%2e/api/state", "/api/games/puzzle%5cstate"):
                with self.subTest(target=target):
                    async with self.client.get(URL(self.url + target, encoded=True)) as response:
                        self.assertEqual(response.status, 404)
            self.assertFalse(self.app[RELAY].pending)

    async def test_invalid_backend_response_fails_only_one_request(self):
        async with self.client.ws_connect(self.url + "/_relay/connect", headers={"Authorization": "Bearer " + KEY}) as ws:
            for status, fields in ((502, {"status": 200, "body": "%%%"}), (200, {"status": 200})):
                outbound = asyncio.create_task(self.client.get(self.url + "/"))
                packet = await ws.receive_json(timeout=1)
                await ws.send_json({"id": packet["id"], **fields})
                async with await outbound as response:
                    self.assertEqual(response.status, status)
            self.assertFalse(self.app[RELAY].pending)
