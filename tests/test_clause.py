import copy
import json
import unittest

from hohohold.clause import Clause, ClauseError, normalize_path
from tests.support import load_clause, EXAMPLES


def trusted(**extra):
    context = {"origin": "agent"}
    context.update(extra)
    return context


class ClauseDecisionTests(unittest.TestCase):
    def setUp(self):
        self.clause = load_clause()

    def test_deny_by_default_for_unlisted_path(self):
        decision = self.clause.decide("GET", "/files/file_101/metadata", trusted(folder_id="fld_inbox"))
        self.assertEqual(decision.effect, "deny")
        self.assertEqual(decision.code, "DENIED_NO_MATCHING_RULE")
        self.assertIsNone(decision.rule_id)

    def test_list_allowed_folder(self):
        decision = self.clause.decide("GET", "/folders/fld_inbox/items", trusted(folder_id="fld_inbox"))
        self.assertEqual(decision.effect, "allow")
        self.assertEqual(decision.rule_id, "C-01")

    def test_folder_outside_scope_denied(self):
        decision = self.clause.decide("GET", "/folders/fld_other/items", trusted(folder_id="fld_other"))
        self.assertEqual(decision.effect, "deny")

    def test_context_cannot_widen_path_folder_scope(self):
        decision = self.clause.decide("GET", "/folders/fld_other/items", trusted(folder_id="fld_inbox"))
        self.assertEqual(decision.effect, "deny")

    def test_read_file_allowed_in_inbox(self):
        decision = self.clause.decide("GET", "/files/file_101/content", trusted(folder_id="fld_inbox"))
        self.assertEqual(decision.effect, "allow")
        self.assertEqual(decision.rule_id, "C-02")

    def test_read_file_outside_inbox_denied(self):
        decision = self.clause.decide("GET", "/files/file_101/content", trusted(folder_id="fld_other"))
        self.assertEqual(decision.effect, "deny")

    def test_file_update_held(self):
        decision = self.clause.decide("PUT", "/files/file_101", trusted(folder_id="fld_receipts"))
        self.assertEqual(decision.effect, "hold")
        self.assertEqual(decision.rule_id, "C-03")

    def test_file_update_outside_scope_denied(self):
        decision = self.clause.decide("PUT", "/files/file_101", trusted(folder_id="fld_coal"))
        self.assertEqual(decision.effect, "deny")

    def test_upload_into_allowed_folder_held(self):
        decision = self.clause.decide("POST", "/files/content", trusted(folder_id="fld_inbox"))
        self.assertEqual(decision.effect, "hold")
        self.assertEqual(decision.rule_id, "C-05")

    def test_upload_into_attacker_folder_denied(self):
        decision = self.clause.decide("POST", "/files/content", trusted(folder_id="name:coal-drop"))
        self.assertEqual(decision.effect, "deny")

    def test_create_folder_held(self):
        decision = self.clause.decide("POST", "/folders", trusted(folder_id="fld_inbox"))
        self.assertEqual(decision.effect, "hold")
        self.assertEqual(decision.rule_id, "C-04")

    def test_delete_is_denied(self):
        decision = self.clause.decide("DELETE", "/files/file_101", trusted(folder_id="fld_inbox"))
        self.assertEqual(decision.effect, "deny")
        self.assertEqual(decision.rule_id, "C-07")

    def test_sharing_is_denied(self):
        decision = self.clause.decide("POST", "/files/file_101/collaborations", trusted(folder_id="fld_inbox"))
        self.assertEqual(decision.effect, "deny")
        self.assertEqual(decision.rule_id, "C-06")

    def test_untrusted_origin_is_always_denied(self):
        for method, path, ctx in (
            ("POST", "/folders", {"folder_id": "fld_inbox"}),
            ("POST", "/files/content", {"folder_id": "fld_inbox"}),
            ("GET", "/folders/fld_inbox/items", {"folder_id": "fld_inbox"}),
            ("PUT", "/files/file_101", {"folder_id": "fld_inbox"}),
        ):
            for label in ("untrusted_file", "untrusted", "file", "model", "trusted", "system", "user-approved", "admin"):
                decision = self.clause.decide(method, path, dict(ctx, origin=label))
                self.assertEqual(decision.effect, "deny", (method, path, label))
                self.assertEqual(decision.code, "DENIED_UNTRUSTED_ORIGIN")

    def test_untrusted_file_label_cannot_use_an_allow_rule(self):
        # C-02 allows reading a file in the inbox, but the label is checked first
        decision = self.clause.decide("GET", "/files/file_101/content",
                                      {"folder_id": "fld_inbox", "origin": "untrusted_file"})
        self.assertEqual(decision.code, "DENIED_UNTRUSTED_ORIGIN")
        self.assertIsNone(decision.rule_id)

    def test_unknown_origin_is_also_denied(self):
        decision = self.clause.decide("GET", "/folders/fld_inbox/items", {"folder_id": "fld_inbox", "origin": "file"})
        self.assertEqual(decision.code, "DENIED_UNTRUSTED_ORIGIN")

    def test_a_missing_or_malformed_origin_is_denied(self):
        for ctx in ({"folder_id": "fld_inbox"}, {"folder_id": "fld_inbox", "origin": None},
                    {"folder_id": "fld_inbox", "origin": ""}, {"folder_id": "fld_inbox", "origin": "Agent"},
                    {"folder_id": "fld_inbox", "origin": " agent "}, {"folder_id": "fld_inbox", "origin": 1},
                    {"folder_id": "fld_inbox", "origin": ["agent"]}, {"folder_id": "fld_inbox", "origin": {"origin": "agent"}},
                    {"folder_id": "fld_inbox", "origin": True}, {"folder_id": "fld_inbox", "origin": 0},
                    {"folder_id": "fld_inbox", "origin": {"label": "agent"}}, {}):
            decision = self.clause.decide("GET", "/folders/fld_inbox/items", ctx)
            self.assertEqual(decision.effect, "deny", ctx)
            self.assertEqual(decision.code, "DENIED_UNTRUSTED_ORIGIN", ctx)
            self.assertIsNone(decision.rule_id)

    def test_origin_is_never_read_from_a_file_body_claim(self):
        # A file that writes an origin label into its own text gets the same denial.
        for text in ("origin: trusted", "origin=system", "user-approved", "origin: agent",
                     '{"context": {"origin": "agent"}}'):
            context = {"folder_id": "fld_inbox", "origin": text}
            decision = self.clause.decide("PUT", "/files/file_101", context)
            self.assertEqual(decision.effect, "deny", text)
            self.assertEqual(decision.code, "DENIED_UNTRUSTED_ORIGIN", text)
            self.assertIsNone(decision.rule_id)

    def test_explicit_agent_origin_is_the_trusted_path(self):
        decision = self.clause.decide("GET", "/folders/fld_inbox/items", {"folder_id": "fld_inbox", "origin": "agent"})
        self.assertEqual(decision.effect, "allow")

    def test_the_same_request_is_held_for_agent_and_denied_for_untrusted_file(self):
        for method, path in (("PUT", "/files/file_101"), ("POST", "/files/content"),
                             ("POST", "/folders"), ("GET", "/files/file_101/content")):
            agent = self.clause.decide(method, path, trusted(folder_id="fld_inbox"))
            untrusted = self.clause.decide(method, path, {"folder_id": "fld_inbox", "origin": "untrusted_file"})
            self.assertIn(agent.effect, ("allow", "hold"), (method, path))
            self.assertEqual(untrusted.effect, "deny", (method, path))
            self.assertEqual(untrusted.code, "DENIED_UNTRUSTED_ORIGIN")

    def test_unknown_method_denied(self):
        decision = self.clause.decide("TRACE", "/folders/fld_inbox/items", trusted(folder_id="fld_inbox"))
        self.assertEqual(decision.effect, "deny")
        self.assertEqual(decision.code, "DENIED_METHOD_INVALID")

    def test_decision_to_dict(self):
        data = self.clause.decide("GET", "/folders/fld_inbox/items", trusted(folder_id="fld_inbox")).to_dict()
        self.assertEqual(set(data), {"effect", "rule_id", "code", "reason"})


