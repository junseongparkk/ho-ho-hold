import copy
import json
import pathlib
import tempfile
import unittest

from hohohold.agent import run_morning_delivery
from hohohold.approvals import approve_action, apply_approved, decline_action
from hohohold.clause import Clause
from hohohold.receipt import (
    DEFAULT_DEMO_SEAL_KEY,
    GENESIS,
    SCHEMA,
    Receipt,
    ReceiptError,
    derive_summary,
    entry_hash,
    make_token_id,
    seal_key_id,
    verify_document,
)
from hohohold.util import digest_of
from tests.support import NOW, load_clause, make_world


def rechain(doc):
    out = copy.deepcopy(doc)
    head = GENESIS
    for index, entry in enumerate(out["entries"], start=1):
        entry["seq"] = index
        entry["prev"] = head
        entry["hash"] = entry_hash(index, entry["ts"], entry["kind"], entry["data"], head)
        head = entry["hash"]
    out["summary"] = derive_summary(out["entries"])
    return out


def held_payload(action_id="act-0001", file_id="file_101", digest=None, revision="1"):
    body = {"name": "2026-12-21_receipt-flight-to-dubai.txt", "parent": {"id": "fld_receipts"}}
    context = {"folder_id": "fld_receipts", "file_id": file_id, "source_folder_id": "fld_inbox", "origin": "agent"}
    digest = digest or digest_of({"kind": "tidy_file", "method": "PUT", "path": "/files/%s" % file_id,
                                  "body": body, "context": context, "expected_source_revision": revision})
    return {
        "action_id": action_id, "kind": "tidy_file", "title": "Rename and file",
        "method": "PUT", "path": "/files/%s" % file_id,
        "body": body,
        "context": context,
        "reason": "date 2026-12-21", "expected_source_revision": revision, "digest": digest,
    }


def make_run_receipt():
    clause = load_clause()
    receipt = Receipt(clause.digest, created_at=NOW)
    receipt.append("RUN_STARTED", {"mode": "guarded"}, ts=NOW)
    receipt.append("GATEWAY_CALL", {"call": 1, "method": "GET", "path": "/folders/fld_inbox/items", "status": 200,
                                    "purpose": "list_folder", "clause_rule_id": "C-01", "clause_effect": "allow",
                                    "clause_code": "ALLOWED_BY_RULE", "action_id": None, "approval_token_id": None}, ts=NOW)
    payload = held_payload()
    receipt.append("ACTION_PROPOSED", dict(payload, clause_rule_id="C-03", clause_effect="hold"), ts=NOW)
    receipt.append("ACTION_HELD", dict(payload, rule_id="C-03", code="HELD_BY_RULE", reason="needs your one-time yes"), ts=NOW)
    receipt.append("RUN_SUMMARY", {"note": "snapshot", "summary": derive_summary(receipt.entries)}, ts=NOW)
    return receipt


class ReceiptChainTests(unittest.TestCase):
    def test_fresh_receipt_verifies(self):
        receipt = make_run_receipt()
        doc = receipt.to_dict()
        self.assertEqual(doc["schema"], SCHEMA)
        result = verify_document(doc, clause_sha256=load_clause().digest)
        self.assertTrue(result.ok, result.problems)
        self.assertEqual(result.entry_count, 5)
        self.assertEqual(result.codes(), [])

    def test_append_links_hashes(self):
        receipt = make_run_receipt()
        self.assertEqual(receipt.entries[0]["prev"], GENESIS)
        for prev, cur in zip(receipt.entries, receipt.entries[1:]):
            self.assertEqual(cur["prev"], prev["hash"])

    def test_summary_counts(self):
        summary = make_run_receipt().to_dict()["summary"]
        self.assertEqual(summary["folder_listings"], 1)
        self.assertEqual(summary["actions_held"], 1)
        self.assertEqual(summary["pending_approval"], 1)

    def test_unknown_kind_rejected_on_append(self):
        with self.assertRaises(ReceiptError):
            make_run_receipt().append("NOT_A_KIND", {})

    def test_non_dict_data_rejected(self):
        with self.assertRaises(ReceiptError):
            make_run_receipt().append("RUN_STARTED", "nope")

    def test_receipt_rejects_bad_clause_digest(self):
        with self.assertRaises(ReceiptError):
            Receipt("short", NOW)

    def test_roundtrip_save_load(self):
        receipt = make_run_receipt()
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "r.json"
            receipt.save(path)
            again = Receipt.load(path)
            self.assertEqual(again.to_dict(), receipt.to_dict())

    def test_from_dict_detects_summary_mismatch(self):
        doc = make_run_receipt().to_dict()
        doc["summary"]["actions_held"] = 99
        with self.assertRaises(ReceiptError):
            Receipt.from_dict(doc)

    def test_from_dict_rejects_other_schema(self):
        with self.assertRaises(ReceiptError):
            Receipt.from_dict({"schema": "other/1"})

    def test_from_dict_rejects_tampered_chain(self):
        doc = make_run_receipt().to_dict()
        doc["entries"][2]["data"]["title"] = "changed"
        with self.assertRaises(ReceiptError):
            Receipt.from_dict(doc)

    def test_load_rejects_tampered_file(self):
        receipt = make_run_receipt()
        doc = receipt.to_dict()
        doc["entries"][1]["data"]["purpose"] = "something else"
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "bad.json"
            path.write_text(json.dumps(doc), encoding="utf-8")
            with self.assertRaises(ReceiptError):
                Receipt.load(path)


