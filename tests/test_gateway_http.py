"""Exercise the real urllib transport against a local HTTP server."""

import json
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from hohohold.gateway import ConnectorDescriptor, GatewayClient, GatewayHTTPError, GatewayNetworkError


class _Handler(BaseHTTPRequestHandler):
    seen: list = []

    def do_GET(self):
        self.seen.append({"path": self.path, "auth": self.headers.get("Authorization")})
        if self.path.endswith("/missing"):
            body = json.dumps({"error": "not found"}).encode()
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = json.dumps({"entries": [{"id": "f1", "name": "a.txt", "type": "file"}], "total_count": 1}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        return


class RealTransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _Handler.seen = []
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def client(self):
        desc = ConnectorDescriptor("box", "conn_local",
                                   "http://127.0.0.1:%d/v1/gateway/box/conn_local" % self.port)
        return GatewayClient(desc, allow_offline=True, timeout=5)

    def test_urllib_transport_gets_json_without_authorization(self):
        response = self.client().call("GET", "/folders/fld_inbox/items")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.json()["entries"][0]["name"], "a.txt")
        last = _Handler.seen[-1]
        self.assertEqual(last["path"], "/v1/gateway/box/conn_local/folders/fld_inbox/items")
        self.assertIsNone(last["auth"])

    def test_urllib_transport_maps_404_to_gateway_error(self):
        with self.assertRaises(GatewayHTTPError) as ctx:
            self.client().call("GET", "/missing")
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(ctx.exception.code, "NOT_FOUND")

    def test_unreachable_gateway_raises_network_error(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        desc = ConnectorDescriptor("box", "conn_closed", "http://127.0.0.1:%d/v1/gateway/box/conn_closed" % port)
        client = GatewayClient(desc, allow_offline=True, timeout=2)
        with self.assertRaises(GatewayNetworkError):
            client.call("GET", "/folders/0/items")


if __name__ == "__main__":
    unittest.main()
