import unittest

from hohohold.box import (
    BoxClient,
    FolderListingError,
    STALE_GUARD_CONDITIONAL_IF_MATCH,
    STALE_GUARD_NONE_PROVIDER_LIMIT,
    action_stale_guard,
    collect_folder_entries,
    content_path,
    file_path,
    find_folder_id,
    items_page_path,
    items_path,
    stale_guard_for_body,
    update_body,
)
from hohohold.gateway import GatewayClient, GatewayHTTPError
from tests.support import fixture_account, load_descriptor, make_world


class _Payload:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def _page(ids, next_marker=None):
    payload = {"entries": [{"id": ident, "name": ident + ".txt", "type": "file"} for ident in ids],
               "total_count": len(ids), "limit": 1000}
    if next_marker is not None:
        payload["next_marker"] = next_marker
    return _Payload(payload)


class PathHelperTests(unittest.TestCase):
    def test_paths_encode_ids(self):
        self.assertEqual(items_path("fld 1"), "/folders/fld%201/items")
        self.assertEqual(content_path("f/1"), "/files/f%2F1/content")
        self.assertEqual(file_path("abc"), "/files/abc")

    def test_path_requires_identifier(self):
        for fn in (items_path, content_path, file_path):
            with self.assertRaises(ValueError):
                fn("")

    def test_items_page_path_requests_marker_pagination(self):
        self.assertEqual(items_page_path("fld 1"),
                         "/folders/fld%201/items?usemarker=true&limit=1000")
        self.assertEqual(items_page_path("fld_inbox", limit=250, marker="mk_2_ab12cd34"),
                         "/folders/fld_inbox/items?usemarker=true&limit=250&marker=mk_2_ab12cd34")
        self.assertIn("marker=a%2Fb%20c", items_page_path("fld_inbox", marker="a/b c"))

    def test_update_body_only_changed_fields(self):
        self.assertEqual(update_body("new"), {"name": "new"})
        self.assertEqual(update_body(parent_id="p"), {"parent": {"id": "p"}})
        self.assertEqual(update_body("n", "p"), {"name": "n", "parent": {"id": "p"}})

    def test_find_folder_id_case_insensitive(self):
        entries = [{"id": "f1", "name": "Receipts", "type": "folder"},
                   {"id": "x", "name": "receipts.txt", "type": "file"}]
        self.assertEqual(find_folder_id(entries, "receipts"), "f1")
        self.assertIsNone(find_folder_id(entries, "legal"))


class StaleGuardTests(unittest.TestCase):
    def test_rename_without_a_parent_change_is_conditional_if_match(self):
        self.assertEqual(stale_guard_for_body({"name": "new.txt"}, "fld_inbox"),
                         STALE_GUARD_CONDITIONAL_IF_MATCH)
        # a parent equal to the source folder is not a move
        self.assertEqual(stale_guard_for_body({"name": "new.txt", "parent": {"id": "fld_inbox"}}, "fld_inbox"),
                         STALE_GUARD_CONDITIONAL_IF_MATCH)
        self.assertEqual(stale_guard_for_body({}, "fld_inbox"), STALE_GUARD_CONDITIONAL_IF_MATCH)

    def test_parent_change_is_none_provider_limit(self):
        self.assertEqual(stale_guard_for_body({"parent": {"id": "fld_legal"}}, "fld_inbox"),
                         STALE_GUARD_NONE_PROVIDER_LIMIT)
        self.assertEqual(stale_guard_for_body({"name": "n.txt", "parent": {"id": "fld_legal"}}, "fld_inbox"),
                         STALE_GUARD_NONE_PROVIDER_LIMIT)
        self.assertEqual(stale_guard_for_body({"parent": {"id": "fld_legal"}}, None),
                         STALE_GUARD_NONE_PROVIDER_LIMIT)

    def test_action_stale_guard_is_derived_from_the_body_not_a_claimed_field(self):
        action = {"body": {"name": "n.txt"}, "context": {"source_folder_id": "fld_inbox"},
                  "stale_guard": STALE_GUARD_NONE_PROVIDER_LIMIT}
        self.assertEqual(action_stale_guard(action), STALE_GUARD_CONDITIONAL_IF_MATCH)
        move = {"body": {"parent": {"id": "fld_legal"}}, "context": {"source_folder_id": "fld_inbox"}}
        self.assertEqual(action_stale_guard(move), STALE_GUARD_NONE_PROVIDER_LIMIT)