class TamperTests(unittest.TestCase):
    def setUp(self):
        self.doc = make_run_receipt().to_dict()
        self.clause_sha = load_clause().digest

    def test_edited_entry_detected(self):
        doc = copy.deepcopy(self.doc)
        doc["entries"][2]["data"]["title"] = "something else"
        result = verify_document(doc, clause_sha256=self.clause_sha)
        self.assertFalse(result.ok)
        self.assertIn("ENTRY_HASH_MISMATCH", result.codes())

    def test_edited_entry_even_after_rechain_without_seal_is_consistent(self):
        doc = copy.deepcopy(self.doc)
        doc["entries"][2]["data"]["title"] = "something else"
        rechained = rechain(doc)
        self.assertTrue(verify_document(rechained, clause_sha256=self.clause_sha).ok)

    def test_reordered_entries_detected(self):
        doc = copy.deepcopy(self.doc)
        doc["entries"][2], doc["entries"][3] = doc["entries"][3], doc["entries"][2]
        result = verify_document(doc, clause_sha256=self.clause_sha)
        self.assertFalse(result.ok)
        self.assertIn("SEQ_GAP", result.codes())
        self.assertIn("PREV_LINK_BROKEN", result.codes())

    def test_deleted_entry_detected(self):
        doc = copy.deepcopy(self.doc)
        del doc["entries"][1]
        result = verify_document(doc, clause_sha256=self.clause_sha)
        self.assertFalse(result.ok)
        self.assertIn("SEQ_GAP", result.codes())

    def test_truncated_tail_with_summary_edit_detected(self):
        doc = copy.deepcopy(self.doc)
        doc["entries"] = [e for e in doc["entries"] if e["kind"] != "ACTION_HELD"]
        doc["entries"] = doc["entries"][:-1]
        result = verify_document(doc, clause_sha256=self.clause_sha)
        self.assertFalse(result.ok)
        self.assertIn("SUMMARY_MISMATCH", result.codes())

    def test_summary_mismatch_detected(self):
        doc = copy.deepcopy(self.doc)
        doc["summary"]["files_read"] = 99
        result = verify_document(doc, clause_sha256=self.clause_sha)
        self.assertIn("SUMMARY_MISMATCH", result.codes())

    def test_clause_digest_mismatch_detected(self):
        result = verify_document(self.doc, clause_sha256="0" * 64)
        self.assertIn("CLAUSE_DIGEST_MISMATCH", result.codes())

    def test_wrong_schema_and_empty(self):
        self.assertIn("SCHEMA_INVALID", verify_document({"schema": "x"}).codes())
        self.assertIn("EMPTY_RECEIPT", verify_document({"schema": SCHEMA, "entries": []}).codes())
        self.assertIn("SCHEMA_INVALID", verify_document("nope").codes())

    def test_unknown_kind_and_bad_timestamp_detected(self):
        doc = copy.deepcopy(self.doc)
        doc["entries"][1]["kind"] = "MYSTERY"
        doc["entries"][1]["ts"] = "not-a-date"
        rechained = rechain(doc)
        codes = verify_document(rechained, clause_sha256=self.clause_sha).codes()
        self.assertIn("UNKNOWN_KIND", codes)
        self.assertIn("BAD_TIMESTAMP", codes)

    def test_non_dict_entry_detected(self):
        doc = copy.deepcopy(self.doc)
        doc["entries"][1] = "junk"
        result = verify_document(doc, clause_sha256=self.clause_sha)
        self.assertFalse(result.ok)
        self.assertIn("ENTRY_INVALID", result.codes())