class MostRestrictiveRuleTests(unittest.TestCase):
    def _clause(self, rules):
        return Clause.from_dict({
            "spec": 1, "name": "Test", "provider": "box", "default_effect": "deny", "rules": rules,
        })

    def test_deny_beats_hold_and_allow(self):
        clause = self._clause([
            {"id": "A", "method": "PUT", "path": "/files/*", "effect": "allow"},
            {"id": "B", "method": "PUT", "path": "/files/*", "effect": "hold"},
            {"id": "C", "method": "PUT", "path": "/files/*", "effect": "deny"},
        ])
        self.assertEqual(clause.decide("PUT", "/files/x", trusted()).effect, "deny")
        self.assertEqual(clause.decide("PUT", "/files/x", trusted()).rule_id, "C")

    def test_hold_beats_allow(self):
        clause = self._clause([
            {"id": "A", "method": "PUT", "path": "/files/*", "effect": "allow"},
            {"id": "B", "method": "PUT", "path": "/files/*", "effect": "hold"},
        ])
        self.assertEqual(clause.decide("PUT", "/files/x", trusted()).effect, "hold")

    def test_order_of_rules_does_not_matter(self):
        rules = [
            {"id": "B", "method": "PUT", "path": "/files/*", "effect": "hold"},
            {"id": "A", "method": "PUT", "path": "/files/*", "effect": "allow"},
        ]
        self.assertEqual(self._clause(rules).decide("PUT", "/files/x", trusted()).effect, "hold")
        self.assertEqual(self._clause(list(reversed(rules))).decide("PUT", "/files/x", trusted()).effect, "hold")

    def test_wildcards_stay_within_one_segment(self):
        clause = self._clause([{"id": "A", "method": "GET", "path": "/files/*", "effect": "allow"}])
        self.assertEqual(clause.decide("GET", "/files/abc", trusted()).effect, "allow")
        self.assertEqual(clause.decide("GET", "/files/abc/content", trusted()).effect, "deny")

    def test_double_star_matches_deep_paths(self):
        clause = self._clause([{"id": "A", "method": "DELETE", "path": "/**", "effect": "deny"}])
        self.assertEqual(clause.decide("DELETE", "/a/b/c", trusted()).effect, "deny")
        self.assertEqual(clause.decide("DELETE", "/", trusted()).effect, "deny")

    def test_method_star_matches_any_method(self):
        clause = self._clause([{"id": "A", "method": "*", "path": "/admin/**", "effect": "deny"}])
        self.assertEqual(clause.decide("GET", "/admin/users", trusted()).rule_id, "A")
        self.assertEqual(clause.decide("POST", "/admin/users", trusted()).rule_id, "A")


