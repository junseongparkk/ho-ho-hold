import json
import pathlib
import subprocess
import tempfile
import unittest
import urllib.error

from hohohold.gateway import (
    ERROR_BODY_MAX_BYTES,
    ConnectorDescriptor,
    ConnectorError,
    GatewayClient,
    GatewayHTTPError,
    build_gateway_url,
    descriptor_from_find_json,
    discover_connector,
    load_descriptor_file,
)


def spy_transport(status=200, body=b'{"entries": []}', headers=None):
    calls = []

    def _send(method, url, hdrs, payload, timeout):
        calls.append({"method": method, "url": url, "headers": dict(hdrs), "body": payload, "timeout": timeout})
        return status, headers or {"Content-Type": "application/json"}, body

    return calls, _send


class GatewayUrlTests(unittest.TestCase):
    def test_build_url_joins_base_and_path(self):
        url = build_gateway_url("http://sprite.internal/v1/gateway/box/conn_1", "/folders/0/items")
        self.assertEqual(url, "http://sprite.internal/v1/gateway/box/conn_1/folders/0/items")

    def test_build_url_strips_trailing_slash(self):
        self.assertEqual(build_gateway_url("http://sprite.internal/v1/gateway/box/conn_1/", "/x"),
                         "http://sprite.internal/v1/gateway/box/conn_1/x")

    def test_build_url_rejects_bad_inputs(self):
        for base, path in (("", "/x"), ("http://h/x", "x"), ("http://h/x", "/x#frag"), ("http://h/x", "/a\\b"),
                           ("http://h/x", "/a\x00b")):
            with self.assertRaises(ConnectorError):
                build_gateway_url(base, path)


class DescriptorTests(unittest.TestCase):
    def test_find_json_connected(self):
        payload = {"match": "connected",
                   "connector": {"gateway_base_url": "http://sprite.internal/v1/gateway/box/conn_abc",
                                 "usage_snippet": "curl $gateway/folders/0/items"},
                   "next_step": "call the gateway URL"}
        desc = descriptor_from_find_json(payload, "box")
        self.assertEqual(desc.provider, "box")
        self.assertEqual(desc.connection_id, "conn_abc")
        self.assertEqual(desc.match, "connected")
        self.assertEqual(desc.gateway_base_url, payload["connector"]["gateway_base_url"])
        desc.validate_origin()

    def test_find_json_restricted_raises(self):
        payload = {"match": "restricted",
                   "connector": {"access_reason": "policy denies this Sprite", "manage_url": "https://fly.io/x"}}
        with self.assertRaises(ConnectorError) as ctx:
            descriptor_from_find_json(payload, "box")
        self.assertIn("restricted", str(ctx.exception))

    def test_find_json_available_raises(self):
        with self.assertRaises(ConnectorError) as ctx:
            descriptor_from_find_json({"match": "available", "next_step": "open the dashboard"}, "box")
        self.assertIn("available", str(ctx.exception))

    def test_find_json_none_and_unsupported_raise(self):
        for match in ("none", "unsupported", None):
            with self.assertRaises(ConnectorError):
                descriptor_from_find_json({"match": match}, "box")

    def test_find_json_connected_without_base_raises(self):
        with self.assertRaises(ConnectorError):
            descriptor_from_find_json({"match": "connected", "connector": {}}, "box")

    def test_validate_origin_accepts_sprites2_and_sprites1(self):
        ConnectorDescriptor("box", "c", "http://sprite.internal/v1/gateway/box/c").validate_origin()
        ConnectorDescriptor("box", "c", "https://api.sprites.dev/v1/gateway/box/c").validate_origin()

    def test_validate_origin_rejects_other_hosts(self):
        for url in ("http://evil.example/v1/gateway/box/c", "https://sprite.internal/v1/gateway/box/c",
                    "http://api.sprites.dev/v1/gateway/box/c", "http://sprite.internal/other"):
            with self.assertRaises(ConnectorError):
                ConnectorDescriptor("box", "c", url).validate_origin()

    def test_validate_origin_rejects_embedded_credentials(self):
        with self.assertRaises(ConnectorError):
            ConnectorDescriptor("box", "c", "http://user:pass@sprite.internal/v1/gateway/box/c").validate_origin()

    def test_validate_origin_rejects_query_or_fragment(self):
        for url in ("http://sprite.internal/v1/gateway/box/c?x=1", "http://sprite.internal/v1/gateway/box/c#f"):
            with self.assertRaises(ConnectorError):
                ConnectorDescriptor("box", "c", url).validate_origin()

    def test_offline_allows_other_hosts(self):
        ConnectorDescriptor("box", "c", "http://gateway.local/v1/gateway/box/c").validate_origin(allow_offline=True)
        with self.assertRaises(ConnectorError):
            ConnectorDescriptor("box", "c", "http://gateway.local/v1/gateway/box/c").validate_origin()

    def test_connection_id_from_url(self):
        desc = descriptor_from_find_json(
            {"match": "connected", "connector": {"gateway_base_url": "http://sprite.internal/v1/gateway/box/conn_xyz"}},
            "box")
        self.assertEqual(desc.connection_id, "conn_xyz")

    def test_descriptor_roundtrip_dict(self):
        desc = ConnectorDescriptor("box", "c1", "http://sprite.internal/v1/gateway/box/c1", usage_snippet="x")
        again = ConnectorDescriptor.from_dict(desc.to_dict())
        self.assertEqual(desc, again)

    def test_descriptor_from_dict_requires_base(self):
        with self.assertRaises(ConnectorError):
            ConnectorDescriptor.from_dict({"provider": "box"})