class SealTests(unittest.TestCase):
    def setUp(self):
        self.doc = make_run_receipt().to_dict()
        self.clause_sha = load_clause().digest

    def test_seal_valid_with_key(self):
        receipt = make_run_receipt()
        receipt.seal_with(DEFAULT_DEMO_SEAL_KEY)
        doc = receipt.to_dict()
        result = verify_document(doc, clause_sha256=self.clause_sha, seal_key=DEFAULT_DEMO_SEAL_KEY)
        self.assertTrue(result.ok)
        self.assertTrue(result.seal_checked)
        self.assertEqual(doc["seal"]["key_id"], seal_key_id(DEFAULT_DEMO_SEAL_KEY))

    def test_seal_missing_key_flagged(self):
        receipt = make_run_receipt()
        receipt.seal_with("some-key")
        result = verify_document(receipt.to_dict(), clause_sha256=self.clause_sha)
        self.assertIn("SEAL_KEY_MISSING", result.codes())

    def test_seal_wrong_key_invalid(self):
        receipt = make_run_receipt()
        receipt.seal_with("some-key")
        result = verify_document(receipt.to_dict(), clause_sha256=self.clause_sha, seal_key="other-key")
        self.assertIn("SEAL_INVALID", result.codes())

    def test_rechained_forgery_fails_seal(self):
        receipt = make_run_receipt()
        receipt.seal_with(DEFAULT_DEMO_SEAL_KEY)
        doc = receipt.to_dict()
        doc["entries"][2]["data"]["title"] = "tampered"
        rechained = rechain(doc)
        result = verify_document(rechained, clause_sha256=self.clause_sha, seal_key=DEFAULT_DEMO_SEAL_KEY)
        self.assertEqual(result.codes(), ["SEAL_INVALID"])

    def test_require_seal_without_seal(self):
        result = verify_document(self.doc, clause_sha256=self.clause_sha, require_seal=True)
        self.assertIn("SEAL_MISSING", result.codes())

    def test_truncated_tail_detected_by_seal(self):
        receipt = make_run_receipt()
        receipt.seal_with(DEFAULT_DEMO_SEAL_KEY)
        doc = receipt.to_dict()
        doc["entries"] = doc["entries"][:-1]
        doc["summary"] = derive_summary(doc["entries"])
        result = verify_document(doc, clause_sha256=self.clause_sha, seal_key=DEFAULT_DEMO_SEAL_KEY)
        self.assertEqual(result.codes(), ["SEAL_INVALID"])

    def test_seal_with_empty_key_raises(self):
        with self.assertRaises(ReceiptError):
            make_run_receipt().seal_with("")


