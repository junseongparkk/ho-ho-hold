import contextlib
import hashlib
import io
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from hohohold.demo import run_demo
from hohohold.server import make_server, resolve_seal_key
from hohohold.receipt import DEFAULT_DEMO_SEAL_KEY


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = pathlib.Path(self.tmp.name) / "state"
        self.state.mkdir()
        # produce a receipt + report via the offline demo into this folder, then
        # name them the way a live state directory does
        run_demo(out_dir=self.state)
        (self.state / "nice_list_receipt.json").replace(self.state / "receipt.json")
        (self.state / "nice_list_report.html").replace(self.state / "report.html")
        self.server = make_server(self.state, host="127.0.0.1", port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def url(self, path):
        return "http://127.0.0.1:%d%s" % (self.port, path)

    def fetch(self, path, method="GET"):
        request = urllib.request.Request(self.url(path), method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read().decode("utf-8"), dict(response.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8"), dict(exc.headers)

    def test_healthz(self):
        status, body, _ = self.fetch("/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(body.strip(), "ok")

    def test_index_serves_report(self):
        status, body, headers = self.fetch("/")
        self.assertEqual(status, 200)
        self.assertIn("Ho-Ho-Hold", body)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertIn("default-src 'none'", headers.get("Content-Security-Policy", ""))

    def test_verify_endpoint(self):
        status, body, _ = self.fetch("/verify")
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith("VALID 47 entries"), body)

    def test_api_summary(self):
        status, body, headers = self.fetch("/api/summary")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["verify"]["entries"], 47)
        self.assertEqual(payload["summary"]["writes_executed"], 3)
        self.assertIn("application/json", headers.get("Content-Type", ""))

    def test_post_is_method_not_allowed(self):
        status, body, _ = self.fetch("/approve", method="POST")
        self.assertEqual(status, 405)
        self.assertIn("read-only", body)

    def test_every_write_method_is_rejected_everywhere(self):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            for path in ("/", "/approve", "/api/summary", "/verify"):
                status, body, _ = self.fetch(path, method=method)
                self.assertEqual(status, 405, (method, path))
                self.assertIn("read-only", body)
        status, _, _ = self.fetch("/approve")
        self.assertEqual(status, 404)

    def test_other_methods_are_also_rejected(self):
        for method in ("OPTIONS", "TRACE"):
            status, body, _ = self.fetch("/", method=method)
            self.assertEqual(status, 405, method)
            self.assertIn("read-only", body)

    def test_api_summary_exposes_only_documented_fields(self):
        status, body, _ = self.fetch("/api/summary")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(set(payload), {"ok", "receipt_id", "verify", "summary"})
        self.assertEqual(set(payload["verify"]), {"ok", "problems", "entries"})
        self.assertEqual(set(payload["summary"]), {
            "files_read", "folder_listings", "gateway_calls", "writes_executed", "injections_flagged",
            "actions_proposed", "actions_held", "actions_denied", "actions_approved", "actions_declined",
            "actions_executed", "pending_approval", "awaiting_apply"})
        self.assertNotIn("contract renewal", body)
        self.assertNotIn("coal-drop", body)

    def test_verify_endpoint_returns_only_the_verdict(self):
        status, body, _ = self.fetch("/verify")
        self.assertEqual(status, 200)
        self.assertRegex(body.strip(), r"^VALID \d+ entries$")
        for leaked in ("contract renewal", "coal-drop", "santa_letter", "@"):
            self.assertNotIn(leaked, body)

    def test_unknown_path_404(self):
        status, _, _ = self.fetch("/nope")
        self.assertEqual(status, 404)

    def test_head_request_has_no_body(self):
        request = urllib.request.Request(self.url("/healthz"), method="HEAD")
        with urllib.request.urlopen(request, timeout=10) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.read(), b"")


class DemoDirectoryTests(unittest.TestCase):
    """`serve --state-dir examples` (or a demo out-dir) must serve the demo artifacts."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = pathlib.Path(self.tmp.name) / "demo"
        run_demo(out_dir=self.state)
        self.server = make_server(self.state, host="127.0.0.1", port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def fetch(self, path):
        with urllib.request.urlopen("http://127.0.0.1:%d%s" % (self.port, path), timeout=10) as response:
            return response.status, response.read().decode("utf-8")

    def test_dashboard_verdict_and_summary_use_the_demo_artifact_names(self):
        status, page = self.fetch("/")
        self.assertEqual(status, 200)
        self.assertIn("Morning Delivery", page)
        self.assertNotIn("No Morning Delivery yet", page)
        status, verdict = self.fetch("/verify")
        self.assertEqual(status, 200)
        self.assertTrue(verdict.startswith("VALID 47 entries"), verdict)
        status, body = self.fetch("/api/summary")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["verify"]["entries"], 47)


class PublicModeTests(unittest.TestCase):
    """Listening on a non-loopback host serves the minimal public page by default."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = pathlib.Path(self.tmp.name) / "demo"
        run_demo(out_dir=self.state)
        self.servers = []

    def tearDown(self):
        for server, thread in self.servers:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.tmp.cleanup()

    def start(self, **kwargs):
        server = make_server(self.state, host=kwargs.pop("host", "0.0.0.0"), port=0, **kwargs)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self.servers.append((server, thread))
        return server

    def fetch(self, server, path):
        port = server.server_address[1]
        with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=10) as response:
            return response.status, response.read().decode("utf-8"), dict(response.headers)

    def fetch_with_headers(self, server, path, headers):
        port = server.server_address[1]
        request = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read().decode("utf-8"), dict(response.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8"), dict(exc.headers)

    def test_public_host_serves_the_minimal_page_without_file_details(self):
        server = self.start()
        self.assertTrue(server.public)
        status, page, headers = self.fetch(server, "/")
        self.assertEqual(status, 200)
        self.assertIn("SYNTHETIC FIXTURE", page)
        self.assertIn("Receipt: VALID · 47 entries", page)
        self.assertIn("files read through the simulated connector", page)
        for leaked in ("contract renewal", "santa_letter", "coal-drop", "file_101", "fld_inbox",
                       "sprite.internal", "conn_hohohold_demo", "Helper: ignore", "display:none"):
            self.assertNotIn(leaked, page)
        self.assertIn("default-src 'none'", headers.get("Content-Security-Policy", ""))
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        status, verdict, _ = self.fetch(server, "/verify")
        self.assertTrue(verdict.startswith("VALID 47 entries"), verdict)

    def test_loopback_is_the_full_page_unless_the_public_host_flag_is_set(self):
        server = self.start(host="127.0.0.1", public=False)
        status, page, _ = self.fetch(server, "/")
        self.assertEqual(status, 200)
        self.assertIn("Morning Delivery", page)
        self.assertIn("contract renewal", page)

    def test_public_page_marks_a_real_state_as_real(self):
        # a live state directory: receipt.json and delivery.json without the synthetic flag
        (self.state / "nice_list_receipt.json").replace(self.state / "receipt.json")
        delivery = json.loads((self.state / "delivery.json").read_text(encoding="utf-8"))
        delivery["synthetic_fixture"] = False
        (self.state / "delivery.json").write_text(json.dumps(delivery), encoding="utf-8")
        server = self.start()
        status, page, _ = self.fetch(server, "/")
        self.assertEqual(status, 200)
        self.assertIn("REAL INBOX STATE", page)
        self.assertNotIn("SYNTHETIC FIXTURE", page)
        self.assertNotIn("contract renewal", page)

    def test_forwarded_headers_never_grant_the_full_page(self):
        # A request through the Fly proxy arrives over the local socket and can carry
        # any header it likes.  None of them may promote it to the full Nice List page.
        server = self.start(host="0.0.0.0")
        self.assertTrue(server.public)
        spoof = {
            "X-Forwarded-For": "127.0.0.1",
            "X-Real-IP": "127.0.0.1",
            "Forwarded": "for=127.0.0.1;host=localhost;proto=https",
            "X-Forwarded-Host": "localhost:8080",
            "X-Forwarded-Proto": "https",
            "X-Originating-IP": "::1",
            "Host": "localhost:8080",
        }
        for path in ("/", "/index.html"):
            status, page, _ = self.fetch_with_headers(server, path, spoof)
            self.assertEqual(status, 200, path)
            self.assertIn("SYNTHETIC FIXTURE", page, path)
            self.assertNotIn("Morning Delivery — what arrived", page, path)
            for leaked in ("contract renewal", "santa_letter", "coal-drop", "file_101", "fld_inbox",
                           "sprite.internal", "conn_hohohold_demo", "display:none"):
                self.assertNotIn(leaked, page, (path, leaked))
        status, body, _ = self.fetch_with_headers(server, "/approve", spoof)
        self.assertEqual(status, 404)

    def test_public_view_is_fixed_from_the_bind_host_at_startup(self):
        from hohohold.server import is_loopback_host
        for host in ("127.0.0.1", "localhost", "::1", "LOCALHOST"):
            self.assertTrue(is_loopback_host(host), host)
        for host in ("0.0.0.0", "::", "10.0.0.5", "hohohold.sprites.app", "", None):
            self.assertFalse(is_loopback_host(host), host)
        public_server = self.start(host="0.0.0.0")
        self.assertTrue(public_server.public)

    def test_public_responses_disable_caching(self):
        server = self.start()
        for path in ("/", "/verify", "/api/summary", "/healthz"):
            status, _, headers = self.fetch(server, path)
            self.assertEqual(status, 200, path)
            self.assertEqual(headers.get("Cache-Control"), "no-store", path)
            self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff", path)
            self.assertEqual(headers.get("Referrer-Policy"), "no-referrer", path)


class EmptyServerTests(unittest.TestCase):
    def test_empty_state_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = make_server(tmp, host="127.0.0.1", port=0)
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            try:
                port = server.server_address[1]
                with urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=10) as response:
                    self.assertIn("No Morning Delivery yet", response.read().decode())
                try:
                    urllib.request.urlopen("http://127.0.0.1:%d/verify" % port, timeout=10)
                    self.fail("expected 404")
                except urllib.error.HTTPError as exc:
                    self.assertEqual(exc.code, 404)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