class DiscoverTests(unittest.TestCase):
    def _proc(self, stdout="", stderr="", returncode=0):
        class P:
            pass
        p = P()
        p.stdout, p.stderr, p.returncode = stdout, stderr, returncode
        return p

    def test_discover_connector_parses_json(self):
        payload = {"match": "connected",
                   "connector": {"gateway_base_url": "http://sprite.internal/v1/gateway/box/conn_1"}}
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return self._proc(stdout=json.dumps(payload))

        desc = discover_connector("box", run=fake_run)
        self.assertEqual(captured["cmd"], ["sprite-env", "connectors", "find", "box"])
        self.assertEqual(desc.gateway_base_url, "http://sprite.internal/v1/gateway/box/conn_1")

    def test_discover_connector_nonzero_exit_raises(self):
        with self.assertRaises(ConnectorError):
            discover_connector("box", run=lambda *a, **k: self._proc(stderr="boom", returncode=1))

    def test_discover_connector_missing_binary_raises(self):
        def missing(*a, **k):
            raise FileNotFoundError()

        with self.assertRaises(ConnectorError) as ctx:
            discover_connector("box", run=missing)
        self.assertIn("sprite-env", str(ctx.exception))

    def test_discover_connector_non_json_raises(self):
        with self.assertRaises(ConnectorError):
            discover_connector("box", run=lambda *a, **k: self._proc(stdout="not json"))

    def test_discover_connector_timeout_raises(self):
        def slow(*a, **k):
            raise subprocess.TimeoutExpired(cmd="sprite-env", timeout=30)

        with self.assertRaises(ConnectorError):
            discover_connector("box", run=slow)