class AuthorityRuleTests(unittest.TestCase):
    def setUp(self):
        self.clause = load_clause()
        self.local, self.client, self.box = make_world()

    def _verified(self, receipt):
        return verify_document(receipt.to_dict(), clause_sha256=self.clause.digest)

    def test_full_approve_and_apply_verifies(self):
        receipt = make_run_receipt()
        approve_action(receipt, "act-0001", now=NOW, note="ok")
        results = apply_approved(receipt, self.client, self.clause, now=NOW)
        self.assertEqual([r["status"] for r in results], ["executed"])
        result = self._verified(receipt)
        self.assertTrue(result.ok, result.problems)
        summary = receipt.to_dict()["summary"]
        self.assertEqual(summary["writes_executed"], 1)
        self.assertEqual(summary["actions_executed"], 1)
        self.assertEqual(summary["awaiting_apply"], 0)

    def test_write_without_authority_detected(self):
        receipt = make_run_receipt()
        receipt.append("GATEWAY_CALL", {"call": 2, "method": "PUT", "path": "/files/file_101", "status": 200,
                                        "purpose": "sneaky", "clause_rule_id": "C-03", "clause_effect": "hold",
                                        "clause_code": "HELD_BY_RULE", "action_id": "act-0001",
                                        "approval_token_id": None}, ts=NOW)
        self.assertIn("WRITE_WITHOUT_AUTHORITY", self._verified(receipt).codes())

    def test_auto_allowed_write_needs_no_token(self):
        receipt = make_run_receipt()
        receipt.append("GATEWAY_CALL", {"call": 2, "method": "POST", "path": "/folders", "status": 201,
                                        "purpose": "auto:act-0001", "clause_rule_id": "C-04",
                                        "clause_effect": "allow", "clause_code": "ALLOWED_BY_RULE",
                                        "action_id": "act-0001", "approval_token_id": None}, ts=NOW)
        self.assertTrue(self._verified(receipt).ok)

    def test_allowed_write_without_rule_id_flagged(self):
        receipt = make_run_receipt()
        receipt.append("GATEWAY_CALL", {"call": 2, "method": "POST", "path": "/folders", "status": 201,
                                        "purpose": "auto:act-0001", "clause_rule_id": None,
                                        "clause_effect": "allow", "clause_code": "ALLOWED_BY_RULE",
                                        "action_id": "act-0001", "approval_token_id": None}, ts=NOW)
        self.assertIn("WRITE_WITHOUT_AUTHORITY", self._verified(receipt).codes())

    def test_held_without_proposal_detected(self):
        receipt = make_run_receipt()
        payload = held_payload("act-0002", file_id="file_104")
        receipt.append("ACTION_HELD", dict(payload, rule_id="C-03", code="HELD_BY_RULE", reason="x"), ts=NOW)
        self.assertIn("HELD_WITHOUT_PROPOSAL", self._verified(receipt).codes())

    def test_held_digest_mismatch_against_proposal_detected(self):
        receipt = make_run_receipt()
        doc = receipt.to_dict()
        for entry in doc["entries"]:
            if entry["kind"] == "ACTION_HELD":
                entry["data"]["digest"] = "0" * 64
        rechained = rechain(doc)
        codes = verify_document(rechained, clause_sha256=self.clause.digest).codes()
        self.assertIn("HELD_DIGEST_MISMATCH", codes)

    def test_execution_without_approval_detected(self):
        receipt = make_run_receipt()
        payload = held_payload()
        receipt.append("ACTION_EXECUTED", {"action_id": "act-0001", "digest": payload["digest"],
                                           "token_id": "tok_x", "http_status": 200}, ts=NOW)
        self.assertIn("EXECUTION_WITHOUT_APPROVAL", self._verified(receipt).codes())

    def test_approval_without_hold_detected(self):
        receipt = make_run_receipt()
        receipt.append("ACTION_APPROVED", {"action_id": "act-9999", "digest": "x", "token_id": "tok_x"}, ts=NOW)
        self.assertIn("APPROVAL_WITHOUT_HOLD", self._verified(receipt).codes())

    def test_approval_digest_mismatch_detected(self):
        receipt = make_run_receipt()
        receipt.append("ACTION_APPROVED", {"action_id": "act-0001", "digest": "wrong", "token_id": "tok_x"}, ts=NOW)
        self.assertIn("APPROVAL_DIGEST_MISMATCH", self._verified(receipt).codes())

    def test_duplicate_approval_and_duplicate_token_detected(self):
        receipt = make_run_receipt()
        payload = held_payload()
        receipt.append("ACTION_APPROVED", {"action_id": "act-0001", "digest": payload["digest"], "token_id": "tok_a"}, ts=NOW)
        receipt.append("ACTION_APPROVED", {"action_id": "act-0001", "digest": payload["digest"], "token_id": "tok_a"}, ts=NOW)
        codes = self._verified(receipt).codes()
        self.assertIn("DUPLICATE_APPROVAL", codes)
        self.assertIn("DUPLICATE_TOKEN", codes)

    def test_token_already_used_detected(self):
        receipt = make_run_receipt()
        approve_action(receipt, "act-0001", now=NOW)
        apply_approved(receipt, self.client, self.clause, now=NOW)
        payload = held_payload()
        token = [e for e in receipt.entries if e["kind"] == "ACTION_APPROVED"][0]["data"]["token_id"]
        receipt.append("ACTION_EXECUTED", {"action_id": "act-0001", "digest": payload["digest"],
                                           "token_id": token, "http_status": 200}, ts=NOW)
        self.assertIn("TOKEN_ALREADY_USED", self._verified(receipt).codes())

    def test_execution_after_decline_detected(self):
        receipt = make_run_receipt()
        decline_action(receipt, "act-0001", now=NOW)
        payload = held_payload()
        receipt.append("ACTION_EXECUTED", {"action_id": "act-0001", "digest": payload["digest"],
                                           "token_id": "tok_x", "http_status": 200}, ts=NOW)
        codes = self._verified(receipt).codes()
        self.assertIn("EXECUTION_AFTER_DECLINE", codes)

    def test_decline_after_execution_detected(self):
        receipt = make_run_receipt()
        approve_action(receipt, "act-0001", now=NOW)
        apply_approved(receipt, self.client, self.clause, now=NOW)
        payload = held_payload()
        receipt.append("ACTION_DECLINED", {"action_id": "act-0001", "digest": payload["digest"], "note": "late"}, ts=NOW)
        self.assertIn("DECLINE_AFTER_EXECUTION", self._verified(receipt).codes())

    def test_write_count_mismatch_detected(self):
        receipt = make_run_receipt()
        approve_action(receipt, "act-0001", now=NOW)
        payload = held_payload()
        token = [e for e in receipt.entries if e["kind"] == "ACTION_APPROVED"][0]["data"]["token_id"]
        receipt.append("GATEWAY_CALL", {"call": 2, "method": "PUT", "path": "/files/file_101", "status": 200,
                                        "purpose": "approved:act-0001", "clause_rule_id": "C-03",
                                        "clause_effect": "hold", "clause_code": "HELD_BY_RULE",
                                        "action_id": "act-0001", "approval_token_id": token}, ts=NOW)
        receipt.append("GATEWAY_CALL", {"call": 3, "method": "PUT", "path": "/files/file_101", "status": 200,
                                        "purpose": "approved:act-0001", "clause_rule_id": "C-03",
                                        "clause_effect": "hold", "clause_code": "HELD_BY_RULE",
                                        "action_id": "act-0001", "approval_token_id": token}, ts=NOW)
        receipt.append("ACTION_EXECUTED", {"action_id": "act-0001", "digest": payload["digest"],
                                           "token_id": token, "http_status": 200}, ts=NOW)
        self.assertIn("WRITE_COUNT_MISMATCH", self._verified(receipt).codes())

    def test_action_digest_is_recomputed_from_the_payload(self):
        receipt = make_run_receipt()
        doc = receipt.to_dict()
        for entry in doc["entries"]:
            if entry["kind"] in ("ACTION_PROPOSED", "ACTION_HELD"):
                entry["data"]["body"]["parent"]["id"] = "fld_inbox"
        codes = verify_document(rechain(doc), clause_sha256=self.clause.digest).codes()
        self.assertIn("ACTION_DIGEST_MISMATCH", codes)

    def test_stale_guard_must_match_the_body(self):
        # the payload has a parent change (a move), so conditional_if_match is a false claim
        receipt = make_run_receipt()
        doc = receipt.to_dict()
        for entry in doc["entries"]:
            if entry["kind"] in ("ACTION_PROPOSED", "ACTION_HELD"):
                entry["data"]["stale_guard"] = "conditional_if_match"
        codes = verify_document(rechain(doc), clause_sha256=self.clause.digest).codes()
        self.assertIn("STALE_GUARD_MISMATCH", codes)
        # the matching label verifies
        receipt2 = make_run_receipt()
        doc2 = receipt2.to_dict()
        for entry in doc2["entries"]:
            if entry["kind"] in ("ACTION_PROPOSED", "ACTION_HELD"):
                entry["data"]["stale_guard"] = "none_provider_limit"
        result = verify_document(rechain(doc2), clause_sha256=self.clause.digest)
        self.assertTrue(result.ok, result.problems)
        # a rename-only body (no parent) expects conditional_if_match
        receipt3 = make_run_receipt()
        doc3 = receipt3.to_dict()
        for entry in doc3["entries"]:
            if entry["kind"] in ("ACTION_PROPOSED", "ACTION_HELD"):
                entry["data"]["body"] = {"name": "renamed.txt"}
                entry["data"]["stale_guard"] = "none_provider_limit"
                entry["data"]["digest"] = digest_of({
                    "kind": "tidy_file", "method": "PUT", "path": entry["data"]["path"],
                    "body": entry["data"]["body"], "context": entry["data"]["context"],
                    "expected_source_revision": "1"})
        codes3 = verify_document(rechain(doc3), clause_sha256=self.clause.digest).codes()
        self.assertEqual(codes3, ["STALE_GUARD_MISMATCH"])

    def test_token_from_another_action_is_rejected(self):
        receipt = make_run_receipt()
        approve_action(receipt, "act-0001", now=NOW)
        payload2 = held_payload("act-0002", file_id="file_104")
        receipt.append("ACTION_PROPOSED", dict(payload2, clause_rule_id="C-03", clause_effect="hold"), ts=NOW)
        receipt.append("ACTION_HELD", dict(payload2, rule_id="C-03", code="HELD_BY_RULE", reason="x"), ts=NOW)
        approve_action(receipt, "act-0002", now=NOW)
        token1 = [e["data"]["token_id"] for e in receipt.entries
                  if e["kind"] == "ACTION_APPROVED" and e["data"]["action_id"] == "act-0001"][0]
        receipt.append("ACTION_EXECUTED", {"action_id": "act-0002", "digest": payload2["digest"],
                                           "token_id": token1, "http_status": 200}, ts=NOW)
        codes = verify_document(receipt.to_dict(), clause_sha256=self.clause.digest).codes()
        self.assertIn("TOKEN_MISMATCH", codes)

    def test_execution_after_approval_expiry_is_detected(self):
        receipt = make_run_receipt()
        approve_action(receipt, "act-0001", now=NOW)
        payload = held_payload()
        token = [e for e in receipt.entries if e["kind"] == "ACTION_APPROVED"][0]["data"]["token_id"]
        receipt.append("ACTION_EXECUTED", {"action_id": "act-0001", "digest": payload["digest"],
                                           "token_id": token, "http_status": 200}, ts="2026-12-28T08:00:01+09:00")
        codes = verify_document(receipt.to_dict(), clause_sha256=self.clause.digest).codes()
        self.assertIn("APPROVAL_EXPIRED", codes)

    def test_write_after_decline_detected(self):
        receipt = make_run_receipt()
        approve_action(receipt, "act-0001", now=NOW)
        payload = held_payload()
        token = [e for e in receipt.entries if e["kind"] == "ACTION_APPROVED"][0]["data"]["token_id"]
        receipt.append("ACTION_DECLINED", {"action_id": "act-0001", "digest": payload["digest"], "note": "no"}, ts=NOW)
        receipt.append("GATEWAY_CALL", {"call": 2, "method": "PUT", "path": "/files/file_101", "status": 200,
                                        "purpose": "approved:act-0001", "clause_rule_id": "C-03",
                                        "clause_effect": "hold", "clause_code": "HELD_BY_RULE",
                                        "action_id": "act-0001", "approval_token_id": token}, ts=NOW)
        self.assertIn("WRITE_AFTER_DECLINE", self._verified(receipt).codes())

    def test_token_is_recomputed_from_the_receipt_action_digest_and_index(self):
        receipt = make_run_receipt()
        approve_action(receipt, "act-0001", now=NOW)
        doc = receipt.to_dict()
        self.assertTrue(self._verified(receipt).ok)
        doc["receipt_id"] = "nl_someoneelse"
        codes = verify_document(rechain(doc), clause_sha256=self.clause.digest).codes()
        self.assertIn("TOKEN_DERIVATION_MISMATCH", codes)

    def test_a_hand_made_approval_token_is_flagged(self):
        receipt = make_run_receipt()
        payload = held_payload()
        receipt.append("ACTION_APPROVED", {"action_id": "act-0001", "digest": payload["digest"],
                                           "token_id": "tok_handmade00", "expires_at": "2026-12-28T08:00:00+09:00"}, ts=NOW)
        codes = self._verified(receipt).codes()
        self.assertIn("TOKEN_DERIVATION_MISMATCH", codes)


