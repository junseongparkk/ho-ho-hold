import copy
import json
import unittest

from hohohold.agent import run_morning_delivery
from hohohold.approvals import (
    ApprovalError,
    apply_approved,
    approve_action,
    awaiting_apply,
    decline_action,
    held_actions,
    is_approval_expired,
    last_verified,
    parse_now,
    pending_approvals,
)
from hohohold.clause import Clause
from hohohold.gateway import GatewayClient, GatewayNetworkError
from hohohold.receipt import Receipt, derive_summary, entry_hash, verify_document
from hohohold.util import digest_of
from tests.support import NOW, make_world, load_clause, load_descriptor


def prepared():
    local, client, box = make_world()
    clause = load_clause()
    receipt = Receipt(clause.digest, created_at=NOW)
    run_morning_delivery(gateway=client, clause=clause, receipt=receipt, now=NOW,
                         inbox_folder_id=clause.inbox_folder_id)
    return local, client, box, clause, receipt


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.local, self.client, self.box, self.clause, self.receipt = prepared()

    def test_pending_approvals_are_the_four_held_actions(self):
        pending = pending_approvals(self.receipt)
        self.assertEqual([a["action_id"] for a in pending], ["act-0001", "act-0002", "act-0003", "act-0004"])
        self.assertEqual(awaiting_apply(self.receipt), [])

    def test_held_actions_store_full_payload(self):
        held = held_actions(self.receipt)["act-0001"]
        for key in ("action_id", "digest", "method", "path", "body", "context", "title", "rule_id"):
            self.assertIn(key, held)

    def test_approve_moves_to_awaiting_apply(self):
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        self.assertEqual([a["action_id"] for a in pending_approvals(self.receipt)],
                         ["act-0002", "act-0003", "act-0004"])
        self.assertEqual([a["action_id"] for a in awaiting_apply(self.receipt)], ["act-0001"])
        doc = self.receipt.to_dict()
        self.assertEqual(doc["summary"]["actions_approved"], 1)
        self.assertEqual(doc["summary"]["pending_approval"], 3)
        self.assertEqual(doc["summary"]["awaiting_apply"], 1)
        approved = [e for e in doc["entries"] if e["kind"] == "ACTION_APPROVED"][0]["data"]
        self.assertTrue(approved["token_id"].startswith("tok_"))
        self.assertEqual(approved["note"], "ok")

    def test_approve_unknown_raises(self):
        with self.assertRaises(ApprovalError):
            approve_action(self.receipt, "act-9999", now=NOW)

    def test_approve_twice_raises(self):
        approve_action(self.receipt, "act-0001", now=NOW)
        with self.assertRaises(ApprovalError):
            approve_action(self.receipt, "act-0001", now=NOW)

    def test_decline_then_approve_raises(self):
        decline_action(self.receipt, "act-0001", now=NOW, note="no")
        with self.assertRaises(ApprovalError):
            approve_action(self.receipt, "act-0001", now=NOW)

    def test_approve_then_decline_withdraws_the_yes(self):
        approve_action(self.receipt, "act-0001", now=NOW)
        decline_action(self.receipt, "act-0001", now=NOW, note="changed my mind")
        self.assertEqual(awaiting_apply(self.receipt), [])
        self.assertEqual(apply_approved(self.receipt, self.client, self.clause, now=NOW), [])
        self.assertEqual([c for c in self.local.calls if c["write"]], [])
        self.assertTrue(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok)

    def test_decline_twice_raises(self):
        decline_action(self.receipt, "act-0001", now=NOW)
        with self.assertRaises(ApprovalError):
            decline_action(self.receipt, "act-0001", now=NOW)

    def test_decline_unknown_raises(self):
        with self.assertRaises(ApprovalError):
            decline_action(self.receipt, "act-9999", now=NOW)


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.local, self.client, self.box, self.clause, self.receipt = prepared()

    def test_apply_only_approved_and_only_once(self):
        approve_action(self.receipt, "act-0001", now=NOW)
        approve_action(self.receipt, "act-0004", now=NOW)
        results = apply_approved(self.receipt, self.client, self.clause, now=NOW)
        self.assertEqual([r["action_id"] for r in results], ["act-0001", "act-0004"])
        self.assertTrue(all(r["status"] == "executed" for r in results))
        files = {f["id"]: f for f in self.local.snapshot()["files"]}
        self.assertEqual(files["file_102"]["parent"], "fld_legal")
        self.assertEqual(files["file_101"]["parent"], "fld_receipts")
        self.assertEqual(files["file_104"]["parent"], "fld_inbox")  # not approved
        self.assertEqual(files["file_103"]["name"], "holiday party invite.txt")  # not approved
        self.assertEqual(apply_approved(self.receipt, self.client, self.clause, now=NOW), [])
        writes = [c for c in self.local.calls if c["write"]]
        self.assertEqual(len(writes), 2)
        self.assertTrue(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok)

    def test_decline_then_apply_does_nothing(self):
        decline_action(self.receipt, "act-0001", now=NOW)
        self.assertEqual(apply_approved(self.receipt, self.client, self.clause, now=NOW), [])
        self.assertEqual([c for c in self.local.calls if c["write"]], [])

    def test_execution_refused_when_clause_tightened(self):
        approve_action(self.receipt, "act-0001", now=NOW)
        manifest = json.loads(json.dumps(self.clause.manifest))
        for rule in manifest["rules"]:
            if rule["id"] == "C-03":
                rule["effect"] = "deny"
        stricter = Clause.from_dict(manifest)
        results = apply_approved(self.receipt, self.client, stricter, now=NOW)
        self.assertEqual(results[0]["status"], "refused")
        self.assertEqual(results[0]["code"], "DENIED_BY_RULE")
        self.assertEqual([c for c in self.local.calls if c["write"]], [])
        doc = self.receipt.to_dict()
        self.assertEqual(doc["summary"]["writes_executed"], 0)
        self.assertTrue(any(e["kind"] == "ACTION_EXECUTION_REFUSED" for e in doc["entries"]))
        # still verifies against the clause it was created under
        self.assertTrue(verify_document(doc, clause_sha256=self.clause.digest).ok)

    def test_apply_refuses_an_action_whose_context_lost_its_origin(self):
        for entry in self.receipt.entries:
            if entry["kind"] in ("ACTION_PROPOSED", "ACTION_HELD") and entry["data"]["action_id"] == "act-0001":
                entry["data"]["context"].pop("origin", None)
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        results = apply_approved(self.receipt, self.client, self.clause, now=NOW)
        self.assertEqual(results[0]["status"], "refused")
        self.assertEqual(results[0]["code"], "DENIED_UNTRUSTED_ORIGIN")
        self.assertEqual([c for c in self.local.calls if c["write"]], [])

    def test_gateway_failure_records_action_failed(self):
        approve_action(self.receipt, "act-0001", now=NOW)

        def failing_transport(method, url, headers, body, timeout):
            if method == "PUT":
                return 500, {"Content-Type": "application/json"}, b'{"error": "boom"}'
            return self.local.transport("hohohold")(method, url, headers, body, timeout)

        broken = GatewayClient(load_descriptor(), transport=failing_transport, allow_offline=True)
        results = apply_approved(self.receipt, broken, self.clause, now=NOW)
        self.assertEqual(results[0]["status"], "failed")
        doc = self.receipt.to_dict()
        self.assertEqual(doc["summary"]["writes_executed"], 0)
        self.assertTrue(any(e["kind"] == "ACTION_FAILED" for e in doc["entries"]))
        result = verify_document(doc, clause_sha256=self.clause.digest)
        # a failed attempt did not change anything; it still verifies and can be retried later
        self.assertTrue(result.ok, result.problems)

    def test_last_verified_helper(self):
        self.assertTrue(last_verified(self.receipt))
        self.assertFalse(last_verified(self.receipt, clause_sha256="0" * 64))

    def test_apply_after_a_lost_response_converges_to_one_final_state(self):
        from hohohold.gateway import GatewayNetworkError
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        transport = self.local.transport("hohohold")
        lost = {"first": True}

        def lossy(method, url, headers, body, timeout):
            status, resp_headers, payload = transport(method, url, headers, body, timeout)
            if method == "PUT" and lost["first"]:
                lost["first"] = False
                raise GatewayNetworkError("the response was lost after the gateway accepted the write")
            return status, resp_headers, payload

        before = len(self.receipt.entries)
        results = apply_approved(self.receipt, GatewayClient(load_descriptor(), transport=lossy, allow_offline=True),
                                 self.clause, now=NOW)
        self.assertEqual([r["status"] for r in results], ["outcome_unknown"])
        self.assertEqual(results[0]["code"], "OUTCOME_UNKNOWN")
        # the attempt and its unknown result are both on record; nothing was executed yet
        # (the move pre-read GATEWAY_CALL precedes APPLY_STARTED)
        new_kinds = [e["kind"] for e in self.receipt.entries[before:]]
        self.assertEqual(new_kinds, ["GATEWAY_CALL", "APPLY_STARTED", "OUTCOME_UNKNOWN"])
        self.assertEqual([e for e in self.receipt.entries if e["kind"] == "ACTION_EXECUTED"], [])
        self.assertEqual(len([c for c in self.local.calls if c["write"]]), 1)
        self.assertTrue(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok)
        # a plain apply does NOT re-send behind the operator's back
        again = apply_approved(self.receipt, self.client, self.clause, now=NOW)
        self.assertEqual([r["status"] for r in again], ["outcome_unknown"])
        self.assertEqual(len([c for c in self.local.calls if c["write"]]), 1)
        # the operator confirms the retry: Box is re-read first and already shows the
        # approved change, so the action is closed from the recheck with NO second write
        results = apply_approved(self.receipt, self.client, self.clause, now=NOW, retry_unknown=True)
        self.assertEqual([r["status"] for r in results], ["executed"])
        self.assertTrue(results[0].get("resolved_by_recheck"))
        self.assertEqual(len([c for c in self.local.calls if c["write"]]), 1)
        files = {f["id"]: f for f in self.local.snapshot()["files"]}
        self.assertEqual(files["file_102"]["name"], "2026-12-26_contract-renewal-note.txt")
        self.assertEqual(files["file_102"]["parent"], "fld_legal")
        # no write response was ever recorded, so writes_executed stays 0; the action is
        # closed as actions_executed=1 from the recheck
        self.assertEqual(self.receipt.to_dict()["summary"]["writes_executed"], 0)
        self.assertEqual(self.receipt.to_dict()["summary"]["actions_executed"], 1)
        resolved = [e for e in self.receipt.entries if e["kind"] == "ACTION_EXECUTED"][-1]["data"]
        self.assertTrue(resolved["resolved_by_recheck"])
        self.assertEqual(resolved["observed_revision"], "2")
        self.assertEqual(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok, True)

    def test_apply_started_and_outcome_unknown_are_recorded_before_and_after_the_send(self):
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        results = apply_approved(self.receipt, self.client, self.clause, now=NOW)
        self.assertEqual([r["status"] for r in results], ["executed"])
        kinds = [e["kind"] for e in self.receipt.entries]
        started = kinds.index("APPLY_STARTED")
        self.assertLess(started, kinds.index("GATEWAY_CALL", started))
        self.assertLess(kinds.index("GATEWAY_CALL", started), kinds.index("ACTION_EXECUTED", started))
        data = self.receipt.entries[started]["data"]
        self.assertEqual(data["action_id"], "act-0001")
        self.assertEqual(data["method"], "PUT")
        self.assertTrue(data["request_sha256"])
        self.assertEqual(kinds.count("OUTCOME_UNKNOWN"), 0)
        self.assertTrue(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok)

    def test_an_unresolved_apply_started_blocks_automatic_resend(self):
        # Simulates a crash after APPLY_STARTED was written and before any outcome was
        # recorded: the next apply treats the action as OUTCOME_UNKNOWN, not as unsent.
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        results = apply_approved(self.receipt, self.client, self.clause, now=NOW, retry_unknown=False)
        self.assertEqual([r["status"] for r in results], ["executed"])
        # remove the trailing recorded outcome to model a process that died mid-send
        trimmed = [e for e in self.receipt.entries
                   if not (e["data"].get("action_id") == "act-0001"
                           and e["kind"] in ("GATEWAY_CALL", "ACTION_EXECUTED"))]
        receipt2 = Receipt(self.clause.digest, created_at=NOW, entries=[])
        for entry in trimmed:
            receipt2.append(entry["kind"], entry["data"], ts=entry["ts"])
        self.assertTrue(verify_document(receipt2.to_dict(), clause_sha256=self.clause.digest).ok)
        calls_before = len([c for c in self.local.calls if c["write"]])
        results = apply_approved(receipt2, self.client, self.clause, now=NOW)
        self.assertEqual([r["status"] for r in results], ["outcome_unknown"])
        self.assertEqual(len([c for c in self.local.calls if c["write"]]), calls_before)
        # the retry re-reads Box, finds the approved change already in place, and closes
        # the action without sending the write a second time
        results = apply_approved(receipt2, self.client, self.clause, now=NOW, retry_unknown=True)
        self.assertEqual([r["status"] for r in results], ["executed"])
        self.assertTrue(results[0].get("resolved_by_recheck"))
        self.assertEqual(len([c for c in self.local.calls if c["write"]]), calls_before)
        self.assertTrue(verify_document(receipt2.to_dict(), clause_sha256=self.clause.digest).ok)

    def test_parse_now(self):
        self.assertEqual(parse_now(None, NOW), NOW)
        self.assertEqual(parse_now(NOW, "x"), NOW)
        with self.assertRaises(ValueError):
            parse_now("not-a-date", NOW)


