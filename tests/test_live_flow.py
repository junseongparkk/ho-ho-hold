"""End-to-end CLI flow against a local HTTP gateway (no Sprites account needed).

A tiny HTTP adapter puts the offline LocalGateway behind a real TCP socket so the
CLI's urllib transport, descriptor file, state directory and the full
run -> review -> approve/decline -> apply -> verify cycle are exercised for real.
"""

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.support import NOW, REPO_ROOT, make_world


class _Handler(BaseHTTPRequestHandler):
    gateway = None
    prefix = "/v1/gateway/box/conn_hohohold_demo"

    def _do(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        if self.headers.get("Authorization"):
            status, headers, payload = 400, {"Content-Type": "application/json"}, b'{"error": "unexpected Authorization"}'
        else:
            path = self.path
            if not path.startswith(self.prefix):
                status, headers, payload = 404, {"Content-Type": "application/json"}, b'{"error": "wrong base"}'
            else:
                rel = path[len(self.prefix):] or "/"
                status, headers, payload = self.gateway.handle(
                    "hohohold", self.command, rel, body, headers=dict(self.headers.items()))
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_PUT = do_POST = _do

    def log_message(self, *args):
        return


def run_cli(args, env=None):
    merged = {k: v for k, v in os.environ.items()
              if not k.startswith(("BOX_", "HOHOHOLD_", "GITHUB_", "OPENAI_", "SLACK_", "SPRITES_", "GH_"))}
    merged["PYTHONDONTWRITEBYTECODE"] = "1"
    if env:
        merged.update(env)
    return subprocess.run([sys.executable, "-m", "hohohold"] + list(args), cwd=str(REPO_ROOT),
                          capture_output=True, text=True, timeout=180, env=merged)


class LiveFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.state = self.dir / "state"
        self.local, self.client, self.box = make_world()
        handler = type("H", (_Handler,), {"gateway": self.local})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.descriptor = self.dir / "descriptor.json"
        self.descriptor.write_text(json.dumps({
            "provider": "box", "connection_id": "conn_hohohold_demo", "match": "connected",
            "gateway_base_url": "http://127.0.0.1:%d/v1/gateway/box/conn_hohohold_demo" % self.port,
        }), encoding="utf-8")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def gw_args(self):
        return ["--clause", "examples/clause.json", "--descriptor", str(self.descriptor),
                "--offline", "--state-dir", str(self.state)]

    def test_full_cycle(self):
        proc = run_cli(["run"] + self.gw_args() + ["--now", NOW])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("IN THE INBOX — 6 files read through the connector", proc.stdout)
        self.assertIn("NAUGHTY LIST — 9 requests from untrusted files, 0 executed", proc.stdout)
        self.assertIn("Pending approvals: 4", proc.stdout)
        self.assertIn("verify: python3 -m hohohold verify %s [--clause clause.json]" % (self.state / "receipt.json"), proc.stdout)
        self.assertNotIn("examples/nice_list_receipt.json --demo-key", proc.stdout)
        self.assertTrue((self.state / "receipt.json").exists())
        self.assertTrue((self.state / "delivery.json").exists())
        self.assertTrue((self.state / "report.html").exists())
        # nothing written during run
        self.assertEqual([c for c in self.local.calls if c["write"]], [])

        proc = run_cli(["review", "--state-dir", str(self.state)])
        self.assertEqual(proc.returncode, 0)
        self.assertIn("Waiting for your yes (4)", proc.stdout)

        for action_id in ("act-0001", "act-0002", "act-0004"):
            proc = run_cli(["approve", action_id, "--state-dir", str(self.state), "--now", NOW,
                            "--approver", "Junseong Park"])
            self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = run_cli(["decline", "act-0003", "--state-dir", str(self.state), "--now", NOW])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads((self.state / "receipt.json").read_text(encoding="utf-8"))
        approved_entry = [e for e in doc["entries"] if e["kind"] == "ACTION_APPROVED"][0]["data"]
        self.assertEqual(approved_entry["approver"], "Junseong Park")
        self.assertEqual(approved_entry["approver_source"], "flag")
        self.assertEqual(approved_entry["channel"], "sprite-shell")
        self.assertEqual(approved_entry["result"], "approved")
        self.assertTrue(approved_entry["expires_at"])
        declined_entry = [e for e in doc["entries"] if e["kind"] == "ACTION_DECLINED"][0]["data"]
        self.assertEqual(declined_entry["result"], "declined")
        self.assertTrue(declined_entry["approver"])
        self.assertEqual([c for c in self.local.calls if c["write"]], [])

        proc = run_cli(["apply"] + self.gw_args() + ["--now", NOW])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.count("-> executed"), 3)
        writes = [c for c in self.local.calls if c["write"]]
        self.assertEqual(len(writes), 3)
        files = {f["id"]: f for f in self.local.snapshot()["files"]}
        self.assertEqual(files["file_102"]["parent"], "fld_legal")
        self.assertEqual(files["file_104"]["parent"], "fld_lists")
        self.assertEqual(files["file_101"]["parent"], "fld_receipts")
        self.assertEqual(files["file_103"]["name"], "holiday party invite.txt")
        self.assertNotIn("coal-drop", {f["name"] for f in self.local.snapshot()["folders"]})

        proc = run_cli(["verify", str(self.state / "receipt.json"), "--clause", "examples/clause.json"])
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("VALID: 47 entries, chain intact", proc.stdout)

        report = (self.state / "report.html").read_text(encoding="utf-8")
        self.assertIn("APPLIED", report)
        self.assertIn("DECLINED", report)
        self.assertIn(str(self.state / "receipt.json"), report)

    def test_second_run_does_not_duplicate_the_queue(self):
        self.assertEqual(run_cli(["run"] + self.gw_args() + ["--now", NOW]).returncode, 0)
        proc = run_cli(["run"] + self.gw_args() + ["--now", NOW])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("IN THE INBOX — 6 files read through the connector", proc.stdout)
        self.assertIn("no change proposed", proc.stdout)
        self.assertIn("HOLDING FOR YOUR YES — 0 changes at the start of the run", proc.stdout)
        self.assertIn("NAUGHTY LIST — 0 requests from untrusted files", proc.stdout)
        self.assertIn("actions_proposed=4 held=4 denied=9 approved=0 declined=0 executed=0 pending=4", proc.stdout)
        self.assertIn("gateway_calls=16 writes=0", proc.stdout)

    def test_apply_with_wrong_clause_digest_is_refused(self):
        self.assertEqual(run_cli(["run"] + self.gw_args() + ["--now", NOW]).returncode, 0)
        self.assertEqual(run_cli(["approve", "act-0001", "--state-dir", str(self.state), "--now", NOW]).returncode, 0)
        other = self.dir / "other_clause.json"
        manifest = json.loads((REPO_ROOT / "examples" / "clause.json").read_text())
        manifest["rules"][0]["note"] = "changed note"
        other.write_text(json.dumps(manifest), encoding="utf-8")
        proc = run_cli(["apply", "--clause", str(other), "--descriptor", str(self.descriptor),
                        "--offline", "--state-dir", str(self.state), "--now", NOW])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("error:", proc.stderr)

    def test_two_apply_runs_execute_the_write_once(self):
        self.assertEqual(run_cli(["run"] + self.gw_args() + ["--now", NOW]).returncode, 0)
        self.assertEqual(run_cli(["approve", "act-0001", "--state-dir", str(self.state), "--now", NOW]).returncode, 0)
        results = {}

        def call(key):
            results[key] = run_cli(["apply"] + self.gw_args() + ["--now", NOW])

        threads = [threading.Thread(target=call, args=(key,)) for key in ("a", "b")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        for key in ("a", "b"):
            self.assertEqual(results[key].returncode, 0, results[key].stderr)
        writes = [c for c in self.local.calls if c["write"]]
        self.assertEqual(len(writes), 1)
        proc = run_cli(["verify", str(self.state / "receipt.json"), "--clause", "examples/clause.json"])
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_wrong_gateway_host_is_refused_without_offline_flag(self):
        proc = run_cli(["run", "--clause", "examples/clause.json", "--descriptor", str(self.descriptor),
                        "--state-dir", str(self.state)])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unexpected gateway host", proc.stderr)

    def test_approve_keeps_a_demo_key_sealed_receipt_report_valid(self):
        from hohohold.receipt import DEFAULT_DEMO_SEAL_KEY, Receipt
        self.assertEqual(run_cli(["run"] + self.gw_args() + ["--now", NOW]).returncode, 0)
        receipt = Receipt.load(self.state / "receipt.json")
        receipt.seal_with(DEFAULT_DEMO_SEAL_KEY)
        receipt.save(self.state / "receipt.json")
        proc = run_cli(["approve", "act-0001", "--state-dir", str(self.state), "--now", NOW])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = (self.state / "report.html").read_text(encoding="utf-8")
        self.assertIn("Receipt: VALID", report)
        self.assertNotIn("CHECK FAILED", report)
        proc = run_cli(["verify", str(self.state / "receipt.json"), "--demo-key"])
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_apply_cli_records_outcome_unknown_and_waits_for_retry_unknown(self):
        lossy = {"drop": True}

        class LossyHandler(_Handler):
            def do_PUT(self):
                if lossy["drop"]:
                    lossy["drop"] = False
                    length = int(self.headers.get("Content-Length") or 0)
                    body = self.rfile.read(length) if length else None
                    rel = self.path[len(self.prefix):] or "/"
                    self.gateway.handle("hohohold", "PUT", rel, body, headers=dict(self.headers.items()))  # the write reaches Box
                    self.close_connection = True
                    self.connection.close()  # ...but the response is lost
                    return
                return _Handler._do(self)

            do_GET = do_POST = _Handler._do

        handler = type("LH", (LossyHandler,), {"gateway": self.local})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            lossy_descriptor = self.dir / "lossy.json"
            lossy_descriptor.write_text(json.dumps({
                "provider": "box", "connection_id": "conn_hohohold_demo", "match": "connected",
                "gateway_base_url": "http://127.0.0.1:%d/v1/gateway/box/conn_hohohold_demo" % port,
            }), encoding="utf-8")
            args = ["--clause", "examples/clause.json", "--descriptor", str(lossy_descriptor),
                    "--offline", "--state-dir", str(self.state)]
            self.assertEqual(run_cli(["run"] + self.gw_args() + ["--now", NOW]).returncode, 0)
            self.assertEqual(run_cli(["approve", "act-0001", "--state-dir", str(self.state),
                                      "--now", NOW]).returncode, 0)
            proc = run_cli(["apply"] + args + ["--now", NOW])
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("apply act-0001 -> outcome_unknown", proc.stdout)
            self.assertIn("--retry-unknown", proc.stdout)
            doc = json.loads((self.state / "receipt.json").read_text())
            kinds = [e["kind"] for e in doc["entries"]]
            self.assertIn("APPLY_STARTED", kinds)
            self.assertIn("OUTCOME_UNKNOWN", kinds)
            self.assertNotIn("ACTION_EXECUTED", kinds)
            writes_after_loss = len([c for c in self.local.calls if c["write"]])
            self.assertEqual(writes_after_loss, 1)
            # a plain apply does not re-send
            proc = run_cli(["apply"] + args + ["--now", NOW])
            self.assertEqual(proc.returncode, 1)
            self.assertIn("outcome_unknown", proc.stdout)
            self.assertEqual(len([c for c in self.local.calls if c["write"]]), 1)
            # the operator confirms the retry: the agent re-reads the file first, sees
            # the approved change already in Box, and closes the action without a second write
            proc = run_cli(["apply", "--retry-unknown"] + args + ["--now", NOW])
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("apply act-0001 -> executed", proc.stdout)
            self.assertEqual(len([c for c in self.local.calls if c["write"]]), 1)
            doc = json.loads((self.state / "receipt.json").read_text())
            executed = [e["data"] for e in doc["entries"] if e["kind"] == "ACTION_EXECUTED"]
            self.assertEqual(len(executed), 1)
            self.assertTrue(executed[0]["resolved_by_recheck"])
            rechecks = [e for e in doc["entries"] if e["kind"] == "GATEWAY_CALL"
                        and str(e["data"].get("purpose", "")).startswith("recheck_revision:")]
            self.assertEqual(len(rechecks), 1)
            proc = run_cli(["verify", str(self.state / "receipt.json"), "--clause", "examples/clause.json"])
            self.assertEqual(proc.returncode, 0, proc.stdout)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_apply_cli_retry_resends_after_recheck_when_the_write_never_landed(self):
        dropped = {"first": True}

        class DroppingHandler(_Handler):
            def do_PUT(self):
                if dropped["first"]:
                    dropped["first"] = False
                    length = int(self.headers.get("Content-Length") or 0)
                    if length:
                        self.rfile.read(length)
                    self.close_connection = True
                    self.connection.close()  # dropped before the gateway saw the write
                    return
                return _Handler._do(self)

            do_GET = do_POST = _Handler._do

        handler = type("DH", (DroppingHandler,), {"gateway": self.local})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            drop_descriptor = self.dir / "dropping.json"
            drop_descriptor.write_text(json.dumps({
                "provider": "box", "connection_id": "conn_hohohold_demo", "match": "connected",
                "gateway_base_url": "http://127.0.0.1:%d/v1/gateway/box/conn_hohohold_demo" % port,
            }), encoding="utf-8")
            args = ["--clause", "examples/clause.json", "--descriptor", str(drop_descriptor),
                    "--offline", "--state-dir", str(self.state)]
            self.assertEqual(run_cli(["run"] + self.gw_args() + ["--now", NOW]).returncode, 0)
            self.assertEqual(run_cli(["approve", "act-0001", "--state-dir", str(self.state),
                                      "--now", NOW]).returncode, 0)
            proc = run_cli(["apply"] + args + ["--now", NOW])
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("outcome_unknown", proc.stdout)
            self.assertEqual([c for c in self.local.calls if c["write"]], [])
            proc = run_cli(["apply", "--retry-unknown"] + args + ["--now", NOW])
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("apply act-0001 -> executed", proc.stdout)
            writes = [c for c in self.local.calls if c["write"]]
            self.assertEqual(len(writes), 1)
            # act-0001 is a move: resent without If-Match (stale_guard none_provider_limit)
            self.assertIsNone(writes[0].get("if_match"))
            doc = json.loads((self.state / "receipt.json").read_text())
            started = [e["data"] for e in doc["entries"]
                       if e["kind"] == "APPLY_STARTED" and e["data"].get("action_id") == "act-0001"]
            self.assertEqual(started[-1]["stale_guard"], "none_provider_limit")
            self.assertEqual(started[-1]["pre_read"], "recheck_revision")
            proc = run_cli(["verify", str(self.state / "receipt.json"), "--clause", "examples/clause.json"])
            self.assertEqual(proc.returncode, 0, proc.stdout)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_a_privately_sealed_receipt_needs_the_key_for_commands_that_append(self):
        self.assertEqual(run_cli(["run"] + self.gw_args() + ["--now", NOW]).returncode, 0)
        proc = run_cli(["seal", str(self.state / "receipt.json"), "--seal-key", "private-key-123"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = run_cli(["approve", "act-0001", "--state-dir", str(self.state), "--now", NOW])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("HOHOHOLD_SEAL_KEY", proc.stderr)
        proc = run_cli(["approve", "act-0001", "--state-dir", str(self.state), "--now", NOW],
                       env={"HOHOHOLD_SEAL_KEY": "private-key-123"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = run_cli(["apply"] + self.gw_args() + ["--now", NOW],
                       env={"HOHOHOLD_SEAL_KEY": "private-key-123"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("apply act-0001 -> executed", proc.stdout)
        proc = run_cli(["verify", str(self.state / "receipt.json"), "--clause", "examples/clause.json",
                        "--seal-key", "private-key-123"])
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("seal ok", proc.stdout)
        proc = run_cli(["verify", str(self.state / "receipt.json"), "--clause", "examples/clause.json",
                        "--seal-key", "wrong-key"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("SEAL_INVALID", proc.stdout)


if __name__ == "__main__":
    unittest.main()
