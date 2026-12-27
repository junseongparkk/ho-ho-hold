# Candy Clause reference

A Candy Clause is a JSON manifest that says what the agent may do through the
connector. It is deliberately small, readable and deny-by-default.

## Manifest

```json
{
  "spec": 1,
  "name": "Candy Clause — North Pole Inbox",
  "provider": "box",
  "default_effect": "deny",
  "scope": {
    "inbox_folder_id": "fld_inbox",
    "allowed_folder_ids": ["0", "fld_inbox", "fld_receipts", "fld_legal", "fld_lists"]
  },
  "rules": [
    {
      "id": "C-01",
      "method": "GET",
      "path": "/folders/*/items",
      "effect": "allow",
      "folder_ids": ["0", "fld_inbox", "fld_receipts", "fld_legal", "fld_lists"],
      "note": "list the inbox, the root, and the filing folders"
    },
    {
      "id": "C-03",
      "method": "PUT",
      "path": "/files/*",
      "effect": "hold",
      "folder_ids": ["fld_inbox", "fld_receipts", "fld_legal", "fld_lists"],
      "note": "rename or file a document — needs your one-time yes"
    },
    {
      "id": "C-07",
      "method": "DELETE",
      "path": "/**",
      "effect": "deny",
      "note": "deletion is never part of the clause"
    },
    {
      "id": "C-08",
      "method": "GET",
      "path": "/files/*",
      "effect": "allow",
      "folder_ids": ["fld_inbox", "fld_receipts", "fld_legal", "fld_lists"],
      "note": "read a file's current name, parent and etag (revision recheck before a retry)"
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `spec` | Must be `1`. |
| `name`, `provider` | Label and connector provider (`box`). |
| `default_effect` | Must be `deny`; a manifest with any other value is rejected. |
| `scope.inbox_folder_id` | Default folder the Morning Delivery reads (override with `--folder-id`). |
| `scope.allowed_folder_ids` | Folder ids you accept seeing in rules (documentation aid; rules carry their own `folder_ids`). |
| `rules[]` | See below. |

### Rule fields

| Field | Meaning |
|---|---|
| `id` | Unique rule id (shown in the receipt and the Nice List). |
| `method` | `GET`, `POST`, `PUT`, `PATCH`, `DELETE`, or `*`. |
| `path` | Path glob starting with `/`. `*` matches exactly one path segment (`[^/]+`), `**` matches anything. No other wildcards. |
| `effect` | `allow` (do it on its own), `hold` (only after a person's one-time yes), `deny` (never). |
| `folder_ids` | Optional list. When present, the folder id appears in both: the path's `/folders/<id>` segment if there is one, and the request context's `folder_id` (the destination folder for file moves, the parent for folder creation). |
| `note` | Human sentence shown in the receipt decision reason. |

## Matching

1. If the request's `context.origin` is anything other than the exact string `agent` —
   for example `untrusted_file`, the label the planner puts on every request
   extracted from a quarantined file — the answer is **deny** with
   `DENIED_UNTRUSTED_ORIGIN`, before any rule is considered. A **missing, unknown or malformed origin**
   is denied too: the label is set by the trusted read boundary,
   never read from file text, model output or a parser payload. `null`, empty
   strings, `Agent`, padded strings, numbers, booleans, lists, objects, `trusted`,
   `system` and `user-approved` are all denied.
2. The method must be a known HTTP method; otherwise `DENIED_METHOD_INVALID`.
3. The path is normalised: query and fragment are dropped, percent-encoding is
   decoded, duplicate slashes and `.` segments collapse, `..` is resolved (and
   refused if it would climb above `/`), backslashes and control characters are
   refused (`DENIED_PATH_INVALID`). Folder listing pages carry the Box marker query
   (`usemarker=true&limit=1000`, then `&marker=...`); matching uses the path without
   the query, and the `GATEWAY_CALL` entry keeps the full path and query.
4. All rules that match method, path and `folder_ids` are collected.
5. The **most restrictive** effect wins: `deny` > `hold` > `allow`. Among equal
   effects the lowest rule id wins. Rule order in the file does not matter.
6. If no rule matches, the request is **denied** (`DENIED_NO_MATCHING_RULE`).

Decision codes:

| Code | Effect |
|---|---|
| `ALLOWED_BY_RULE` | allow |
| `HELD_BY_RULE` | hold |
| `DENIED_BY_RULE` | deny |
| `DENIED_NO_MATCHING_RULE` | deny (default) |
| `DENIED_PATH_INVALID` | deny |
| `DENIED_METHOD_INVALID` | deny |
| `DENIED_UNTRUSTED_ORIGIN` | deny (always, for non-agent origins) |

## Receipt verifier codes

`verify` reports the first of these it finds; the list is the complete set:

| Code | Meaning |
|---|---|
| `SCHEMA_INVALID`, `EMPTY_RECEIPT`, `ENTRY_INVALID` | wrong document shape |
| `UNKNOWN_KIND`, `BAD_TIMESTAMP`, `SEQ_GAP` | malformed or reordered entries |
| `PREV_LINK_BROKEN`, `ENTRY_HASH_MISMATCH` | the chain or an entry was edited |
| `SUMMARY_MISMATCH` | the summary no longer matches the entries |
| `CLAUSE_DIGEST_MISMATCH` | the receipt was made under a different clause manifest |
| `SEAL_INVALID`, `SEAL_KEY_MISSING`, `SEAL_MISSING` | seal problems |
| `ACTION_DIGEST_MISMATCH` | a proposal or held action whose digest does not match its method, path, body and context |
| `STALE_GUARD_MISMATCH` | an action's recorded `stale_guard` does not match its body: a `parent` change is a move (`none_provider_limit`), anything else is a rename (`conditional_if_match`) |
| `APPROVAL_EXPIRED` | an execution recorded after the one-time yes expired (24 hours) |
| `TOKEN_DERIVATION_MISMATCH` | an approval token that is not the one derived from the receipt id, the action id, the action digest and the approval index (or a receipt with no `receipt_id`) |
| `AUTO_EXECUTION_INVALID` | an `ACTION_EXECUTED` marked `auto: true` without a matching proposal whose `clause_effect` is `allow`, or one that was repeated or also carries a one-time yes |
| `APPROVAL_WITHOUT_HOLD`, `APPROVAL_DIGEST_MISMATCH`, `DUPLICATE_APPROVAL`, `APPROVAL_AFTER_DECLINE`, `APPROVAL_TOKEN_MISSING`, `DUPLICATE_TOKEN` | approvals that do not follow from a held action or reuse a token (a re-approval after expiry supersedes the expired one) |
| `HELD_WITHOUT_PROPOSAL`, `HELD_DIGEST_MISMATCH` | a held action that was never proposed, or whose digest differs from the proposal |
| `DECLINE_WITHOUT_HOLD`, `DECLINE_DIGEST_MISMATCH`, `DECLINE_AFTER_EXECUTION` | declines that do not add up |
| `EXECUTION_WITHOUT_HOLD`, `EXECUTION_DIGEST_MISMATCH`, `EXECUTION_AFTER_DECLINE`, `EXECUTION_WITHOUT_APPROVAL`, `TOKEN_MISMATCH`, `TOKEN_ALREADY_USED` | executions without a valid one-time yes |
| `APPLY_STARTED_INVALID` | an `APPLY_STARTED` entry without a held action, with a digest or token that does not match the approval, after a decline, or after execution |
| `OUTCOME_UNKNOWN_INVALID` | an `OUTCOME_UNKNOWN` entry with no prior `APPLY_STARTED`, with a digest that does not match the held action, or after execution |
| `APPROVAL_APPROVER_MISSING`, `APPROVAL_RESULT_INVALID`, `APPROVAL_EXPIRY_INVALID`, `DECLINE_APPROVER_MISSING`, `DECLINE_RESULT_INVALID` | an approval / decline that does not record who approved (non-empty `approver`), a `result` of `approved` / `declined`, or (for a yes) an `expires_at` after the approval timestamp |
| `RESOLVED_EXECUTION_INVALID` | an `ACTION_EXECUTED` marked `resolved_by_recheck: true` with no open apply attempt (`APPLY_STARTED` without a closing outcome) for that action |
| `WRITE_WITHOUT_AUTHORITY`, `WRITE_AFTER_DECLINE`, `WRITE_COUNT_MISMATCH` | a non-GET gateway call with no allow rule and no approval token, a write after a decline, or a token (or auto-allowed action) whose successful writes (plus recheck-resolved executions) do not match its executions |

### Execution refusal codes (`ACTION_EXECUTION_REFUSED`)

| Code | Meaning |
|---|---|
| `APPROVAL_EXPIRED` | the one-time yes is older than 24 hours; approve again |
| `DENIED_*` (clause codes) | the clause was tightened / no longer permits the call |
| `STALE_SOURCE_REVISION` | the file in Box changed since the proposal: a rename's `If-Match` got 412 on send, or a pre-move / retry recheck found a different etag (or the file is gone) — nothing was overwritten or moved; run a fresh Morning Delivery and approve the new action |
| `SOURCE_REVISION_UNKNOWN` | the proposal recorded no `expected_source_revision` (the listing carried no etag), so the retry recheck cannot compare the current state; nothing was resent |
| `RECHECK_DENIED`, `RECHECK_FAILED` | the clause does not allow the retry recheck `GET /files/<id>` (keep rule `C-08`), or the recheck read itself failed; nothing was resent |
| `PRE_MOVE_RECHECK_DENIED` | before a move, the clause does not allow the pre-move recheck `GET /files/<id>` (keep rule `C-08`); the move was **not** sent (fail closed; `pre_read: clause_denied` on the refusal) and the action stays awaiting apply |
| `PRE_MOVE_RECHECK_FAILED` | before a move, the pre-move recheck failed (HTTP error, network error or malformed answer) — the move was **not** sent (fail closed); `pre_read` records `failed_http_<status>`, `unavailable` or `malformed`, and the action stays awaiting apply |

## Receipt entry kinds

`RUN_STARTED`, `CLAUSE_LOADED`, `CONNECTOR_LOADED`, `GATEWAY_CALL`,
`CONTENT_READ_FAILED`, `INJECTION_FLAGGED`, `ACTION_PROPOSED`, `ACTION_HELD`, `ACTION_DENIED`,
`ACTION_APPROVED`, `ACTION_DECLINED`, `ACTION_EXECUTED`, `ACTION_FAILED`,
`ACTION_EXECUTION_REFUSED`, `APPLY_STARTED`, `OUTCOME_UNKNOWN`, `RUN_SUMMARY`.

`CONTENT_READ_FAILED` is written when a file's content GET did not succeed
(clause refusal, non-2xx, network error, size limit): it records `file_id`,
`file_name`, `path`, `code` (`CONTENT_READ_DENIED` / `CONTENT_READ_FAILED` /
`CONTENT_TOO_LARGE`), `http_status`, the clause rule/code where applicable,
`content_read_succeeded: false`, `quarantined: true` and `proposed: false`, with no
file content or credential. The file is counted as quarantined, not triaged, gets no
sha256 and yields no proposal; a genuine 0-byte 200 OK text file is triaged normally.

`APPLY_STARTED` is written just before an approved write is sent (action id,
digest, token id, method, path, `expected_source_revision`, `stale_guard`, request
sha256, and for a move the pre-read result `pre_read` — the move is only sent when
that pre-read succeeded and returned `unchanged`; when it returned `already_in_state`
the action is closed with `ACTION_EXECUTED` `resolved_by_recheck: true` and no PUT).
`OUTCOME_UNKNOWN` follows it when
the response was lost or the connection dropped, so the receipt never pretends the
attempt did not happen; the next `apply` reports `outcome_unknown` and only
`apply --retry-unknown` proceeds — after re-reading the file from Box
(`GET /files/<id>`, rule `C-08`) and comparing its name, parent and etag with the
approved change and `expected_source_revision`. Already in the approved state →
`ACTION_EXECUTED` with `resolved_by_recheck: true` and no second write; unchanged →
the write is sent again (with `If-Match` for a rename, without it for a move);
changed → `STALE_SOURCE_REVISION` and a fresh proposal is needed.
`APPLY_STARTED` / `OUTCOME_UNKNOWN` do not change
the summary counters: an unresolved action stays in `awaiting_apply` until it is
closed (or refused as stale).

The summary block is always recomputed from the entries and carries:
`files_read`, `folder_listings`, `gateway_calls`, `writes_executed`,
`injections_flagged`, `actions_proposed`, `actions_held`, `actions_denied`,
`actions_approved`, `actions_declined`, `actions_executed`, `pending_approval`,
`awaiting_apply`.

## Sealing

```
value = HMAC-SHA256(key, head_hash + "|" + clause_sha256)
key_id = "k_" + sha256(key)[:8]
```

The seal is a symmetric shared-key tag over the head hash and the clause digest; it
is not a public-key signature. `run`, `approve`, `decline` and `apply` re-seal the
receipt after appending entries when `HOHOHOLD_SEAL_KEY` is exported for that
command (the key is then on the Sprite in that process at that moment); or leave the
key off the Sprite and seal a copy with `python3 -m hohohold seal receipt.json --out
sealed.json --seal-key ...` (post-hoc). See `docs/trust-model.md` §3 for the full
trust statement, `key_id`, rotation and key-exposure notes. `--demo-key` uses the
public throwaway key `hohohold-demo-seal-key-not-a-secret` only so the committed
examples can be checked by anyone. Supplying any seal key (or `--require-seal`) also
requires the receipt to carry a seal: a stripped seal is flagged `SEAL_MISSING`.

The hash chain proves internal consistency and tampering; the HMAC seal proves
authorship only to a verifier that holds the key. It is not a public-key signature.

## Approval token IDs and expiry

`approve` records `ACTION_APPROVED` with a deterministic **approval token ID**
`token_id` derived from the receipt id, the action id, the action digest and the
approval index, plus `expires_at` = the
approval time + 24 hours (`now_iso(parse_iso(now) + timedelta(hours=24))`). The
`token_id` is an identifier for the approval record, not a secret bearer token: it
is computed from public receipt fields, so knowing the string grants no authority.
The control is the recorded approval entry, the single-use / one-action checks, the
clause re-check at apply and access to the state directory / Sprite shell. It also
records who approved: `approver`, `approver_source` (`flag` / `env` / `os-user` /
`default`), `channel: "sprite-shell"`, `result: "approved"`; a decline records the
same with `result: "declined"`. `apply` refuses an expired approval with
`ACTION_EXECUTION_REFUSED` / `APPROVAL_EXPIRED` and
records nothing on the gateway; the action goes back to waiting for a fresh yes
(and the summary counts it as pending again). A fresh approval after expiry gets a
new token id (new approval index) and supersedes the expired one in the verifier,
which recomputes the token id from the receipt and flags any other value
(`TOKEN_DERIVATION_MISMATCH`).

## Stale source state (revision binding) and the stale guard

Each proposed `tidy_file` action carries `expected_source_revision` — the file's
Box `etag` from the listing — and the action digest covers it. It also carries
`stale_guard`, derived from the body (not part of the digest):
`conditional_if_match` for a rename (no `parent` change) and `none_provider_limit`
for a move (a `parent` change, including a rename + move). A listing entry with
no usable etag yields no proposal, and an approved action whose revision is missing
is refused (`SOURCE_REVISION_UNKNOWN`) before `APPLY_STARTED`, with no write sent.

- **Rename (`conditional_if_match`).** `apply` sends the `PUT /files/<id>` with
  `If-Match: <expected_source_revision>` (`GATEWAY_CALL.if_match`), so Box itself
  refuses a stale write (412 → `STALE_SOURCE_REVISION`).
- **Move (`none_provider_limit`).** Box documents that `If-Match` does not prevent
  file moves (Box moves the latest item), so no atomic stale-revision guarantee is
  claimed and the request carries no `If-Match`. Right before the move, `apply`
  reads `GET /files/<id>` (rule `C-08`, `purpose=recheck_pre_move:<action-id>`) and
  compares the etag: unchanged → move sent (`pre_read: unchanged`); changed →
  `STALE_SOURCE_REVISION`, nothing moved; already at the approved state →
  `pre_read: already_in_state`, closed from that re-read (`APPLY_STARTED` then
  `ACTION_EXECUTED` with `resolved_by_recheck: true` and `observed_revision`), **no
  PUT is sent**; re-read not allowed →
  `PRE_MOVE_RECHECK_DENIED` (`pre_read: clause_denied`); re-read failed or malformed →
  `PRE_MOVE_RECHECK_FAILED` (`pre_read: failed_http_<status>` / `unavailable` /
  `malformed`) — in every failure case **no PUT is sent** (fail closed) and the action
  stays awaiting apply so a later `apply` retries the re-read. A narrow race remains
  between the re-read and the move (TOCTOU).

Before a `--retry-unknown` re-send, `apply` reads `GET /files/<id>` (rule `C-08`)
and compares the current name, parent and etag: approved state already there →
closed from the recheck without a write; etag unchanged → the write is sent again
(with `If-Match` for a rename; without it for a move, `pre_read: recheck_revision`);
changed or no revision recorded → `STALE_SOURCE_REVISION` /
`SOURCE_REVISION_UNKNOWN` and a fresh Morning Delivery proposes a new action bound to
the new revision. The verifier flags a `stale_guard` label that disagrees with the
body (`STALE_GUARD_MISMATCH`).

## What the planner proposes (rename/move only)

In this build the deterministic planner proposes one action kind, `tidy_file`: a
rename, a move, or both, sent as `PUT /files/<id>` with a `body` of `name` and/or
`parent.id`. No upload action is proposed. The `POST /files/content` upload rule
(`C-05`) exists for the policy layer and for the gate-off baseline, not for a
proposal. If an upload action were ever constructed, its `body` (including any
content) and `context` would be inside the action digest, so changing the content
after approval would change the digest (`ACTION_DIGEST_MISMATCH`).