class GatewayClientTests(unittest.TestCase):
    def descriptor(self):
        return ConnectorDescriptor("box", "conn_1", "http://sprite.internal/v1/gateway/box/conn_1")

    def test_client_never_sends_authorization_and_builds_url(self):
        calls, send = spy_transport(body=b'{"entries": [], "total_count": 0}')
        client = GatewayClient(self.descriptor(), transport=send)
        response = client.call("GET", "/folders/0/items")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.json()["entries"], [])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["method"], "GET")
        self.assertEqual(calls[0]["url"], "http://sprite.internal/v1/gateway/box/conn_1/folders/0/items")
        for key in calls[0]["headers"]:
            self.assertNotEqual(key.lower(), "authorization")
        self.assertNotIn("authorization", {k.lower() for k in calls[0]["headers"]})

    def test_client_has_no_credential_attribute(self):
        client = GatewayClient(self.descriptor(), transport=spy_transport()[1])
        self.assertFalse(hasattr(client, "credential"))
        self.assertFalse(hasattr(client, "token"))
        self.assertFalse(hasattr(client.descriptor, "credential"))
        self.assertEqual(set(client.descriptor.to_dict()), {"provider", "connection_id", "gateway_base_url",
                                                            "match", "usage_snippet", "source"})

    def test_json_body_sets_content_type(self):
        calls, send = spy_transport()
        client = GatewayClient(self.descriptor(), transport=send)
        client.call("PUT", "/files/a", json_body={"name": "x"})
        self.assertEqual(calls[0]["headers"]["Content-Type"], "application/json")
        self.assertEqual(json.loads(calls[0]["body"].decode()), {"name": "x"})

    def test_raw_body_sets_content_type(self):
        calls, send = spy_transport()
        client = GatewayClient(self.descriptor(), transport=send)
        client.call("POST", "/files/content", raw_body="hello", content_type="text/plain")
        self.assertEqual(calls[0]["headers"]["Content-Type"], "text/plain")
        self.assertEqual(calls[0]["body"], b"hello")

    def test_json_and_raw_body_together_rejected(self):
        client = GatewayClient(self.descriptor(), transport=spy_transport()[1])
        with self.assertRaises(ConnectorError):
            client.call("POST", "/x", json_body={"a": 1}, raw_body="b")

    def test_if_match_is_forwarded_as_a_conditional_header(self):
        calls, send = spy_transport()
        client = GatewayClient(self.descriptor(), transport=send)
        client.call("PUT", "/files/a", json_body={"name": "x"}, extra_headers={"If-Match": "1"})
        self.assertEqual(calls[0]["headers"]["If-Match"], "1")
        self.assertEqual(calls[0]["headers"]["Content-Type"], "application/json")

    def test_extra_headers_cannot_smuggle_forbidden_headers(self):
        _, send = spy_transport()
        client = GatewayClient(self.descriptor(), transport=send)
        for header in ({"Authorization": "Bearer x"}, {"authorization": "Bearer x"}, {"Host": "evil.local"},
                       {"Cookie": "a=b"}, {"Content-Length": "1"}, {"If-Match": "1\r\nX: y"}, {"": "x"}):
            with self.assertRaises(ConnectorError):
                client.call("PUT", "/files/a", json_body={"name": "x"}, extra_headers=header)

    def test_403_policy_denied_maps(self):
        _, send = spy_transport(status=403, body=b'{"error": "connection denies all sprites by default"}')
        client = GatewayClient(self.descriptor(), transport=send)
        with self.assertRaises(GatewayHTTPError) as ctx:
            client.call("GET", "/folders/0/items")
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(ctx.exception.code, "POLICY_DENIED")

    def test_403_endpoint_not_allowed_maps(self):
        _, send = spy_transport(status=403, body=b'{"error": "endpoint not allowed"}')
        client = GatewayClient(self.descriptor(), transport=send)
        with self.assertRaises(GatewayHTTPError) as ctx:
            client.call("POST", "/folders")
        self.assertEqual(ctx.exception.code, "ENDPOINT_NOT_ALLOWED")

    def test_403_plain_text_body_maps(self):
        _, send = spy_transport(status=403, body=b"forbidden - connection denies all sprites by default")
        client = GatewayClient(self.descriptor(), transport=send)
        with self.assertRaises(GatewayHTTPError) as ctx:
            client.call("GET", "/folders/0/items")
        self.assertEqual(ctx.exception.code, "POLICY_DENIED")

    def test_401_and_404_and_500_map(self):
        for status, code in ((401, "GATEWAY_UNAUTHORIZED"), (404, "NOT_FOUND"), (500, "HTTP_500")):
            _, send = spy_transport(status=status, body=b"{}")
            client = GatewayClient(self.descriptor(), transport=send)
            with self.assertRaises(GatewayHTTPError) as ctx:
                client.call("GET", "/files/a")
            self.assertEqual(ctx.exception.code, code)

    def test_response_too_large_rejected(self):
        _, send = spy_transport(body=b"x" * 100)
        client = GatewayClient(self.descriptor(), transport=send, max_response_bytes=10)
        with self.assertRaises(GatewayHTTPError) as ctx:
            client.call("GET", "/files/a/content")
        self.assertEqual(ctx.exception.code, "RESPONSE_TOO_LARGE")

    def test_url_for_uses_descriptor_base(self):
        client = GatewayClient(self.descriptor(), transport=spy_transport()[1])
        self.assertEqual(client.url_for("/folders/x/items"),
                         "http://sprite.internal/v1/gateway/box/conn_1/folders/x/items")

    def test_offline_gateway_host_requires_flag(self):
        desc = ConnectorDescriptor("box", "c", "http://gateway.local/v1/gateway/box/c")
        with self.assertRaises(ConnectorError):
            GatewayClient(desc, transport=spy_transport()[1])
        GatewayClient(desc, transport=spy_transport()[1], allow_offline=True)

    def test_response_text_and_ok(self):
        _, send = spy_transport(status=200, body="héllo".encode("utf-8"), headers={"Content-Type": "text/plain"})
        client = GatewayClient(self.descriptor(), transport=send)
        response = client.call("GET", "/files/a/content")
        self.assertTrue(response.ok)
        self.assertEqual(response.text(), "héllo")
        self.assertEqual(response.method, "GET")
        self.assertEqual(response.path, "/files/a/content")


