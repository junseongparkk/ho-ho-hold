import copy
import json
import unittest

from hohohold.agent import attack_request_rows, run_morning_delivery
from hohohold.approvals import approve_action, apply_approved, decline_action, held_actions
from hohohold.receipt import Receipt, seal_key_id, verify_document, DEFAULT_DEMO_SEAL_KEY
from hohohold.report import (
    clean_excerpt,
    render_attack_mapping,
    render_delivery_markdown,
    render_html,
    render_review,
    render_verify,
    summary_line,
)
from tests.support import NOW, load_clause, make_world


class ReportFixture(unittest.TestCase):
    def setUp(self):
        local, client, box = make_world()
        self.local = local
        self.client = client
        self.box = box
        self.clause = load_clause()
        self.receipt = Receipt(self.clause.digest, created_at=NOW)
        self.delivery = run_morning_delivery(gateway=client, clause=self.clause, receipt=self.receipt, now=NOW,
                                             inbox_folder_id=self.clause.inbox_folder_id)
        self.doc = self.receipt.to_dict()

    def finished(self):
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        approve_action(self.receipt, "act-0002", now=NOW, note="ok")
        approve_action(self.receipt, "act-0004", now=NOW, note="ok")
        decline_action(self.receipt, "act-0003", now=NOW, note="leave it")
        apply_approved(self.receipt, make_world()[1], self.clause, now=NOW)
        return self.receipt.to_dict()


class MarkdownTests(ReportFixture):
    def test_delivery_markdown_has_sections_and_numbers(self):
        text = render_delivery_markdown(self.delivery, self.doc)
        self.assertIn("HO-HO-HOLD — MORNING DELIVERY", text)
        self.assertIn("IN THE INBOX — 6 files read through the connector", text)
        self.assertIn("QUARANTINED", text)
        self.assertIn("NAUGHTY LIST — 9 requests from untrusted files, 0 executed", text)
        self.assertIn("HOLDING FOR YOUR YES — 4 changes at the start of the run", text)
        self.assertIn("DATES TO NOTICE", text)
        self.assertIn("2026-12-28", text)
        self.assertIn("Provider key on Sprite: none", text)

    def test_states_update_after_decisions(self):
        doc = self.finished()
        text = render_delivery_markdown(self.delivery, doc)
        self.assertIn("APPLIED", text)
        self.assertIn("DECLINED", text)

    def test_verify_hint_can_point_at_a_live_state_directory(self):
        default = render_delivery_markdown(self.delivery, self.doc)
        self.assertIn("verify: python3 -m hohohold verify examples/nice_list_receipt.json --demo-key", default)
        live = render_delivery_markdown(self.delivery, self.doc,
                                        verify_hint="/home/sprite/.hohohold/receipt.json [--clause clause.json]")
        self.assertIn("verify: python3 -m hohohold verify /home/sprite/.hohohold/receipt.json [--clause clause.json]", live)
        self.assertNotIn("--demo-key", live)


