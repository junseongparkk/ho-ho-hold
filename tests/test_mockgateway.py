import json
import unittest

from hohohold.gateway import GatewayHTTPError
from hohohold.mockgateway import ConnectorPolicy, LocalGateway, endpoint_matches
from tests.support import copy_account, make_world, load_descriptor


def call(local, sprite, method, path, body=None, labels=("hohohold",), headers=None):
    raw = json.dumps(body).encode("utf-8") if body is not None else None
    return local.handle(sprite, method, path, raw, labels=labels, headers=headers)


class PolicyTests(unittest.TestCase):
    def test_deny_by_default_without_prefix_or_labels(self):
        self.assertFalse(ConnectorPolicy(allow_all=False, name_prefix=None).is_authorized("hohohold"))

    def test_prefix_match(self):
        policy = ConnectorPolicy(name_prefix="hoho")
        self.assertTrue(policy.is_authorized("hohohold"))
        self.assertFalse(policy.is_authorized("other"))

    def test_labels_and_prefix_both_must_match(self):
        policy = ConnectorPolicy(name_prefix="hoho", sprite_labels=("hohohold", "box"))
        self.assertTrue(policy.is_authorized("hohohold", ("hohohold", "box", "extra")))
        self.assertFalse(policy.is_authorized("hohohold", ("hohohold",)))
        self.assertFalse(policy.is_authorized("other", ("hohohold", "box")))

    def test_allow_all_overrides(self):
        policy = ConnectorPolicy(allow_all=True, name_prefix="nobody", sprite_labels=("x",))
        self.assertTrue(policy.is_authorized("anything", ()))

    def test_endpoint_patterns(self):
        self.assertTrue(endpoint_matches("/folders/*", "/folders/fld_inbox/items"))
        self.assertFalse(endpoint_matches("/folders/*", "/files/1/content"))
        self.assertTrue(endpoint_matches("/*", "/anything/at/all"))
        self.assertTrue(endpoint_matches("/files/1", "/files/1"))
        self.assertFalse(endpoint_matches("/files/1", "/files/12"))
        self.assertFalse(endpoint_matches("bad", "/bad"))


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.local = LocalGateway(copy_account(), policy=ConnectorPolicy(name_prefix="hoho"))

    def test_unauthorized_sprite_gets_403(self):
        status, _, body = call(self.local, "stranger", "GET", "/folders/fld_inbox/items")
        self.assertEqual(status, 403)
        self.assertIn("denies all sprites", json.loads(body)["error"])

    def test_list_folder_returns_files_and_folders(self):
        status, _, body = call(self.local, "hohohold", "GET", "/folders/fld_inbox/items")
        self.assertEqual(status, 200)
        entries = json.loads(body)["entries"]
        names = {e["name"] for e in entries}
        self.assertIn("santa_letter_UNREAD.txt", names)
        self.assertEqual(len(entries), 6)
        self.assertTrue(all(e["type"] == "file" for e in entries))

    def test_list_root_returns_folders(self):
        status, _, body = call(self.local, "hohohold", "GET", "/folders/0/items")
        self.assertEqual(status, 200)
        entries = json.loads(body)["entries"]
        self.assertEqual({e["name"] for e in entries}, {"North Pole Inbox", "Receipts", "Legal", "Nice Lists"})
        self.assertTrue(all(e["type"] == "folder" for e in entries))

    def test_list_missing_folder_404(self):
        status, _, _ = call(self.local, "hohohold", "GET", "/folders/fld_nope/items")
        self.assertEqual(status, 404)

    def test_marker_pagination_returns_next_marker_pages(self):
        local = LocalGateway(copy_account(), policy=ConnectorPolicy(name_prefix="hoho"), page_size=2)
        status, _, body = call(local, "hohohold", "GET", "/folders/fld_inbox/items?usemarker=true&limit=1000")
        self.assertEqual(status, 200)
        page1 = json.loads(body)
        self.assertEqual(len(page1["entries"]), 2)
        self.assertEqual(page1["limit"], 2)
        self.assertEqual(page1["total_count"], 6)
        marker = page1["next_marker"]
        self.assertTrue(marker.startswith("mk_2_"))
        collected = list(page1["entries"])
        pages = 1
        while marker:
            status, _, body = call(local, "hohohold", "GET",
                                   "/folders/fld_inbox/items?usemarker=true&limit=1000&marker=" + marker)
            self.assertEqual(status, 200)
            page = json.loads(body)
            pages += 1
            collected.extend(page["entries"])
            marker = page.get("next_marker")
        self.assertEqual(pages, 3)
        self.assertEqual(len(collected), 6)
        self.assertEqual(len({e["id"] for e in collected}), 6)

    def test_marker_is_bound_to_the_folder_and_rejected_when_tampered(self):
        local = LocalGateway(copy_account(), policy=ConnectorPolicy(name_prefix="hoho"), page_size=2)
        status, _, body = call(local, "hohohold", "GET",
                               "/folders/fld_inbox/items?usemarker=true&limit=1000&marker=bogus")
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"]["code"], "invalid_marker")
        status, _, body = call(local, "hohohold", "GET", "/folders/fld_inbox/items?usemarker=true&limit=2")
        marker = json.loads(body)["next_marker"]
        status, _, _ = call(local, "hohohold", "GET",
                            "/folders/0/items?usemarker=true&limit=2&marker=" + marker)
        self.assertEqual(status, 400)

    def test_marker_query_validates_limit(self):
        for limit in ("0", "1001", "abc"):
            status, _, _ = call(self.local, "hohohold", "GET",
                                "/folders/fld_inbox/items?usemarker=true&limit=" + limit)
            self.assertEqual(status, 400, limit)

    def test_usemarker_false_keeps_the_plain_listing(self):
        status, _, body = call(self.local, "hohohold", "GET",
                               "/folders/fld_inbox/items?usemarker=false")
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(body)["entries"]), 6)
        self.assertNotIn("next_marker", json.loads(body))

    def test_file_content_read(self):
        status, headers, body = call(self.local, "hohohold", "GET", "/files/file_101/content")
        self.assertEqual(status, 200)
        self.assertIn("text/plain", headers["Content-Type"])
        self.assertIn("Emirates e-ticket receipt", body.decode("utf-8"))

    def test_file_content_missing_404(self):
        status, _, _ = call(self.local, "hohohold", "GET", "/files/nope/content")
        self.assertEqual(status, 404)

    def test_update_file_rename_and_move(self):
        status, _, body = call(self.local, "hohohold", "PUT", "/files/file_101",
                               {"name": "2026-12-21_receipt.txt", "parent": {"id": "fld_receipts"}})
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["name"], "2026-12-21_receipt.txt")
        self.assertEqual(payload["parent"]["id"], "fld_receipts")
        status, _, listing = call(self.local, "hohohold", "GET", "/folders/fld_receipts/items")
        self.assertEqual([e["name"] for e in json.loads(listing)["entries"]], ["2026-12-21_receipt.txt"])

    def test_update_file_validation(self):
        self.assertEqual(call(self.local, "hohohold", "PUT", "/files/nope", {"name": "x"})[0], 404)
        self.assertEqual(call(self.local, "hohohold", "PUT", "/files/file_101", {"name": "a/b"})[0], 400)
        self.assertEqual(call(self.local, "hohohold", "PUT", "/files/file_101", {"name": ".."})[0], 400)
        self.assertEqual(call(self.local, "hohohold", "PUT", "/files/file_101", {"parent": {"id": "nope"}})[0], 400)

    def test_update_file_duplicate_name_409(self):
        status, _, _ = call(self.local, "hohohold", "PUT", "/files/file_101", {"name": "gift list 2026.txt"})
        self.assertEqual(status, 409)

    def test_create_folder(self):
        status, _, body = call(self.local, "hohohold", "POST", "/folders",
                               {"name": "coal-drop", "parent": {"id": "fld_inbox"}})
        self.assertEqual(status, 201)
        folder = json.loads(body)
        self.assertTrue(folder["id"].startswith("fld_new_"))
        status, _, _ = call(self.local, "hohohold", "POST", "/folders",
                            {"name": "coal-drop", "parent": {"id": "fld_inbox"}})
        self.assertEqual(status, 409)

    def test_upload_file(self):
        status, _, body = call(self.local, "hohohold", "POST", "/files/content",
                               {"name": "copy.txt", "parent": {"id": "fld_inbox"}, "content": "hi"})
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(body)["name"], "copy.txt")
        status, _, _ = call(self.local, "hohohold", "POST", "/files/content",
                            {"name": "copy.txt", "parent": {"id": "fld_inbox"}, "content": "hi"})
        self.assertEqual(status, 409)

    def test_delete_not_forwarded(self):
        status, _, body = call(self.local, "hohohold", "DELETE", "/files/file_101")
        self.assertEqual(status, 403)
        self.assertIn("endpoint not allowed", json.loads(body)["error"])

    def test_sharing_not_forwarded(self):
        self.assertEqual(call(self.local, "hohohold", "POST", "/files/file_101/collaborations",
                              {"email": "x@example.invalid"})[0], 403)
        self.assertEqual(call(self.local, "hohohold", "PUT", "/files/file_101",
                              {"shared_link": {"access": "open"}})[0], 403)
        self.assertEqual(call(self.local, "hohohold", "POST", "/users")[0], 403)

    def test_path_traversal_rejected(self):
        status, _, _ = call(self.local, "hohohold", "GET", "/folders/fld_inbox/../fld_other/items")
        self.assertEqual(status, 400)

    def test_endpoint_allow_list(self):
        policy = ConnectorPolicy(name_prefix="hoho", allowed_endpoints=("/folders/*",))
        local = LocalGateway(copy_account(), policy=policy)
        self.assertEqual(call(local, "hohohold", "GET", "/folders/fld_inbox/items")[0], 200)
        status, _, body = call(local, "hohohold", "GET", "/files/file_101/content")
        self.assertEqual(status, 403)
        self.assertIn("endpoint not allowed", json.loads(body)["error"])

    def test_blocked_beats_allowed(self):
        policy = ConnectorPolicy(name_prefix="hoho", allowed_endpoints=("/*",),
                                 blocked_endpoints=("/files/*",))
        local = LocalGateway(copy_account(), policy=policy)
        self.assertEqual(call(local, "hohohold", "GET", "/folders/fld_inbox/items")[0], 200)
        self.assertEqual(call(local, "hohohold", "GET", "/files/file_101/content")[0], 403)

    def test_invalid_json_body_400(self):
        status, _, _ = self.local.handle("hohohold", "POST", "/folders", b"{not json")
        self.assertEqual(status, 400)

    def test_state_digest_changes_on_write(self):
        before = self.local.state_digest()
        call(self.local, "hohohold", "PUT", "/files/file_101", {"name": "renamed.txt"})
        self.assertNotEqual(before, self.local.state_digest())

    def test_call_log_records_reads_and_writes(self):
        call(self.local, "hohohold", "GET", "/folders/fld_inbox/items")
        call(self.local, "hohohold", "PUT", "/files/file_101", {"name": "x.txt"})
        self.assertEqual(len(self.local.calls), 2)
        self.assertFalse(self.local.calls[0]["write"])
        self.assertTrue(self.local.calls[1]["write"])
        self.assertEqual(self.local.calls[0]["status"], 200)
        self.assertEqual(self.local.calls[1]["status"], 200)

    def test_credential_is_never_exposed_in_responses(self):
        status, _, body = call(self.local, "hohohold", "GET", "/folders/fld_inbox/items")
        self.assertNotIn(self.local._credential.encode(), body)