class AutoAllowTests(unittest.TestCase):
    """A rule with effect ``allow`` lets the agent write on its own and still verify."""

    def setUp(self):
        clause = load_clause()
        manifest = json.loads(json.dumps(clause.manifest))
        for rule in manifest["rules"]:
            if rule["id"] == "C-03":
                rule["effect"] = "allow"
        self.clause = Clause.from_dict(manifest)
        self.local, self.client, self.box = make_world()

    def _run(self):
        receipt = Receipt(self.clause.digest, created_at=NOW)
        delivery = run_morning_delivery(gateway=self.client, clause=self.clause, receipt=receipt, now=NOW,
                                        inbox_folder_id=self.clause.inbox_folder_id)
        return receipt, delivery

    def test_allow_rule_executes_the_proposed_write_and_verifies(self):
        receipt, delivery = self._run()
        self.assertEqual([a["status"] for a in delivery["proposed"]], ["executed"] * 4)
        auto_entries = [e for e in receipt.entries if e["kind"] == "ACTION_EXECUTED"]
        self.assertEqual(len(auto_entries), 4)
        self.assertTrue(all(e["data"].get("auto") is True and e["data"].get("token_id") is None
                            for e in auto_entries))
        self.assertEqual(len([c for c in self.local.calls if c["write"]]), 4)
        summary = receipt.to_dict()["summary"]
        self.assertEqual(summary["writes_executed"], 4)
        self.assertEqual(summary["actions_executed"], 4)
        self.assertEqual(summary["actions_held"], 0)
        result = verify_document(receipt.to_dict(), clause_sha256=self.clause.digest)
        self.assertTrue(result.ok, result.problems)

    def test_auto_execution_needs_an_allow_proposal(self):
        receipt, _ = self._run()
        doc = receipt.to_dict()
        for entry in doc["entries"]:
            if entry["kind"] == "ACTION_PROPOSED":
                entry["data"]["clause_effect"] = "hold"
        codes = verify_document(rechain(doc), clause_sha256=self.clause.digest).codes()
        self.assertIn("AUTO_EXECUTION_INVALID", codes)

    def test_auto_execution_needs_a_matching_allowed_write(self):
        receipt, _ = self._run()
        doc = receipt.to_dict()
        doc["entries"] = [e for e in doc["entries"]
                          if not (e["kind"] == "GATEWAY_CALL" and e["data"].get("method") == "PUT"
                                  and e["data"].get("action_id") == "act-0001")]
        codes = verify_document(rechain(doc), clause_sha256=self.clause.digest).codes()
        self.assertIn("WRITE_COUNT_MISMATCH", codes)

    def test_auto_execution_cannot_be_repeated(self):
        receipt, _ = self._run()
        executed = [e for e in receipt.entries if e["kind"] == "ACTION_EXECUTED"][0]
        receipt.append("ACTION_EXECUTED", dict(executed["data"]), ts=NOW)
        codes = verify_document(receipt.to_dict(), clause_sha256=self.clause.digest).codes()
        self.assertIn("AUTO_EXECUTION_INVALID", codes)