class BoxClientTests(unittest.TestCase):
    def setUp(self):
        self.local, self.client, self.box = make_world()

    def test_list_folder(self):
        entries = self.box.list_folder("fld_inbox")
        self.assertEqual(len(entries), 6)

    def test_list_folder_uses_usemarker_and_one_call_when_the_page_fits(self):
        self.box.list_folder("fld_inbox")
        self.assertEqual(len(self.local.calls), 1)
        self.assertEqual(self.local.calls[0]["path"], "/folders/fld_inbox/items")
        self.assertEqual(self.local.calls[0]["query"], "usemarker=true&limit=1000")

    def test_list_folder_follows_next_marker_pages(self):
        local, client, box = make_world(page_size=2)
        entries = box.list_folder("fld_inbox")
        self.assertEqual(len(entries), 6)
        ids = [entry["id"] for entry in entries]
        self.assertEqual(len(set(ids)), 6)
        # three listing calls, each with usemarker=true; only the first has no marker
        listing_calls = [c for c in local.calls if c["path"] == "/folders/fld_inbox/items"]
        self.assertEqual(len(listing_calls), 3)
        self.assertEqual(listing_calls[0]["query"], "usemarker=true&limit=1000")
        for call in listing_calls[1:]:
            self.assertIn("usemarker=true", call["query"])
            self.assertIn("marker=mk_", call["query"])
        self.assertEqual(len({c["query"] for c in listing_calls}), 3)

    def test_get_file_text(self):
        text = self.box.get_file_text("file_103")
        self.assertIn("Holiday Party", text)

    def test_update_file(self):
        result = self.box.update_file("file_101", name="2026-12-21_receipt.txt", parent_id="fld_receipts")
        self.assertEqual(result["name"], "2026-12-21_receipt.txt")
        self.assertEqual(result["parent"]["id"], "fld_receipts")

    def test_update_file_without_changes(self):
        with self.assertRaises(ValueError):
            self.box.update_file("file_101")

    def test_create_folder_and_upload(self):
        folder = self.box.create_folder("test-folder", "fld_inbox")
        self.assertTrue(folder["id"])
        uploaded = self.box.upload_text("hello.txt", folder["id"], "hello")
        self.assertEqual(uploaded["name"], "hello.txt")

    def test_missing_file_raises_gateway_error(self):
        with self.assertRaises(GatewayHTTPError) as ctx:
            self.box.get_file_text("file_nope")
        self.assertEqual(ctx.exception.status, 404)

    def test_box_client_holds_no_credentials(self):
        box = BoxClient(self.client)
        self.assertFalse(hasattr(box, "token"))
        self.assertEqual(box.gateway.descriptor.connection_id, "conn_hohohold_demo")