class DigestBindingTests(unittest.TestCase):
    def setUp(self):
        self.local, self.client, self.box, self.clause, self.receipt = prepared()
        self.actions = held_actions(self.receipt)

    def _digest(self, action):
        return digest_of({"kind": action["kind"], "method": action["method"], "path": action["path"],
                          "body": action["body"], "context": action["context"],
                          "expected_source_revision": action["expected_source_revision"]})

    def test_digest_is_the_hash_of_kind_method_path_body_and_context(self):
        for action in self.actions.values():
            self.assertEqual(action["digest"], self._digest(action))

    def test_digest_binds_the_expected_source_revision(self):
        action = self.actions["act-0001"]
        self.assertEqual(action["expected_source_revision"], "1")
        data = copy.deepcopy(action)
        data["expected_source_revision"] = "2"
        self.assertNotEqual(self._digest(data), action["digest"])
        data["expected_source_revision"] = None
        self.assertNotEqual(self._digest(data), action["digest"])

    def test_changing_any_effect_field_changes_the_digest(self):
        action = self.actions["act-0001"]
        base = action["digest"]
        for key, value in (("method", "POST"), ("path", "/files/file_999")):
            data = copy.deepcopy(action)
            data[key] = value
            self.assertNotEqual(self._digest(data), base, key)
        data = copy.deepcopy(action)
        data["body"]["name"] = "2026-12-26_other-name.txt"
        self.assertNotEqual(self._digest(data), base, "body.name")
        data = copy.deepcopy(action)
        data["body"]["parent"]["id"] = "fld_inbox"
        self.assertNotEqual(self._digest(data), base, "body.parent.id")
        for key, value in (("folder_id", "fld_receipts"), ("file_id", "file_999"),
                           ("source_folder_id", "fld_legal"), ("origin", "untrusted_file")):
            data = copy.deepcopy(action)
            data["context"][key] = value
            self.assertNotEqual(self._digest(data), base, key)

    def test_digest_binds_any_body_content_including_upload_text(self):
        action = self.actions["act-0001"]
        base = self._digest(action)
        data = copy.deepcopy(action)
        data["body"]["content"] = "different bytes"
        self.assertNotEqual(self._digest(data), base)

    def test_the_planner_proposes_rename_move_only(self):
        for action in self.actions.values():
            self.assertEqual(action["kind"], "tidy_file")
            self.assertEqual(action["method"], "PUT")
            self.assertTrue(action["path"].startswith("/files/"))
            self.assertEqual(set(action["body"]) - {"name", "parent"}, set())

    def test_planner_labels_rename_and_move_stale_guard(self):
        # act-0001 (contract -> Legal) is a move; act-0003 (party invite) is a rename only
        self.assertEqual(self.actions["act-0001"]["stale_guard"], "none_provider_limit")
        self.assertEqual(self.actions["act-0001"]["body"]["parent"], {"id": "fld_legal"})
        self.assertEqual(self.actions["act-0003"]["stale_guard"], "conditional_if_match")
        self.assertEqual(self.actions["act-0003"]["body"], {"name": "2026-12-30_holiday-party-invite.txt"})
        self.assertEqual(self.actions["act-0002"]["stale_guard"], "none_provider_limit")
        self.assertEqual(self.actions["act-0004"]["stale_guard"], "none_provider_limit")