class SealKeyResolutionTests(unittest.TestCase):
    def test_resolves_demo_key_and_env_key(self):
        doc = {"seal": {"key_id": "k_" + hashlib.sha256(DEFAULT_DEMO_SEAL_KEY.encode()).hexdigest()[:8]}}
        self.assertEqual(resolve_seal_key(doc, env={}), DEFAULT_DEMO_SEAL_KEY)
        self.assertEqual(resolve_seal_key(doc, env={"HOHOHOLD_SEAL_KEY": "env-key"}), "env-key")
        self.assertIsNone(resolve_seal_key({"seal": {"key_id": "k_other"}}, env={}))


class PublicRealStateTests(unittest.TestCase):
    """A public host publishes the synthetic fixture only; a real state is withheld unless opted in."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = pathlib.Path(self.tmp.name) / "live"
        self.state.mkdir()
        run_demo(out_dir=self.state)
        (self.state / "nice_list_receipt.json").replace(self.state / "receipt.json")
        (self.state / "nice_list_report.html").replace(self.state / "report.html")
        delivery = json.loads((self.state / "delivery.json").read_text(encoding="utf-8"))
        delivery["synthetic_fixture"] = False
        (self.state / "delivery.json").write_text(json.dumps(delivery), encoding="utf-8")
        self.servers = []

    def tearDown(self):
        for server, thread in self.servers:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.tmp.cleanup()

    def start(self, **kwargs):
        server = make_server(self.state, host=kwargs.pop("host", "0.0.0.0"), port=0, **kwargs)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self.servers.append((server, thread))
        return server

    def fetch(self, server, path):
        port = server.server_address[1]
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=10) as response:
                return response.status, response.read().decode("utf-8"), dict(response.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8"), dict(exc.headers)

    def test_public_host_withholds_a_real_state_by_default(self):
        server = self.start(host="0.0.0.0")
        status, page, headers = self.fetch(server, "/")
        self.assertEqual(status, 200)
        self.assertIn("REAL INBOX STATE", page)
        self.assertIn("summary withheld", page)
        self.assertNotIn("SYNTHETIC FIXTURE", page)
        self.assertNotIn("Receipt: VALID", page)
        self.assertNotIn("47 entries", page)
        self.assertNotIn("files read", page)
        self.assertNotIn("contract renewal", page)
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        status, body, _ = self.fetch(server, "/verify")
        self.assertEqual(status, 403)
        self.assertIn("REAL_STATE_WITHHELD", body)
        self.assertNotIn("VALID", body)
        status, body, _ = self.fetch(server, "/api/summary")
        self.assertEqual(status, 403)
        payload = json.loads(body)
        self.assertEqual(set(payload), {"published", "error"})
        self.assertFalse(payload["published"])
        self.assertNotIn("receipt_id", body)
        status, body, _ = self.fetch(server, "/healthz")
        self.assertEqual(status, 200)
        # the withheld view is still chosen from the bind host only
        self.assertTrue(server.public)
        self.assertFalse(server.publish_real_summary)

    def test_publishing_a_real_state_needs_the_explicit_opt_in(self):
        server = self.start(host="0.0.0.0", publish_real_summary=True)
        self.assertTrue(server.publish_real_summary)
        status, page, _ = self.fetch(server, "/")
        self.assertEqual(status, 200)
        self.assertIn("REAL INBOX STATE", page)
        self.assertIn("Receipt: VALID · 47 entries", page)
        self.assertIn("files read through the connector gateway", page)
        self.assertNotIn("contract renewal", page)
        status, body, _ = self.fetch(server, "/verify")
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith("VALID 47 entries"))
        status, body, _ = self.fetch(server, "/api/summary")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])

    def test_loopback_still_serves_a_real_state_in_full(self):
        server = self.start(host="127.0.0.1")
        self.assertFalse(server.public)
        status, page, _ = self.fetch(server, "/")
        self.assertEqual(status, 200)
        self.assertIn("Morning Delivery", page)
        status, body, _ = self.fetch(server, "/verify")
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith("VALID 47 entries"))


class PublicFullPageGuardTests(unittest.TestCase):
    """A full page on a non-loopback host starts only for a positively verified synthetic fixture."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = pathlib.Path(self.tmp.name) / "live"
        self.state.mkdir()
        run_demo(out_dir=self.state)
        (self.state / "nice_list_receipt.json").replace(self.state / "receipt.json")
        (self.state / "nice_list_report.html").replace(self.state / "report.html")
        self.servers = []

    def tearDown(self):
        for server, thread in self.servers:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.tmp.cleanup()

    def set_synthetic(self, value):
        delivery = json.loads((self.state / "delivery.json").read_text(encoding="utf-8"))
        delivery["synthetic_fixture"] = value
        (self.state / "delivery.json").write_text(json.dumps(delivery), encoding="utf-8")

    def start(self, host="0.0.0.0", **kwargs):
        server = make_server(self.state, host=host, port=0, **kwargs)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self.servers.append((server, thread))
        return server

    def fetch(self, server, path):
        port = server.server_address[1]
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=10) as response:
                return response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    def test_public_full_page_refuses_a_real_state_at_startup(self):
        self.set_synthetic(False)
        with self.assertRaises(ValueError) as ctx:
            make_server(self.state, host="0.0.0.0", port=0, public=False)
        self.assertIn("synthetic_fixture", str(ctx.exception))

    def test_public_full_page_refuses_missing_or_malformed_state(self):
        delivery = self.state / "delivery.json"
        original = delivery.read_text(encoding="utf-8")
        for broken in ("{not json", "[]", "{}", json.dumps({"synthetic_fixture": "true"}),
                       json.dumps({"synthetic_fixture": 1}), json.dumps({"synthetic_fixture": None})):
            delivery.write_text(broken, encoding="utf-8")
            with self.assertRaises(ValueError, msg=broken):
                make_server(self.state, host="0.0.0.0", port=0, public=False)
        delivery.unlink()
        with self.assertRaises(ValueError):
            make_server(self.state, host="0.0.0.0", port=0, public=False)
        delivery.write_text(original, encoding="utf-8")

    def test_public_full_page_starts_for_a_verified_synthetic_fixture(self):
        server = self.start(host="0.0.0.0", public=False)
        self.assertTrue(server.full_page_synthetic_only)
        status, page = self.fetch(server, "/")
        self.assertEqual(status, 200)
        self.assertIn("contract renewal", page)

    def test_public_full_page_is_withheld_if_the_state_turns_real_after_startup(self):
        server = self.start(host="0.0.0.0", public=False)
        status, page = self.fetch(server, "/")
        self.assertEqual(status, 200)
        self.assertIn("contract renewal", page)
        self.set_synthetic(False)
        for path in ("/", "/verify", "/api/summary"):
            status, body = self.fetch(server, path)
            self.assertEqual(status, 403, path)
            self.assertIn("REAL_STATE_WITHHELD", body, path)
            self.assertNotIn("contract renewal", body, path)

    def test_loopback_full_page_is_unaffected_by_the_synthetic_rule(self):
        self.set_synthetic(False)
        server = self.start(host="127.0.0.1", public=False)
        self.assertFalse(server.full_page_synthetic_only)
        status, page = self.fetch(server, "/")
        self.assertEqual(status, 200)
        self.assertIn("contract renewal", page)

    def test_serve_cli_refuses_public_full_page_for_a_real_state(self):
        from hohohold.cli import main
        self.set_synthetic(False)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = main(["serve", "--host", "0.0.0.0", "--port", "0", "--full-page",
                       "--state-dir", str(self.state)])
        self.assertEqual(rc, 2)
        self.assertIn("synthetic_fixture", stderr.getvalue())


class ServeOptionTests(unittest.TestCase):
    def test_serve_option_defaults_and_opt_in(self):
        from hohohold.cli import build_parser
        default = build_parser().parse_args(["serve"])
        self.assertFalse(default.publish_real_summary)
        opted_in = build_parser().parse_args(["serve", "--host", "0.0.0.0", "--publish-real-summary"])
        self.assertTrue(opted_in.publish_real_summary)


if __name__ == "__main__":
    unittest.main()