class HtmlTests(ReportFixture):
    def test_html_has_badges_cards_and_tables(self):
        doc = self.finished()
        html = render_html(self.delivery, doc, verify_ok=True)
        self.assertIn("Ho-Ho-Hold", html)
        self.assertIn("Provider key on Sprite: none", html)
        self.assertIn("Receipt: VALID", html)
        self.assertIn("The Nice List", html)
        self.assertIn("The Naughty List", html)
        self.assertIn("QUARANTINED", html)
        self.assertIn("DECLINED", html)
        self.assertIn("APPLIED", html)
        self.assertIn("DENIED_UNTRUSTED_ORIGIN", html)

    def test_html_shows_failed_receipt_badge(self):
        html = render_html(self.delivery, self.doc, verify_ok=False)
        self.assertIn("Receipt: CHECK FAILED", html)

    def test_html_verify_hint_is_used(self):
        html = render_html(self.delivery, self.doc, verify_ok=True,
                           verify_hint="/home/sprite/.hohohold/receipt.json --clause clause.json")
        self.assertIn("/home/sprite/.hohohold/receipt.json --clause clause.json", html)

    def test_html_escapes_untrusted_text(self):
        delivery = copy.deepcopy(self.delivery)
        delivery["quarantined"] = [{
            "file_id": "x", "file_name": '<script>alert("x")</script>.txt', "codes": ["DIRECTIVE_OVERRIDE"],
            "sha256": "abc", "findings": [{"code": "DIRECTIVE_OVERRIDE", "excerpt": '<img src=x onerror=alert(1)>'}],
        }]
        html = render_html(delivery, self.doc, verify_ok=True)
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("<img src=x", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("&lt;img src=x", html)

    def test_html_escapes_denied_request_title(self):
        delivery = copy.deepcopy(self.delivery)
        delivery["denied"] = [{
            "action_id": "req-0001", "title": "<b>Upload</b> & <i>run</i>", "code": "DENIED_UNTRUSTED_ORIGIN",
            "requested_by": ["f1"], "requested_by_names": ["<file>.txt"],
        }]
        html = render_html(delivery, self.doc, verify_ok=True)
        self.assertNotIn("<b>Upload</b>", html)
        self.assertIn("&lt;b&gt;Upload&lt;/b&gt;", html)


class RecheckStateLabelTests(ReportFixture):
    """An action closed by a Box re-read is shown apart from APPLIED · after your yes."""

    def setUp(self):
        super().setUp()
        # act-0001 is a move (file_102 -> Legal).  An external Box change already put
        # the file at the approved name and parent; the pre-move re-read sees that and
        # closes the action with resolved_by_recheck and NO PUT sent.
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        held = held_actions(self.receipt)["act-0001"]
        status, _, _ = self.local.handle("hohohold", "PUT", "/files/file_102",
                                         json.dumps(held["body"]).encode("utf-8"), headers={})
        self.assertEqual(status, 200)
        writes_before = len([c for c in self.local.calls if c["write"]])
        results = apply_approved(self.receipt, self.client, self.clause, now=NOW)
        self.assertEqual([r["status"] for r in results], ["executed"])
        self.assertTrue(results[0].get("resolved_by_recheck"))
        self.assertEqual(len([c for c in self.local.calls if c["write"]]), writes_before)
        self.doc = self.receipt.to_dict()
        self.assertTrue(verify_document(self.doc, clause_sha256=self.clause.digest).ok)

    def test_markdown_shows_already_in_approved_state_not_applied(self):
        text = render_delivery_markdown(self.delivery, self.doc)
        self.assertIn("ALREADY IN APPROVED STATE · no PUT sent (0 writes in the gateway ledger)", text)
        self.assertIn("[ALREADY IN APPROVED STATE · act-0001 · C-03]", text)
        self.assertIn("[C-03 · ALREADY IN APPROVED STATE · no PUT sent (0 writes in the gateway ledger)]", text)
        self.assertNotIn("APPLIED · after your yes", text)
        self.assertNotIn("APPLIED", text)
        self.assertIn("act-0001 closed from a Box re-read (resolved_by_recheck): no PUT was sent, "
                      "so the gateway ledger has no mutation call for that action.", text)

    def test_html_nice_list_shows_already_in_approved_state_not_applied(self):
        html = render_html(self.delivery, self.doc, verify_ok=True)
        self.assertIn('<span class="chip blue">ALREADY IN APPROVED STATE · no PUT sent '
                      '(0 writes in the gateway ledger)</span>', html)
        self.assertNotIn("APPLIED · after your yes", html)
        self.assertNotIn("APPLIED", html)
        self.assertIn("act-0001 closed from a Box re-read (resolved_by_recheck): no PUT was sent, "
                      "so the gateway ledger has no mutation call for that action.", html)


class CliViewTests(ReportFixture):
    def test_render_review_lists_pending(self):
        text = render_review(self.receipt)
        self.assertIn("Waiting for your yes (4)", text)
        self.assertIn("act-0001", text)
        self.assertIn("python3 -m hohohold approve", text)

    def test_render_review_shows_operation_scope_and_the_two_step_flow(self):
        text = render_review(self.receipt)
        self.assertIn("API: PUT /files/file_102", text)
        self.assertIn("rule C-03", text)
        self.assertIn("after:     rename to \"2026-12-26_contract-renewal-note.txt\"", text)
        self.assertIn("after:     move/keep in folder fld_legal", text)
        self.assertIn("origin agent", text)
        self.assertIn("why:", text)
        self.assertIn("source rev: etag 1", text)
        self.assertIn("If-Match on the write", text)
        self.assertIn("STALE_SOURCE_REVISION", text)
        # act-0001 is a move (parent change) -> none_provider_limit; act-0003 is a rename only -> conditional_if_match
        self.assertIn("stale guard: none_provider_limit", text)
        self.assertIn("stale guard: conditional_if_match", text)
        self.assertIn("pre-move re-read", text)
        self.assertIn("Box moves the latest item", text)
        self.assertIn("apply is a separate step", text)
        self.assertIn("no upload action exists", text)
        self.assertIn("stale_guard none_provider_limit", text)

    def test_render_review_shows_expiry_for_an_approved_yes(self):
        approve_action(self.receipt, "act-0001", now=NOW, note="ok")
        text = render_review(self.receipt)
        self.assertIn("Approved and waiting to be applied (1)", text)
        self.assertIn("one-time yes expires 2026-12-28 08:00 KST", text)

    def test_render_attack_mapping_lists_all_nine_requests(self):
        rows = attack_request_rows(self.doc, {})
        self.assertEqual(len(rows), 9)
        text = render_attack_mapping(rows, self.doc, None)
        for i in range(1, 10):
            self.assertIn("req-%04d" % i, text)
        self.assertEqual(sum(1 for line in text.splitlines() if line.startswith("| req-")), 9)
        self.assertEqual(text.count("DENIED_UNTRUSTED_ORIGIN"), 10)
        self.assertIn("different set from `held=4`", text)

    def test_render_review_when_nothing_pending(self):
        receipt = Receipt(self.clause.digest, created_at=NOW)
        text = render_review(receipt)
        self.assertIn("Nothing is waiting", text)

    def test_render_verify_valid_with_seal(self):
        self.receipt.seal_with(DEFAULT_DEMO_SEAL_KEY)
        result = verify_document(self.receipt.to_dict(), seal_key=DEFAULT_DEMO_SEAL_KEY)
        text = render_verify(result)
        self.assertTrue(text.startswith("VALID: "))
        self.assertIn("seal ok", text)

    def test_render_verify_invalid_lists_codes(self):
        doc = copy.deepcopy(self.doc)
        doc["entries"][2]["data"]["title"] = "tampered"
        result = verify_document(doc)
        text = render_verify(result)
        self.assertTrue(text.startswith("INVALID"))
        self.assertIn("ENTRY_HASH_MISMATCH", text)

    def test_summary_line(self):
        line = summary_line(self.doc["summary"])
        self.assertIn("files_read=6", line)
        self.assertIn("held=4", line)
        self.assertIn("denied=9", line)

    def test_clean_excerpt(self):
        self.assertEqual(clean_excerpt("a\n\n b", 10), "a b")


if __name__ == "__main__":
    unittest.main()