class ExpiryTests(unittest.TestCase):
    def setUp(self):
        self.local, self.client, self.box, self.clause, self.receipt = prepared()

    def test_approval_records_an_expiry_and_rejects_a_second_yes_before_it(self):
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        approvals = [e["data"] for e in self.receipt.entries if e["kind"] == "ACTION_APPROVED"]
        self.assertEqual(len(approvals), 1)
        self.assertEqual(approvals[0]["expires_at"], "2026-12-28T08:00:00+09:00")
        self.assertFalse(is_approval_expired(approvals[0], NOW))
        self.assertTrue(is_approval_expired(approvals[0], "2026-12-28T08:00:01+09:00"))
        with self.assertRaises(ApprovalError):
            approve_action(self.receipt, "act-0001", now=NOW)

    def test_expired_yes_is_refused_then_a_fresh_yes_executes_once(self):
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        later = "2026-12-28T08:00:01+09:00"
        results = apply_approved(self.receipt, self.client, self.clause, now=later)
        self.assertEqual(results[0]["status"], "refused")
        self.assertEqual(results[0]["code"], "APPROVAL_EXPIRED")
        self.assertEqual([c for c in self.local.calls if c["write"]], [])
        self.assertTrue(any(e["kind"] == "ACTION_EXECUTION_REFUSED" and e["data"]["code"] == "APPROVAL_EXPIRED"
                            for e in self.receipt.entries))
        self.assertEqual(awaiting_apply(self.receipt), [])
        self.assertIn("act-0001", [a["action_id"] for a in pending_approvals(self.receipt)])
        self.assertTrue(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok)

        approve_action(self.receipt, "act-0001", now=later, note="again")
        tokens = [e["data"]["token_id"] for e in self.receipt.entries if e["kind"] == "ACTION_APPROVED"]
        self.assertEqual(len(tokens), 2)
        self.assertNotEqual(tokens[0], tokens[1])
        results = apply_approved(self.receipt, self.client, self.clause, now=later)
        self.assertEqual([r["status"] for r in results], ["executed"])
        self.assertEqual(len([c for c in self.local.calls if c["write"]]), 1)
        result = verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest)
        self.assertTrue(result.ok, result.problems)

    def test_summary_counts_an_expired_yes_as_waiting_again(self):
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        self.assertEqual(self.receipt.to_dict()["summary"]["pending_approval"], 3)
        self.assertEqual(self.receipt.to_dict()["summary"]["awaiting_apply"], 1)
        later = "2026-12-28T08:00:01+09:00"
        apply_approved(self.receipt, self.client, self.clause, now=later)
        summary = self.receipt.to_dict()["summary"]
        self.assertEqual(summary["pending_approval"], 4)
        self.assertEqual(summary["awaiting_apply"], 0)
        self.assertEqual([a["action_id"] for a in pending_approvals(self.receipt)],
                         ["act-0001", "act-0002", "act-0003", "act-0004"])
        approve_action(self.receipt, "act-0001", now=later, note="again")
        summary = self.receipt.to_dict()["summary"]
        self.assertEqual(summary["pending_approval"], 3)
        self.assertEqual(summary["awaiting_apply"], 1)

    def test_repeated_apply_does_not_duplicate_the_expired_refusal(self):
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        later = "2026-12-28T08:00:01+09:00"
        apply_approved(self.receipt, self.client, self.clause, now=later)
        before = len(self.receipt.entries)
        results = apply_approved(self.receipt, self.client, self.clause, now=later)
        self.assertEqual(results[0]["status"], "refused")
        self.assertEqual(len(self.receipt.entries), before)
        refused = [e for e in self.receipt.entries if e["kind"] == "ACTION_EXECUTION_REFUSED"]
        self.assertEqual(len(refused), 1)
        self.assertTrue(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok)

    def test_repeated_apply_does_not_duplicate_a_clause_refusal(self):
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        manifest = json.loads(json.dumps(self.clause.manifest))
        for rule in manifest["rules"]:
            if rule["id"] == "C-03":
                rule["effect"] = "deny"
        stricter = Clause.from_dict(manifest)
        apply_approved(self.receipt, self.client, stricter, now=NOW)
        before = len(self.receipt.entries)
        results = apply_approved(self.receipt, self.client, stricter, now=NOW)
        self.assertEqual(results[0]["status"], "refused")
        self.assertEqual(len(self.receipt.entries), before)