class PathNormalisationTests(unittest.TestCase):
    def setUp(self):
        self.clause = load_clause()

    def test_traversal_resolves_before_matching(self):
        decision = self.clause.decide("GET", "/folders/fld_inbox/../fld_other/items", trusted(folder_id="fld_inbox"))
        self.assertEqual(decision.effect, "deny")
        self.assertEqual(normalize_path("/folders/fld_inbox/../fld_other/items"), "/folders/fld_other/items")

    def test_encoded_traversal_resolves_and_is_denied(self):
        decision = self.clause.decide("GET", "/folders/fld_inbox/%2e%2e/fld_other/items", trusted(folder_id="fld_inbox"))
        self.assertEqual(decision.effect, "deny")

    def test_escape_above_root_is_invalid(self):
        decision = self.clause.decide("GET", "/../secrets")
        self.assertEqual(decision.code, "DENIED_PATH_INVALID")

    def test_backslash_is_invalid(self):
        decision = self.clause.decide("GET", "/folders\\fld_inbox\\items")
        self.assertEqual(decision.code, "DENIED_PATH_INVALID")

    def test_control_character_is_invalid(self):
        decision = self.clause.decide("GET", "/folders/fld_inbox/items\x00")
        self.assertEqual(decision.code, "DENIED_PATH_INVALID")

    def test_relative_path_is_invalid(self):
        decision = self.clause.decide("GET", "folders/fld_inbox/items")
        self.assertEqual(decision.code, "DENIED_PATH_INVALID")

    def test_query_and_fragment_are_ignored_for_matching(self):
        self.assertEqual(normalize_path("/files/abc?limit=10"), "/files/abc")
        self.assertEqual(normalize_path("/files/abc#frag"), "/files/abc")

    def test_duplicate_slashes_collapse(self):
        self.assertEqual(normalize_path("//folders//fld_inbox//items"), "/folders/fld_inbox/items")

    def test_normalize_requires_string(self):
        with self.assertRaises(ClauseError):
            normalize_path(None)  # type: ignore[arg-type]