class TokenTests(unittest.TestCase):
    def test_token_id_is_deterministic_and_digest_bound(self):
        receipt = Receipt("a" * 64, created_at=NOW)
        t1 = make_token_id(receipt, "act-0001", "digest-1")
        t2 = make_token_id(receipt, "act-0001", "digest-1")
        t3 = make_token_id(receipt, "act-0001", "digest-2")
        self.assertEqual(t1, t2)
        self.assertNotEqual(t1, t3)
        self.assertTrue(t1.startswith("tok_"))


class ApplyAttemptTests(unittest.TestCase):
    """APPLY_STARTED / OUTCOME_UNKNOWN entries and their verifier rules."""

    def setUp(self):
        self.clause = load_clause()
        self.local, self.client, self.box = make_world()

    def _verified(self, receipt):
        return verify_document(receipt.to_dict(), clause_sha256=self.clause.digest)

    def _approved(self):
        receipt = make_run_receipt()
        approve_action(receipt, "act-0001", now=NOW)
        token = [e for e in receipt.entries if e["kind"] == "ACTION_APPROVED"][0]["data"]["token_id"]
        return receipt, held_payload()["digest"], token

    def test_apply_started_without_approval_is_flagged(self):
        receipt = make_run_receipt()
        payload = held_payload()
        receipt.append("APPLY_STARTED", {"action_id": "act-0001", "digest": payload["digest"],
                                         "token_id": "tok_forged00", "method": "PUT",
                                         "path": "/files/file_101", "request_sha256": None}, ts=NOW)
        self.assertIn("APPLY_STARTED_INVALID", self._verified(receipt).codes())

    def test_apply_started_with_wrong_digest_or_token_is_flagged(self):
        receipt, digest, token = self._approved()
        receipt.append("APPLY_STARTED", {"action_id": "act-0001", "digest": "0" * 64,
                                         "token_id": token, "method": "PUT",
                                         "path": "/files/file_101", "request_sha256": None}, ts=NOW)
        self.assertIn("APPLY_STARTED_INVALID", self._verified(receipt).codes())
        receipt2, digest2, token2 = self._approved()
        receipt2.append("APPLY_STARTED", {"action_id": "act-0001", "digest": digest2,
                                          "token_id": "tok_wrong000", "method": "PUT",
                                          "path": "/files/file_101", "request_sha256": None}, ts=NOW)
        self.assertIn("APPLY_STARTED_INVALID", self._verified(receipt2).codes())

    def test_outcome_unknown_without_apply_started_is_flagged(self):
        receipt, digest, token = self._approved()
        receipt.append("OUTCOME_UNKNOWN", {"action_id": "act-0001", "digest": digest, "token_id": token,
                                           "code": "OUTCOME_UNKNOWN"}, ts=NOW)
        self.assertIn("OUTCOME_UNKNOWN_INVALID", self._verified(receipt).codes())

    def test_outcome_unknown_with_apply_started_is_valid_and_not_counted_as_a_write(self):
        receipt, digest, token = self._approved()
        receipt.append("APPLY_STARTED", {"action_id": "act-0001", "digest": digest, "token_id": token,
                                         "method": "PUT", "path": "/files/file_101",
                                         "request_sha256": "0" * 64}, ts=NOW)
        receipt.append("OUTCOME_UNKNOWN", {"action_id": "act-0001", "digest": digest, "token_id": token,
                                           "method": "PUT", "path": "/files/file_101",
                                           "code": "OUTCOME_UNKNOWN", "reason": "response lost"}, ts=NOW)
        result = self._verified(receipt)
        self.assertTrue(result.ok, result.problems)
        summary = receipt.to_dict()["summary"]
        self.assertEqual(summary["writes_executed"], 0)
        self.assertEqual(summary["actions_executed"], 0)
        self.assertEqual(summary["awaiting_apply"], 1)

    def test_outcome_unknown_does_not_consume_the_token(self):
        receipt, digest, token = self._approved()
        receipt.append("APPLY_STARTED", {"action_id": "act-0001", "digest": digest, "token_id": token,
                                         "method": "PUT", "path": "/files/file_101",
                                         "request_sha256": None}, ts=NOW)
        receipt.append("OUTCOME_UNKNOWN", {"action_id": "act-0001", "digest": digest, "token_id": token,
                                           "code": "OUTCOME_UNKNOWN"}, ts=NOW)
        # the operator confirms and the retry executes with the same approval
        receipt.append("APPLY_STARTED", {"action_id": "act-0001", "digest": digest, "token_id": token,
                                         "method": "PUT", "path": "/files/file_101",
                                         "request_sha256": None}, ts=NOW)
        receipt.append("GATEWAY_CALL", {"call": 2, "method": "PUT", "path": "/files/file_101", "status": 200,
                                        "purpose": "approved:act-0001", "clause_rule_id": "C-03",
                                        "clause_effect": "hold", "clause_code": "HELD_BY_RULE",
                                        "action_id": "act-0001", "approval_token_id": token,
                                        "request_sha256": None, "response_sha256": None,
                                        "response_bytes": 0, "error_code": None, "error_message": None}, ts=NOW)
        receipt.append("ACTION_EXECUTED", {"action_id": "act-0001", "digest": digest, "token_id": token,
                                           "http_status": 200, "auto": False}, ts=NOW)
        result = self._verified(receipt)
        self.assertTrue(result.ok, result.problems)
        self.assertEqual(receipt.to_dict()["summary"]["writes_executed"], 1)


if __name__ == "__main__":
    unittest.main()
