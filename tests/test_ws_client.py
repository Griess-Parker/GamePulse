"""WsClient 断线自动重连测试（本地模拟 WebSocket 服务端）。"""
import asyncio
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gamepulse.core.protocol import parse_message  # noqa: E402
from gamepulse.core.ws_client import WsClient  # noqa: E402


class WsReconnectTests(unittest.TestCase):
    def test_receives_messages_and_reconnects(self):
        from websockets.asyncio.server import serve
        loop = asyncio.new_event_loop()
        ready = threading.Event()
        stop_evt = threading.Event()
        state = {"port": 0, "conns": 0}

        async def handler(ws):
            state["conns"] += 1
            await ws.send('{"heart_rate": 0, "connected": false, "status": "disconnected"}')
            await ws.send('{"heart_rate": %d, "connected": true, "status": "connected"}' % (70 + state["conns"]))
            if state["conns"] == 1:
                await asyncio.sleep(0.25)
                await ws.close()

        async def main():
            async with serve(handler, "127.0.0.1", 0) as server:
                state["port"] = server.sockets[0].getsockname()[1]
                ready.set()
                while not stop_evt.is_set():
                    await asyncio.sleep(0.05)

        t = threading.Thread(target=lambda: loop.run_until_complete(main()), daemon=True)
        t.start()
        ready.wait(3)
        port = state["port"]
        self.assertGreater(port, 0)
        states = []
        msgs = []
        client = WsClient(f"ws://127.0.0.1:{port}",
                          lambda p, m, u: msgs.append(p),
                          lambda s, d: states.append(s),
                          reconnect_min=0.2, reconnect_max=0.5)
        try:
            self.assertFalse(client.running())
            client.start()
            self.assertTrue(client.running())
            deadline = time.time() + 5
            while time.time() < deadline:
                if state["conns"] >= 2 and any(m.is_valid for m in msgs):
                    break
                time.sleep(0.05)
            self.assertGreaterEqual(state["conns"], 2)
            self.assertIn("reconnecting", states)
            self.assertGreaterEqual(states.count("connected"), 2)
            vals = [m.heart_rate for m in msgs if m.is_valid]
            self.assertIn(71, vals)
            self.assertIn(72, vals)
        finally:
            client.stop()
            self.assertFalse(client.running())
            stop_evt.set()
            t.join(timeout=3)
            loop.call_soon_threadsafe(loop.stop)


if __name__ == "__main__":
    unittest.main(verbosity=2)