def _rechain(doc):
    out = copy.deepcopy(doc)
    head = "0" * 64
    for index, entry in enumerate(out["entries"], start=1):
        entry["seq"] = index
        entry["prev"] = head
        entry["hash"] = entry_hash(index, entry["ts"], entry["kind"], entry["data"], head)
        head = entry["hash"]
    out["summary"] = derive_summary(out["entries"])
    return out


class StaleStateRetryTests(unittest.TestCase):
    """expected_source_revision + If-Match + recheck before retry."""

    def setUp(self):
        self.local, self.client, self.box, self.clause, self.receipt = prepared()

    def _touch_file(self, file_id="file_102", payload=None):
        """Someone edits the file in Box; its etag moves on."""
        body = json.dumps(payload or {"name": "contract renewal note 2026-12-26.txt"}).encode("utf-8")
        status, _, _ = self.local.handle("hohohold", "PUT", "/files/%s" % file_id, body, headers={})
        self.assertEqual(status, 200)

    def _drop_put_gateway(self):
        transport = self.local.transport("hohohold")
        state = {"dropped": False}

        def dropping(method, url, headers, body, timeout):
            if method == "PUT" and not state["dropped"]:
                state["dropped"] = True
                raise GatewayNetworkError("connection dropped before the gateway saw the write")
            return transport(method, url, headers, body, timeout)

        return GatewayClient(load_descriptor(), transport=dropping, allow_offline=True)

    @staticmethod
    def _entries(receipt, kind, action_id):
        return [e["data"] for e in receipt.entries
                if e["kind"] == kind and str((e.get("data") or {}).get("action_id")) == action_id]

    def test_first_apply_rename_sends_if_match_and_refuses_a_changed_source(self):
        # act-0003 is a rename only (no parent change): Box honours If-Match here.
        approve_action(self.receipt, "act-0003", now=NOW, note="ok")
        self._touch_file("file_103", {"name": "holiday party invite 2.txt"})
        before = len(self.local.calls)
        results = apply_approved(self.receipt, self.client, self.clause, now=NOW)
        self.assertEqual([r["status"] for r in results], ["refused"])
        self.assertEqual(results[0]["code"], "STALE_SOURCE_REVISION")
        new_calls = self.local.calls[before:]
        self.assertEqual([c["method"] for c in new_calls], ["PUT"])  # a conditional rename needs no pre-read
        self.assertEqual(new_calls[-1]["status"], 412)
        self.assertEqual(new_calls[-1]["if_match"], "1")
        files = {f["id"]: f for f in self.local.snapshot()["files"]}
        self.assertEqual(files["file_103"]["name"], "holiday party invite 2.txt")
        doc = self.receipt.to_dict()
        self.assertEqual(doc["summary"]["writes_executed"], 0)
        self.assertEqual(doc["summary"]["awaiting_apply"], 0)
        self.assertTrue(verify_document(doc, clause_sha256=self.clause.digest).ok)
        calls = [e["data"] for e in self.receipt.entries if e["kind"] == "GATEWAY_CALL"
                 and e["data"].get("purpose") == "approved:act-0003"]
        self.assertEqual(calls[-1]["status"], 412)
        self.assertEqual(calls[-1]["if_match"], "1")
        self.assertEqual(calls[-1]["stale_guard"], "conditional_if_match")
        started = self._entries(self.receipt, "APPLY_STARTED", "act-0003")[-1]
        self.assertEqual(started["stale_guard"], "conditional_if_match")
        self.assertNotIn("pre_read", started)
        # repeating apply does not resend or duplicate the refusal
        before_entries = len(self.receipt.entries)
        again = apply_approved(self.receipt, self.client, self.clause, now=NOW)
        self.assertEqual(again[0]["code"], "STALE_SOURCE_REVISION")
        self.assertEqual(len(self.receipt.entries), before_entries)
        # a fresh Morning Delivery proposes a new action bound to the new revision
        delivery = run_morning_delivery(gateway=self.client, clause=self.clause, receipt=self.receipt, now=NOW,
                                        inbox_folder_id=self.clause.inbox_folder_id)
        new_action = [a for a in delivery["held"] if a["context"].get("file_id") == "file_103"][0]
        self.assertEqual(new_action["action_id"], "act-0005")
        self.assertEqual(new_action["expected_source_revision"], "2")
        self.assertEqual(new_action["stale_guard"], "conditional_if_match")
        self.assertNotEqual(new_action["digest"], held_actions(self.receipt)["act-0003"]["digest"])
        approve_action(self.receipt, "act-0005", now=NOW, note="ok")
        results = apply_approved(self.receipt, self.client, self.clause, now=NOW)
        executed = [r for r in results if r["action_id"] == "act-0005"]
        self.assertEqual([r["status"] for r in executed], ["executed"])
        files = {f["id"]: f for f in self.local.snapshot()["files"]}
        self.assertEqual(files["file_103"]["name"], new_action["body"]["name"])
        self.assertEqual(files["file_103"]["parent"], "fld_inbox")
        self.assertTrue(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok)

    def test_pure_rename_apply_is_conditional_and_sends_no_pre_read(self):
        approve_action(self.receipt, "act-0003", now=NOW, note="ok")
        before = len(self.local.calls)
        results = apply_approved(self.receipt, self.client, self.clause, now=NOW)
        self.assertEqual([r["status"] for r in results], ["executed"])
        new_calls = self.local.calls[before:]
        self.assertEqual([(c["method"], c["path"]) for c in new_calls], [("PUT", "/files/file_103")])
        self.assertEqual(new_calls[0]["if_match"], "1")
        started = self._entries(self.receipt, "APPLY_STARTED", "act-0003")[-1]
        self.assertEqual(started["stale_guard"], "conditional_if_match")
        self.assertNotIn("pre_read", started)
        call = [e["data"] for e in self.receipt.entries if e["kind"] == "GATEWAY_CALL"
                and e["data"].get("purpose") == "approved:act-0003"][-1]
        self.assertEqual(call["if_match"], "1")
        self.assertEqual(call["stale_guard"], "conditional_if_match")
        executed = self._entries(self.receipt, "ACTION_EXECUTED", "act-0003")[-1]
        self.assertEqual(executed["stale_guard"], "conditional_if_match")
        self.assertTrue(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok)

    def test_move_apply_pre_reads_the_file_and_refuses_a_changed_source(self):
        # act-0001 is a move (contract -> Legal): no atomic If-Match, a best-effort pre-read.
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        self._touch_file()  # someone edits file_102 after the proposal
        before = len(self.local.calls)
        results = apply_approved(self.receipt, self.client, self.clause, now=NOW)
        self.assertEqual([r["status"] for r in results], ["refused"])
        self.assertEqual(results[0]["code"], "STALE_SOURCE_REVISION")
        new_calls = self.local.calls[before:]
        self.assertEqual([(c["method"], c["path"]) for c in new_calls], [("GET", "/files/file_102")])
        pre = [e["data"] for e in self.receipt.entries if e["kind"] == "GATEWAY_CALL"
               and e["data"].get("purpose") == "recheck_pre_move:act-0001"]
        self.assertEqual(len(pre), 1)
        self.assertNotIn("if_match", pre[0])
        self.assertEqual(self._entries(self.receipt, "APPLY_STARTED", "act-0001"), [])
        files = {f["id"]: f for f in self.local.snapshot()["files"]}
        self.assertEqual(files["file_102"]["parent"], "fld_inbox")
        self.assertEqual(files["file_102"]["name"], "contract renewal note 2026-12-26.txt")
        self.assertTrue(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok)

    def test_move_apply_records_none_provider_limit_and_sends_no_if_match(self):
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        before = len(self.local.calls)
        results = apply_approved(self.receipt, self.client, self.clause, now=NOW)
        self.assertEqual([r["status"] for r in results], ["executed"])
        new_calls = self.local.calls[before:]
        self.assertEqual([(c["method"], c["path"]) for c in new_calls],
                         [("GET", "/files/file_102"), ("PUT", "/files/file_102")])
        self.assertIsNone(new_calls[1].get("if_match"))  # Box ignores If-Match for a move
        started = self._entries(self.receipt, "APPLY_STARTED", "act-0001")[-1]
        self.assertEqual(started["stale_guard"], "none_provider_limit")
        self.assertEqual(started["pre_read"], "unchanged")
        put = [e["data"] for e in self.receipt.entries if e["kind"] == "GATEWAY_CALL"
               and e["data"].get("purpose") == "approved:act-0001"][-1]
        self.assertNotIn("if_match", put)
        self.assertEqual(put["stale_guard"], "none_provider_limit")
        executed = self._entries(self.receipt, "ACTION_EXECUTED", "act-0001")[-1]
        self.assertEqual(executed["stale_guard"], "none_provider_limit")
        self.assertEqual(results[0]["stale_guard"], "none_provider_limit")
        self.assertTrue(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok)

    def test_move_already_in_desired_state_before_first_apply_sends_no_put(self):
        # A move was approved from a proposal, but an external Box change already put the
        # file at the approved name and parent before the first apply.  The pre-move
        # re-read sees the desired state and closes the action from the recheck with NO
        # PUT sent (no second mutation for the one-time yes).
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        held = held_actions(self.receipt)["act-0001"]
        self._touch_file("file_102", held["body"])  # external Box edit to the desired name/parent
        writes_before = len([c for c in self.local.calls if c["write"]])
        before = len(self.local.calls)
        results = apply_approved(self.receipt, self.client, self.clause, now=NOW)
        self.assertEqual([r["status"] for r in results], ["executed"])
        self.assertTrue(results[0].get("resolved_by_recheck"))
        new_calls = self.local.calls[before:]
        self.assertEqual([(c["method"], c["path"]) for c in new_calls], [("GET", "/files/file_102")])
        self.assertEqual(len([c for c in self.local.calls if c["write"]]), writes_before)
        self.assertEqual([e["data"] for e in self.receipt.entries if e["kind"] == "GATEWAY_CALL"
                          and e["data"].get("purpose") == "approved:act-0001"], [])
        started = self._entries(self.receipt, "APPLY_STARTED", "act-0001")[-1]
        self.assertEqual(started["pre_read"], "already_in_state")
        self.assertEqual(started["stale_guard"], "none_provider_limit")
        executed = self._entries(self.receipt, "ACTION_EXECUTED", "act-0001")[-1]
        self.assertTrue(executed["resolved_by_recheck"])
        self.assertEqual(executed["observed_revision"], "2")
        self.assertEqual(executed["stale_guard"], "none_provider_limit")
        files = {f["id"]: f for f in self.local.snapshot()["files"]}
        self.assertEqual(files["file_102"]["name"], held["body"]["name"])
        self.assertEqual(files["file_102"]["parent"], held["body"]["parent"]["id"])
        doc = self.receipt.to_dict()
        self.assertEqual(doc["summary"]["writes_executed"], 0)
        self.assertEqual(doc["summary"]["actions_executed"], 1)
        self.assertEqual(doc["summary"]["awaiting_apply"], 0)
        result = verify_document(doc, clause_sha256=self.clause.digest)
        self.assertTrue(result.ok, result.problems)
        # a second apply does nothing and the one-time yes is not spent again
        self.assertEqual(apply_approved(self.receipt, self.client, self.clause, now=NOW), [])
        self.assertEqual(len([c for c in self.local.calls if c["write"]]), writes_before)

    def test_move_has_no_atomic_guard_when_the_file_changes_between_recheck_and_move(self):
        # A change after the pre-read and before the move is not caught (TOCTOU): Box
        # moves the latest item — the documented provider limitation.
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        transport = self.local.transport("hohohold")
        state = {"changed": False}

        def racing(method, url, headers, body, timeout):
            if method == "PUT" and url.endswith("/files/file_102") and not state["changed"]:
                state["changed"] = True
                # someone else edits the file after the pre-read, before the move lands
                self.local.handle("hohohold", "PUT", "/files/file_102",
                                  json.dumps({"name": "edited after the pre-read.txt"}).encode("utf-8"),
                                  headers={})
            return transport(method, url, headers, body, timeout)

        racer = GatewayClient(load_descriptor(), transport=racing, allow_offline=True)
        results = apply_approved(self.receipt, racer, self.clause, now=NOW)
        self.assertEqual([r["status"] for r in results], ["executed"])
        put = [e["data"] for e in self.receipt.entries if e["kind"] == "GATEWAY_CALL"
               and e["data"].get("purpose") == "approved:act-0001"][-1]
        self.assertEqual(put["status"], 200)
        self.assertNotIn("if_match", put)
        self.assertEqual(put["stale_guard"], "none_provider_limit")
        files = {f["id"]: f for f in self.local.snapshot()["files"]}
        # the latest item was moved to the approved destination; no stale refusal was possible
        self.assertEqual(files["file_102"]["parent"], "fld_legal")
        self.assertEqual(files["file_102"]["name"], "2026-12-26_contract-renewal-note.txt")
        self.assertEqual(self._entries(self.receipt, "ACTION_EXECUTION_REFUSED", "act-0001"), [])
        self.assertTrue(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok)

    def test_move_pre_read_failures_refuse_fail_closed_without_any_put(self):
        # A move is sent only when the pre-move re-read succeeds and the etag matches.
        # clause_denied / HTTP 500 / unavailable / malformed each REFUSE the move:
        # PRE_MOVE_RECHECK_DENIED or PRE_MOVE_RECHECK_FAILED, pre_read label recorded,
        # zero PUT calls, no APPLY_STARTED, and the approved action stays awaiting apply.
        manifest = json.loads(json.dumps(self.clause.manifest))
        manifest["rules"] = [r for r in manifest["rules"] if r["id"] != "C-08"]
        no_c08 = Clause.from_dict(manifest)

        def start(*, clause=None):
            local, client, box, full_clause, receipt = prepared()
            approve_action(receipt, "act-0001", now=NOW, note="ok")
            return local, client, full_clause, receipt, (clause or full_clause)

        def wrap(local, handler):
            base = local.transport("hohohold")

            def transport(method, url, headers, body, timeout):
                replaced = handler(method, url, headers, body)
                if replaced is not None:
                    return replaced
                return base(method, url, headers, body, timeout)

            return GatewayClient(load_descriptor(), transport=transport, allow_offline=True)

        def unavailable(method, url, headers, body):
            if method == "GET" and url.endswith("/files/file_102"):
                raise GatewayNetworkError("connection dropped during the pre-move re-read")
            return None

        def http_500(method, url, headers, body):
            if method == "GET" and url.endswith("/files/file_102"):
                return 500, {"Content-Type": "application/json"}, b'{"error": "boom"}'
            return None

        def malformed_object(method, url, headers, body):
            if method == "GET" and url.endswith("/files/file_102"):
                return 200, {"Content-Type": "application/json"}, b"{not json"
            return None

        def malformed_list(method, url, headers, body):
            if method == "GET" and url.endswith("/files/file_102"):
                return 200, {"Content-Type": "application/json"}, b"[]"
            return None

        cases = [
            ("clause_denied", "PRE_MOVE_RECHECK_DENIED", None, no_c08, 0),
            ("failed_http_500", "PRE_MOVE_RECHECK_FAILED", http_500, None, 1),
            ("unavailable", "PRE_MOVE_RECHECK_FAILED", unavailable, None, 0),
            ("malformed", "PRE_MOVE_RECHECK_FAILED", malformed_object, None, 1),
            ("malformed", "PRE_MOVE_RECHECK_FAILED", malformed_list, None, 1),
        ]
        for label, code, handler, clause, expected_rechecks in cases:
            with self.subTest(pre_read=label, handler=getattr(handler, "__name__", "clause")):
                local, client, full_clause, receipt, used_clause = start(clause=clause)
                gateway = wrap(local, handler) if handler is not None else client
                before = len(local.calls)
                results = apply_approved(receipt, gateway, used_clause, now=NOW)
                self.assertEqual(results, [{"action_id": "act-0001", "status": "refused",
                                            "code": code, "pre_read": label}])
                new_calls = local.calls[before:]
                self.assertEqual([c for c in new_calls if c["write"] or c["method"] == "PUT"], [])
                rechecks = [e["data"] for e in receipt.entries if e["kind"] == "GATEWAY_CALL"
                            and e["data"].get("purpose") == "recheck_pre_move:act-0001"]
                self.assertEqual(len(rechecks), expected_rechecks)
                self.assertTrue(all(c["method"] == "GET" for c in rechecks))
                self.assertEqual(self._entries(receipt, "APPLY_STARTED", "act-0001"), [])
                refused = self._entries(receipt, "ACTION_EXECUTION_REFUSED", "act-0001")
                self.assertEqual(len(refused), 1)
                self.assertEqual(refused[0]["code"], code)
                self.assertEqual(refused[0]["pre_read"], label)
                files = {f["id"]: f for f in local.snapshot()["files"]}
                self.assertEqual(files["file_102"]["parent"], "fld_inbox")
                self.assertEqual(files["file_102"]["name"], "contract renewal note 2026-12-26.txt")
                doc = receipt.to_dict()
                self.assertEqual(doc["summary"]["writes_executed"], 0)
                self.assertEqual(doc["summary"]["awaiting_apply"], 1)
                self.assertEqual(doc["summary"]["pending_approval"], 3)
                self.assertTrue(verify_document(doc, clause_sha256=full_clause.digest).ok)
                # Repeating apply with the same failure does not duplicate the refusal.
                again = apply_approved(receipt, gateway, used_clause, now=NOW)
                self.assertEqual(again[0]["code"], code)
                self.assertEqual(len(self._entries(receipt, "ACTION_EXECUTION_REFUSED", "act-0001")), 1)
                # Once the re-read can be completed, the same yes applies the move with one PUT.
                recovered = apply_approved(receipt, client, full_clause, now=NOW)
                self.assertEqual([r["status"] for r in recovered], ["executed"])
                puts = [c for c in local.calls if c["method"] == "PUT"]
                self.assertEqual(len(puts), 1)
                self.assertIsNone(puts[0].get("if_match"))
                self.assertEqual({f["id"]: f for f in local.snapshot()["files"]}["file_102"]["parent"],
                                 "fld_legal")
                self.assertTrue(verify_document(receipt.to_dict(), clause_sha256=full_clause.digest).ok)

    def test_move_pre_read_failure_then_recovery_executes_only_after_a_good_recheck(self):
        # The same approved move: first apply fails the pre-read (HTTP 503, no PUT),
        # then a healthy apply re-reads, sees the expected etag (unchanged) and sends exactly one PUT.
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        base = self.local.transport("hohohold")

        def failing(method, url, headers, body, timeout):
            if method == "GET" and url.endswith("/files/file_102"):
                return 503, {"Content-Type": "application/json"}, b'{"error": "busy"}'
            return base(method, url, headers, body, timeout)

        flaky = GatewayClient(load_descriptor(), transport=failing, allow_offline=True)
        first = apply_approved(self.receipt, flaky, self.clause, now=NOW)
        self.assertEqual(first[0]["code"], "PRE_MOVE_RECHECK_FAILED")
        self.assertEqual(first[0]["pre_read"], "failed_http_503")
        self.assertEqual([c for c in self.local.calls if c["write"]], [])
        second = apply_approved(self.receipt, self.client, self.clause, now=NOW)
        self.assertEqual([r["status"] for r in second], ["executed"])
        calls = [(c["method"], c["path"]) for c in self.local.calls]
        self.assertEqual(calls[-2:], [("GET", "/files/file_102"), ("PUT", "/files/file_102")])
        started = self._entries(self.receipt, "APPLY_STARTED", "act-0001")[-1]
        self.assertEqual(started["pre_read"], "unchanged")
        self.assertTrue(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok)

    def test_retry_rechecks_and_resends_only_when_the_source_is_unchanged(self):
        # act-0001 is a move: the retry recheck reads the file, then the move is resent
        # without If-Match (none_provider_limit)
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        results = apply_approved(self.receipt, self._drop_put_gateway(), self.clause, now=NOW)
        self.assertEqual([r["status"] for r in results], ["outcome_unknown"])
        self.assertEqual([c for c in self.local.calls if c["write"]], [])
        results = apply_approved(self.receipt, self.client, self.clause, now=NOW, retry_unknown=True)
        self.assertEqual([r["status"] for r in results], ["executed"])
        self.assertFalse(results[0].get("resolved_by_recheck"))
        writes = [c for c in self.local.calls if c["write"]]
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0]["status"], 200)
        self.assertIsNone(writes[0].get("if_match"))
        kinds = [e["kind"] for e in self.receipt.entries]
        self.assertEqual(kinds.count("ACTION_EXECUTED"), 1)
        rechecks = [e for e in self.receipt.entries if e["kind"] == "GATEWAY_CALL"
                    and str(e["data"].get("purpose", "")).startswith("recheck_revision:")]
        self.assertEqual(len(rechecks), 1)
        self.assertEqual(rechecks[0]["data"]["method"], "GET")
        self.assertEqual(rechecks[0]["data"]["path"], "/files/file_102")
        pres = [e for e in self.receipt.entries if e["kind"] == "GATEWAY_CALL"
                and str(e["data"].get("purpose", "")).startswith("recheck_pre_move:")]
        self.assertEqual(len(pres), 1)  # the first attempt pre-read once, before APPLY_STARTED
        resend_started = self._entries(self.receipt, "APPLY_STARTED", "act-0001")[-1]
        self.assertEqual(resend_started["pre_read"], "recheck_revision")
        self.assertEqual(resend_started["stale_guard"], "none_provider_limit")
        self.assertTrue(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok)

    def test_retry_of_a_rename_rechecks_and_resends_with_if_match(self):
        approve_action(self.receipt, "act-0003", now=NOW, note="ok")
        results = apply_approved(self.receipt, self._drop_put_gateway(), self.clause, now=NOW)
        self.assertEqual([r["status"] for r in results], ["outcome_unknown"])
        results = apply_approved(self.receipt, self.client, self.clause, now=NOW, retry_unknown=True)
        self.assertEqual([r["status"] for r in results], ["executed"])
        writes = [c for c in self.local.calls if c["write"]]
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0]["if_match"], "1")
        resend_started = self._entries(self.receipt, "APPLY_STARTED", "act-0003")[-1]
        self.assertEqual(resend_started["stale_guard"], "conditional_if_match")
        self.assertTrue(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok)

    def test_retry_refuses_when_the_file_changed_after_the_lost_response(self):
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        results = apply_approved(self.receipt, self._drop_put_gateway(), self.clause, now=NOW)
        self.assertEqual([r["status"] for r in results], ["outcome_unknown"])
        self._touch_file()  # someone edits the file before the operator retries
        results = apply_approved(self.receipt, self.client, self.clause, now=NOW, retry_unknown=True)
        self.assertEqual([r["status"] for r in results], ["refused"])
        self.assertEqual(results[0]["code"], "STALE_SOURCE_REVISION")
        self.assertEqual(len([c for c in self.local.calls if c["method"] == "PUT"]), 1)  # only the manual edit
        files = {f["id"]: f for f in self.local.snapshot()["files"]}
        self.assertEqual(files["file_102"]["name"], "contract renewal note 2026-12-26.txt")
        self.assertEqual(files["file_102"]["parent"], "fld_inbox")
        self.assertEqual(self.receipt.to_dict()["summary"]["awaiting_apply"], 0)
        self.assertTrue(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok)

    def _receipt_without_revision(self, revision=None):
        body = {"name": "2026-12-26_contract-renewal-note.txt", "parent": {"id": "fld_legal"}}
        context = {"folder_id": "fld_legal", "file_id": "file_102", "source_folder_id": "fld_inbox",
                   "origin": "agent"}
        digest = digest_of({"kind": "tidy_file", "method": "PUT", "path": "/files/file_102",
                            "body": body, "context": context, "expected_source_revision": revision})
        payload = {"action_id": "act-0001", "kind": "tidy_file", "title": "Rename and file",
                   "method": "PUT", "path": "/files/file_102", "body": body, "context": context,
                   "reason": "date 2026-12-26", "expected_source_revision": revision, "digest": digest}
        receipt = Receipt(self.clause.digest, created_at=NOW)
        receipt.append("ACTION_PROPOSED", dict(payload, clause_rule_id="C-03", clause_effect="hold"), ts=NOW)
        receipt.append("ACTION_HELD", dict(payload, rule_id="C-03", code="HELD_BY_RULE", reason="x"), ts=NOW)
        approve_action(receipt, "act-0001", now=NOW)
        return receipt

    def test_initial_apply_without_a_recorded_revision_is_refused_without_any_write(self):
        # A missing etag means the PUT cannot carry If-Match: fail closed before
        # APPLY_STARTED and send zero mutation calls, recording a refusal entry.
        for missing in (None, "", "   ", True):
            receipt = self._receipt_without_revision(revision=missing)
            before = len(self.local.calls)
            results = apply_approved(receipt, self.client, self.clause, now=NOW)
            self.assertEqual(results, [{"action_id": "act-0001", "status": "refused",
                                        "code": "SOURCE_REVISION_UNKNOWN"}], missing)
            self.assertEqual([c for c in self.local.calls[before:] if c["write"]], [], missing)
            kinds = [e["kind"] for e in receipt.entries]
            self.assertNotIn("APPLY_STARTED", kinds, missing)
            self.assertEqual(kinds.count("ACTION_EXECUTION_REFUSED"), 1, missing)
            refusal = [e for e in receipt.entries if e["kind"] == "ACTION_EXECUTION_REFUSED"][0]["data"]
            self.assertEqual(refusal["code"], "SOURCE_REVISION_UNKNOWN", missing)
            self.assertEqual(receipt.to_dict()["summary"]["writes_executed"], 0, missing)
            self.assertTrue(verify_document(receipt.to_dict(), clause_sha256=self.clause.digest).ok, missing)
            # a repeated apply, even with retry_unknown, sends nothing and adds nothing
            count = len(receipt.entries)
            again = apply_approved(receipt, self.client, self.clause, now=NOW, retry_unknown=True)
            self.assertEqual(again[0]["code"], "SOURCE_REVISION_UNKNOWN", missing)
            self.assertEqual(len(receipt.entries), count, missing)
            self.assertEqual([c for c in self.local.calls[before:] if c["write"]], [], missing)

    def test_retry_without_a_recorded_revision_is_refused(self):
        receipt = self._receipt_without_revision()
        token = [e["data"]["token_id"] for e in receipt.entries if e["kind"] == "ACTION_APPROVED"][0]
        payload = held_actions(receipt)["act-0001"]
        # Legacy/crafted state: an attempt is open but no revision was recorded.
        receipt.append("APPLY_STARTED", {"action_id": "act-0001", "digest": payload["digest"], "token_id": token,
                                         "method": "PUT", "path": payload["path"],
                                         "expected_source_revision": None,
                                         "request_sha256": digest_of(payload["body"])}, ts=NOW)
        receipt.append("OUTCOME_UNKNOWN", {"action_id": "act-0001", "digest": payload["digest"], "token_id": token,
                                           "method": "PUT", "path": payload["path"],
                                           "code": "OUTCOME_UNKNOWN"}, ts=NOW)
        results = apply_approved(receipt, self.client, self.clause, now=NOW, retry_unknown=True)
        self.assertEqual([r["status"] for r in results], ["refused"])
        self.assertEqual(results[0]["code"], "SOURCE_REVISION_UNKNOWN")
        self.assertEqual([c for c in self.local.calls if c["write"]], [])
        self.assertEqual([c for c in self.local.calls if c["method"] == "GET"][-1]["path"], "/files/file_102")
        self.assertTrue(verify_document(receipt.to_dict(), clause_sha256=self.clause.digest).ok)

    def test_verifier_flags_a_resolved_execution_without_an_open_attempt(self):
        approve_action(self.receipt, "act-0001", now=NOW)
        payload = held_actions(self.receipt)["act-0001"]
        token = [e["data"]["token_id"] for e in self.receipt.entries if e["kind"] == "ACTION_APPROVED"][0]
        self.receipt.append("ACTION_EXECUTED", {"action_id": "act-0001", "digest": payload["digest"],
                                                 "token_id": token, "http_status": 200, "auto": False,
                                                 "resolved_by_recheck": True}, ts=NOW)
        codes = verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).codes()
        self.assertIn("RESOLVED_EXECUTION_INVALID", codes)