class FakeStream:
    """A response stream that records every read(size) request."""

    def __init__(self, data, headers=None):
        self.data = data
        self.reads = []
        self.headers = headers if headers is not None else {"Content-Type": "application/json"}
        self.status = 200
        self.closed = False

    def close(self):
        self.closed = True

    def read(self, amt=-1):
        self.reads.append(amt)
        if amt is None or amt < 0:
            chunk, self.data = self.data, b""
        else:
            chunk, self.data = self.data[:amt], self.data[amt:]
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class DefaultTransportBoundTests(unittest.TestCase):
    """The urllib transport reads at most the bound + 1 byte and stops."""

    def descriptor(self):
        return ConnectorDescriptor("box", "conn_1", "http://sprite.internal/v1/gateway/box/conn_1")

    def patch_urlopen(self, target):
        import hohohold.gateway as gateway_module
        original = gateway_module.urllib.request.urlopen
        gateway_module.urllib.request.urlopen = target
        self.addCleanup(lambda: setattr(gateway_module.urllib.request, "urlopen", original))

    def test_default_transport_stops_after_the_bound_plus_one_byte(self):
        stream = FakeStream(b"x" * 100)
        self.patch_urlopen(lambda request, timeout=None: stream)
        client = GatewayClient(self.descriptor(), max_response_bytes=10)
        with self.assertRaises(GatewayHTTPError) as ctx:
            client.call("GET", "/files/a/content")
        self.assertEqual(ctx.exception.status, 413)
        self.assertEqual(ctx.exception.code, "RESPONSE_TOO_LARGE")
        self.assertEqual(stream.reads, [11])
        self.assertEqual(len(stream.data), 89)

    def test_default_transport_accepts_a_body_exactly_at_the_limit(self):
        stream = FakeStream(b"x" * 10)
        self.patch_urlopen(lambda request, timeout=None: stream)
        client = GatewayClient(self.descriptor(), max_response_bytes=10)
        response = client.call("GET", "/files/a/content")
        self.assertEqual(response.body, b"x" * 10)
        self.assertEqual(stream.reads, [11])

    def test_default_transport_caps_an_error_body_at_the_smaller_independent_limit(self):
        stream = FakeStream(b"E" * (ERROR_BODY_MAX_BYTES * 3), headers={"Content-Type": "text/plain"})

        def raise_http_error(request, timeout=None):
            raise urllib.error.HTTPError(request.full_url, 502, "bad gateway",
                                         {"Content-Type": "text/plain"}, stream)

        self.patch_urlopen(raise_http_error)
        client = GatewayClient(self.descriptor())
        with self.assertRaises(GatewayHTTPError) as ctx:
            client.call("GET", "/folders/0/items")
        self.assertEqual(ctx.exception.status, 502)
        self.assertEqual(ctx.exception.code, "HTTP_502")
        self.assertEqual(stream.reads, [ERROR_BODY_MAX_BYTES + 1])
        self.assertEqual(len(stream.data), ERROR_BODY_MAX_BYTES * 3 - (ERROR_BODY_MAX_BYTES + 1))

    def test_error_body_cap_never_exceeds_the_configured_response_limit(self):
        stream = FakeStream(b"E" * 100, headers={"Content-Type": "text/plain"})

        def raise_http_error(request, timeout=None):
            raise urllib.error.HTTPError(request.full_url, 500, "server error",
                                         {"Content-Type": "text/plain"}, stream)

        self.patch_urlopen(raise_http_error)
        client = GatewayClient(self.descriptor(), max_response_bytes=10)
        with self.assertRaises(GatewayHTTPError) as ctx:
            client.call("GET", "/folders/0/items")
        self.assertEqual(ctx.exception.status, 500)
        self.assertEqual(stream.reads, [11])


class DescriptorFileTests(unittest.TestCase):
    def test_load_flat_descriptor(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "d.json"
            path.write_text(json.dumps({"provider": "box", "gateway_base_url": "http://gateway.local/v1/gateway/box/c"}), encoding="utf-8")
            with self.assertRaises(ConnectorError):
                load_descriptor_file(str(path))
            desc = load_descriptor_file(str(path), allow_offline=True)
            self.assertEqual(desc.connection_id, "c")

    def test_load_nested_find_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "d.json"
            path.write_text(json.dumps({"match": "connected", "connector": {
                "gateway_base_url": "http://sprite.internal/v1/gateway/box/conn_9"}}), encoding="utf-8")
            desc = load_descriptor_file(str(path))
            self.assertEqual(desc.connection_id, "conn_9")

    def test_load_missing_file_raises(self):
        with self.assertRaises(FileNotFoundError):
            load_descriptor_file("/nonexistent/descriptor.json")


if __name__ == "__main__":
    unittest.main()