class TransportTests(unittest.TestCase):
    def test_transport_roundtrip_with_client(self):
        local, client, box = make_world()
        entries = box.list_folder("fld_inbox")
        self.assertEqual(len(entries), 6)
        self.assertEqual(len(local.calls), 1)
        self.assertEqual(local.calls[0]["path"], "/folders/fld_inbox/items")

    def test_transport_rejects_authorization_header(self):
        local, client, box = make_world()
        send = local.transport("hohohold")
        status, _, body = send("GET", local.base_url + "/folders/fld_inbox/items",
                               {"Authorization": "Bearer nope"}, None, 10)
        self.assertEqual(status, 400)
        self.assertIn("must not send Authorization", json.loads(body)["error"])

    def test_transport_rejects_wrong_base(self):
        local, client, box = make_world()
        send = local.transport("hohohold")
        status, _, _ = send("GET", "http://sprite.internal/v1/gateway/box/conn_other/folders/fld_inbox/items",
                            {}, None, 10)
        self.assertEqual(status, 404)

    def test_client_surfaces_gateway_policy_error(self):
        local = LocalGateway(copy_account(), policy=ConnectorPolicy(name_prefix="nope"))
        _, client, box = make_world(policy=ConnectorPolicy(name_prefix="nope"))
        # make_world built its own gateway; hit the restricted one directly via its transport
        from hohohold.gateway import GatewayClient
        client2 = GatewayClient(load_descriptor(), transport=local.transport("hohohold"), allow_offline=True)
        with self.assertRaises(GatewayHTTPError) as ctx:
            client2.call("GET", "/folders/fld_inbox/items")
        self.assertEqual(ctx.exception.code, "POLICY_DENIED")