class ApproverIdentityTests(unittest.TestCase):
    def setUp(self):
        self.local, self.client, self.box, self.clause, self.receipt = prepared()

    def test_approve_records_who_when_action_and_expiry(self):
        approve_action(self.receipt, "act-0001", now=NOW, note="ok", approver="Junseong Park",
                       approver_source="flag", channel="sprite-shell")
        entry = [e for e in self.receipt.entries if e["kind"] == "ACTION_APPROVED"][-1]
        data = entry["data"]
        self.assertEqual(data["approver"], "Junseong Park")
        self.assertEqual(data["approver_source"], "flag")
        self.assertEqual(data["channel"], "sprite-shell")
        self.assertEqual(data["result"], "approved")
        self.assertEqual(data["action_id"], "act-0001")
        self.assertEqual(data["expires_at"], "2026-12-28T08:00:00+09:00")
        self.assertEqual(entry["ts"], NOW)
        self.assertTrue(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok)

    def test_decline_records_who_and_result(self):
        decline_action(self.receipt, "act-0003", now=NOW, note="no", approver="operator-a",
                       approver_source="env", channel="sprite-shell")
        data = [e for e in self.receipt.entries if e["kind"] == "ACTION_DECLINED"][-1]["data"]
        self.assertEqual(data["approver"], "operator-a")
        self.assertEqual(data["approver_source"], "env")
        self.assertEqual(data["result"], "declined")
        self.assertEqual(data["action_id"], "act-0003")
        self.assertTrue(verify_document(self.receipt.to_dict(), clause_sha256=self.clause.digest).ok)

    def test_verifier_flags_an_approval_without_approver_or_valid_expiry(self):
        approve_action(self.receipt, "act-0001", now=NOW)
        doc = self.receipt.to_dict()
        for entry in doc["entries"]:
            if entry["kind"] == "ACTION_APPROVED":
                entry["data"].pop("approver")
                entry["data"]["result"] = "maybe"
                entry["data"]["expires_at"] = "2026-12-27T07:00:00+09:00"
        codes = verify_document(_rechain(doc), clause_sha256=self.clause.digest).codes()
        self.assertIn("APPROVAL_APPROVER_MISSING", codes)
        self.assertIn("APPROVAL_RESULT_INVALID", codes)
        self.assertIn("APPROVAL_EXPIRY_INVALID", codes)

    def test_verifier_flags_a_decline_without_an_approver(self):
        decline_action(self.receipt, "act-0003", now=NOW)
        doc = self.receipt.to_dict()
        for entry in doc["entries"]:
            if entry["kind"] == "ACTION_DECLINED":
                entry["data"].pop("approver")
                entry["data"].pop("result")
        codes = verify_document(_rechain(doc), clause_sha256=self.clause.digest).codes()
        self.assertIn("DECLINE_APPROVER_MISSING", codes)
        self.assertIn("DECLINE_RESULT_INVALID", codes)

    def test_resolve_approver_precedence(self):
        from hohohold.cli import resolve_approver
        self.assertEqual(resolve_approver("Junseong Park", env={"HOHOHOLD_APPROVER": "env-user"}),
                         ("Junseong Park", "flag"))
        self.assertEqual(resolve_approver(None, env={"HOHOHOLD_APPROVER": "env-user"}), ("env-user", "env"))
        label, source = resolve_approver(None, env={})
        self.assertTrue(label)
        self.assertIn(source, ("os-user", "default"))


if __name__ == "__main__":
    unittest.main()