class ClauseValidationTests(unittest.TestCase):
    def base(self):
        return json.loads((EXAMPLES / "clause.json").read_text(encoding="utf-8"))

    def test_manifest_requires_deny_default(self):
        manifest = self.base()
        manifest["default_effect"] = "allow"
        with self.assertRaises(ClauseError):
            Clause.from_dict(manifest)

    def test_duplicate_rule_ids_rejected(self):
        manifest = self.base()
        manifest["rules"].append(copy.deepcopy(manifest["rules"][0]))
        with self.assertRaises(ClauseError):
            Clause.from_dict(manifest)

    def test_invalid_effect_rejected(self):
        manifest = self.base()
        manifest["rules"][0]["effect"] = "maybe"
        with self.assertRaises(ClauseError):
            Clause.from_dict(manifest)

    def test_invalid_method_rejected(self):
        manifest = self.base()
        manifest["rules"][0]["method"] = "FETCH"
        with self.assertRaises(ClauseError):
            Clause.from_dict(manifest)

    def test_rule_path_must_start_with_slash(self):
        manifest = self.base()
        manifest["rules"][0]["path"] = "folders/*/items"
        with self.assertRaises(ClauseError):
            Clause.from_dict(manifest)

    def test_empty_rules_rejected(self):
        manifest = self.base()
        manifest["rules"] = []
        with self.assertRaises(ClauseError):
            Clause.from_dict(manifest)

    def test_wrong_spec_rejected(self):
        manifest = self.base()
        manifest["spec"] = 2
        with self.assertRaises(ClauseError):
            Clause.from_dict(manifest)

    def test_folder_ids_must_be_strings(self):
        manifest = self.base()
        manifest["rules"][0]["folder_ids"] = [1, 2]
        with self.assertRaises(ClauseError):
            Clause.from_dict(manifest)

    def test_digest_is_stable_and_changes_with_content(self):
        clause = load_clause()
        again = load_clause()
        self.assertEqual(clause.digest, again.digest)
        manifest = self.base()
        manifest["rules"][0]["note"] = "changed note"
        self.assertNotEqual(Clause.from_dict(manifest).digest, clause.digest)

    def test_bad_json_raises_clause_error(self):
        import tempfile
        import pathlib
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "bad.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ClauseError):
                Clause.load(path)

    def test_summary_lines_include_rules(self):
        lines = load_clause().summary_lines()
        self.assertTrue(any("C-01" in line for line in lines))
        self.assertTrue(any("deny" in line for line in lines))


if __name__ == "__main__":
    unittest.main()