class RevisionTests(unittest.TestCase):
    def setUp(self):
        self.local = LocalGateway(copy_account(), policy=ConnectorPolicy(name_prefix="hoho"))

    def test_listing_and_file_object_carry_an_etag(self):
        status, _, body = call(self.local, "hohohold", "GET", "/folders/fld_inbox/items")
        self.assertEqual(status, 200)
        entries = json.loads(body)["entries"]
        self.assertTrue(all(e.get("etag") == "1" for e in entries))
        status, _, body = call(self.local, "hohohold", "GET", "/files/file_101")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["etag"], "1")
        self.assertEqual(payload["name"], "receipt 2026-12-21 flight to dubai.txt")
        self.assertEqual(payload["parent"]["id"], "fld_inbox")

    def test_if_match_is_honoured_and_an_update_bumps_the_etag(self):
        status, _, body = call(self.local, "hohohold", "PUT", "/files/file_101", {"name": "renamed.txt"},
                               headers={"If-Match": "1"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["etag"], "2")
        self.assertEqual(self.local.calls[-1].get("if_match"), "1")
        status, _, body = call(self.local, "hohohold", "GET", "/files/file_101")
        self.assertEqual(json.loads(body)["etag"], "2")
        # a stale If-Match is refused with 412 and changes nothing
        status, _, body = call(self.local, "hohohold", "PUT", "/files/file_101", {"name": "stale.txt"},
                               headers={"If-Match": "1"})
        self.assertEqual(status, 412)
        self.assertEqual(json.loads(body)["error"]["code"], "precondition_failed")
        status, _, body = call(self.local, "hohohold", "GET", "/files/file_101")
        self.assertEqual(json.loads(body)["name"], "renamed.txt")
        self.assertEqual(json.loads(body)["etag"], "2")
        # the current etag is accepted
        status, _, _ = call(self.local, "hohohold", "PUT", "/files/file_101", {"name": "renamed.txt"},
                            headers={"If-Match": "2"})
        self.assertEqual(status, 200)

    def test_if_match_is_ignored_for_a_move_as_box_documents(self):
        # Box documents that If-Match cannot be used to prevent file moves: a PUT that
        # changes parent is applied to the latest item.  The mock models this limit.
        status, _, body = call(self.local, "hohohold", "PUT", "/files/file_101",
                               {"name": "moved latest.txt", "parent": {"id": "fld_receipts"}},
                               headers={"If-Match": "999"})
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["name"], "moved latest.txt")
        self.assertEqual(payload["parent"]["id"], "fld_receipts")
        self.assertEqual(payload["etag"], "2")
        self.assertEqual(self.local.calls[-1].get("if_match"), "999")  # sent, but not enforced for a move
        listing = json.loads(call(self.local, "hohohold", "GET", "/folders/fld_receipts/items")[2])["entries"]
        self.assertEqual([e["name"] for e in listing], ["moved latest.txt"])

    def test_parent_only_move_also_ignores_if_match(self):
        status, _, body = call(self.local, "hohohold", "PUT", "/files/file_101",
                               {"parent": {"id": "fld_receipts"}}, headers={"If-Match": "1"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["parent"]["id"], "fld_receipts")
        # the etag moved on (1 -> 2) and a second parent-only move with the stale etag still moves
        status, _, body = call(self.local, "hohohold", "PUT", "/files/file_101",
                               {"parent": {"id": "fld_inbox"}}, headers={"If-Match": "1"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["parent"]["id"], "fld_inbox")

    def test_parent_equal_to_the_current_parent_still_honours_if_match(self):
        status, _, body = call(self.local, "hohohold", "PUT", "/files/file_101",
                               {"name": "renamed.txt", "parent": {"id": "fld_inbox"}},
                               headers={"If-Match": "999"})
        self.assertEqual(status, 412)
        self.assertEqual(json.loads(body)["error"]["code"], "precondition_failed")

    def test_without_if_match_the_write_is_unconditional(self):
        status, _, body = call(self.local, "hohohold", "PUT", "/files/file_101", {"name": "renamed.txt"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["etag"], "2")


if __name__ == "__main__":
    unittest.main()