class FolderPaginationDefenceTests(unittest.TestCase):
    """collect_folder_entries: the marker loop and its guards."""

    def test_two_pages_plus_an_empty_last_page_are_combined(self):
        pages = [
            _page(["a", "b"], next_marker="m1"),
            _page(["c"], next_marker="m2"),
            _page([]),  # empty last page, no next_marker
        ]
        seen = []

        def fetch(path):
            seen.append(path)
            return pages[len(seen) - 1]

        entries = collect_folder_entries(fetch, "fld_inbox")
        self.assertEqual([e["id"] for e in entries], ["a", "b", "c"])
        self.assertEqual(len(seen), 3)
        self.assertIn("marker=m1", seen[1])
        self.assertIn("marker=m2", seen[2])

    def test_empty_first_page_returns_no_entries(self):
        entries = collect_folder_entries(lambda path: _page([]), "fld_inbox")
        self.assertEqual(entries, [])

    def test_null_or_empty_next_marker_ends_the_listing(self):
        for ending in (None, ""):
            payload = {"entries": [{"id": "a", "name": "a.txt", "type": "file"}], "next_marker": ending}
            entries = collect_folder_entries(lambda path: _Payload(payload), "fld_inbox")
            self.assertEqual([e["id"] for e in entries], ["a"], ending)

    def test_cyclic_marker_is_refused(self):
        calls = []

        def fetch(path):
            calls.append(path)
            return _page(["a"], next_marker="m1")

        with self.assertRaises(FolderListingError):
            collect_folder_entries(fetch, "fld_inbox")
        self.assertEqual(len(calls), 2)

    def test_a_marker_returning_to_an_earlier_page_is_refused(self):
        pages = [_page(["a"], "m1"), _page(["b"], "m2"), _page(["c"], "m1")]
        calls = []

        def fetch(path):
            calls.append(path)
            return pages[len(calls) - 1]

        with self.assertRaises(FolderListingError):
            collect_folder_entries(fetch, "fld_inbox")
        self.assertEqual(len(calls), 3)

    def test_duplicate_item_id_across_pages_is_refused(self):
        pages = [_page(["a", "b"], "m1"), _page(["b", "c"])]
        calls = []

        def fetch(path):
            calls.append(path)
            return pages[len(calls) - 1]

        with self.assertRaises(FolderListingError) as ctx:
            collect_folder_entries(fetch, "fld_inbox")
        self.assertIn("'b'", str(ctx.exception))

    def test_duplicate_item_id_inside_one_page_is_refused(self):
        with self.assertRaises(FolderListingError):
            collect_folder_entries(lambda path: _page(["a", "a"]), "fld_inbox")

    def test_malformed_pages_are_refused(self):
        bad_payloads = [
            ["not", "an", "object"],
            {"entries": "nope"},
            {"entries": [42]},
            {"entries": [{"name": "no id"}]},
            {"entries": [{"id": ""}]},
            {"entries": [], "next_marker": 5},
            {"entries": [], "next_marker": ["m"]},
        ]
        for payload in bad_payloads:
            with self.assertRaises(FolderListingError, msg=repr(payload)):
                collect_folder_entries(lambda path, p=payload: _Payload(p), "fld_inbox")
        # a page whose body is not valid JSON is refused the same way
        class _Broken:
            def json(self):
                raise ValueError("Expecting value: line 1 column 1")

        with self.assertRaises(FolderListingError) as ctx:
            collect_folder_entries(lambda path: _Broken(), "fld_inbox")
        self.assertIn("not valid JSON", str(ctx.exception))

    def test_a_middle_page_error_propagates_instead_of_a_partial_listing(self):
        error = GatewayHTTPError(500, "HTTP_500", "boom", "GET", "/folders/fld_inbox/items")
        calls = []

        def fetch(path):
            calls.append(path)
            if len(calls) == 1:
                return _page(["a"], "m1")
            raise error

        with self.assertRaises(GatewayHTTPError):
            collect_folder_entries(fetch, "fld_inbox")
        self.assertEqual(len(calls), 2)

    def test_runaway_pagination_stops_at_the_page_cap(self):
        counter = {"n": 0}

        def fetch(path):
            counter["n"] += 1
            return _page([str(counter["n"])], "m%d" % counter["n"])

        with self.assertRaises(FolderListingError):
            collect_folder_entries(fetch, "fld_inbox", max_pages=4)
        self.assertEqual(counter["n"], 4)

    def test_each_page_still_has_the_response_size_limit(self):
        # page 1 is small; page 2 exceeds the gateway client's per-response limit
        descriptor = load_descriptor()
        calls = {"n": 0}

        def transport(method, url, headers, body, timeout):
            calls["n"] += 1
            if calls["n"] == 1:
                payload = b'{"entries": [{"id": "a", "name": "a.txt", "type": "file"}], "next_marker": "m1"}'
                return 200, {"Content-Type": "application/json"}, payload
            payload = (b'{"entries": [{"id": "b", "name": "' + b"x" * 200 + b'", "type": "file"}]}')
            return 200, {"Content-Type": "application/json"}, payload

        client = GatewayClient(descriptor, transport=transport, allow_offline=True, max_response_bytes=150)
        box = BoxClient(client)
        with self.assertRaises(GatewayHTTPError) as ctx:
            box.list_folder("fld_inbox")
        self.assertEqual(ctx.exception.code, "RESPONSE_TOO_LARGE")
        self.assertEqual(calls["n"], 2)

    def test_invalid_marker_answer_from_the_mock_is_an_error(self):
        local, client, box = make_world()
        with self.assertRaises(GatewayHTTPError) as ctx:
            client.call("GET", items_path("fld_inbox") + "?usemarker=true&limit=1000&marker=bogus")
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(ctx.exception.code, "invalid_marker")


if __name__ == "__main__":
    unittest.main()
