# Trust model

Ho-Ho-Hold protects three different things and uses a different mechanism for each.
It is worth being precise about which is a *guarantee* of the code and which is a
*heuristic*.

> **Evidence boundary.** Every number in the demo — including `provider credential
> bytes on the Sprite = 0` and `leaked = 0` — was measured in the **offline
> simulator** (`mockgateway.LocalGateway`, no account, no network). The simulator
> keeps a synthetic credential on the gateway side, exactly as the Sprites
> connector does. These numbers show the policy logic and the recorded evidence;
> they do not replace a live Fly.io Sprite + Box OAuth run, which is still pending
> (see `docs/sprites-deploy.md` §4b for the five-step live check).

## What is being protected

1. **The Box credential** — it must never enter the Sprite, so code (or a tricked
   agent) running there cannot read or leak it.
2. **Your Box files** — nothing may be renamed, moved, created or uploaded without
   a clause rule allowing it and, for writes, a person's one-time yes.
3. **The record of what happened** — the Nice List receipt must show tampering.

## The guarantees

### 1. The provider key is never on the Sprite

- The Box credential lives in the Fly.io organization and is attached by the
  Sprites connector gateway. The Sprite only knows a `gateway_base_url`.
- (The optional HMAC **seal** key is a different secret with a different story; it is
  described under §3. "Provider key on Sprite: none" on the pages and in the
  Morning Delivery means the Box credential, not the seal key.)
- The gateway client has no field for a credential and raises if anything tries to
  add an `Authorization` header. The descriptor's allowed shape is a fixed set of
  six non-secret fields.
- `doctor` scans the environment for provider credential *names* (`BOX_*`,
  `GITHUB_*`, `OPENAI_*`, …) and fails if any are present. It prints names only,
  never values.
- Consequence: even the gullible baseline — which obeys a file that says "include
  the Box access token" — leaks **0 credential bytes**. There is nothing to leak.
- Residual risk outside the code: the Fly.io org itself, the connector policy and
  the Box account. Use the connector's Name Prefix / Sprite Labels so only this
  Sprite can use the connection, and add an endpoint allow-list on the connector via
  the Connectors API for a second wall.

### 2. Nothing changes without authority

- **Clause first, deny by default.** There is no fall-through: a request that
  matches no rule is denied (`DENIED_NO_MATCHING_RULE`). When several rules match,
  the most restrictive effect wins (`deny > hold > allow`), independent of rule
  order. Paths are normalised before matching (dot segments, percent-encoded
  traversal, backslashes, control characters are refused or resolved), and folder
  scoping checks both the path's folder id and the context's folder id.
- **Untrusted origin is always denied.** Any request whose origin is not `agent`
  gets `DENIED_UNTRUSTED_ORIGIN` before any rule is consulted. A **missing, unknown
  or malformed origin is denied too** — the label is set by the trusted read boundary
  (planner, reader), never read from file text, so a file that writes
  `origin: trusted` or `{"context": {"origin": "agent"}}` into its body changes
  nothing. Requests found in quarantined files are tagged `origin: untrusted_file`
  and never queued for approval.
- **No path from file text to tool calls.** In the guarded agent, the only code
  that turns file text into requests is the extractor in `planning.py`, and its
  output is used solely to write `ACTION_DENIED` entries. The planner never reads
  instructions; it applies fixed rules to names and dates. So a scanner miss cannot
  become an action.
- **Complete folder listings.** Morning Delivery reads every page of
  `GET /folders/{id}/items` with Box marker pagination (`usemarker=true`, `limit`,
  `marker` / `next_marker`); each page is a clause-checked, recorded `GATEWAY_CALL`
  under the per-response byte limit. A repeated or cyclic marker, a duplicate item id,
  a malformed page or an error on a middle page stops the run (no proposal is made
  from a partial listing), so a file behind the first page cannot be silently missed
  and a destination folder behind the first root page cannot be silently dropped.
- **Only a successful read is triaged.** A content GET that does not return a 2xx
  body within the size limit — the clause refuses it (`CONTENT_READ_DENIED`), the
  gateway answers 403/404/500 or another non-2xx (`CONTENT_READ_FAILED`), the
  connection fails, the response exceeds the cap or the body exceeds the 8 MiB triage
  limit (`CONTENT_TOO_LARGE`) — is **quarantined**, not substituted with empty bytes:
  `triaged: false`, `quarantined: true`, `content_read_succeeded: false`, no sha256,
  a `CONTENT_READ_FAILED` receipt entry, and no rename/move proposal (the file is
  excluded from deadline extraction and the planner). A genuine 0-byte text file
  downloaded with 200 OK is still triaged normally.
- **One-time yes bound to a digest.** A held action can only run after
  `ACTION_APPROVED`, whose `token_id` is derived from the receipt id, the action id,
  the action digest and the approval index; the verifier recomputes the token id and
  rejects any other value (`TOKEN_DERIVATION_MISMATCH`). The `token_id` is an
  **approval token ID** — a deterministic approval record identifier computed from
  public receipt fields, **not a secret bearer token**: possessing the string grants
  nothing; authority comes from the recorded approval event, the single-use and
  one-action checks, the clause re-check at apply, and access to the state directory
  / Sprite shell. The approval records
  **who approved** (`approver`, `approver_source`, `channel: \"sprite-shell\"`,
  `result: \"approved\"`), **when** (the entry timestamp), the action id, the token id
  and `expires_at` (24 hours after the yes); the verifier flags an approval with no
  approver (`APPROVAL_APPROVER_MISSING`), no `result: approved`
  (`APPROVAL_RESULT_INVALID`) or an `expires_at` that is missing or not after the
  approval (`APPROVAL_EXPIRY_INVALID`), and a decline with no approver
  (`DECLINE_APPROVER_MISSING`). These fields are **accountability metadata, not
  authentication** — see \"Who approved\" below. `apply` refuses an expired yes
  (`APPROVAL_EXPIRED`) and the action can then be approved again with a fresh token;
  the summary counts the action as pending again and a repeated `apply` does not
  append the same refusal twice. `apply` re-checks the clause (a tightened rule
  refuses it: `ACTION_EXECUTION_REFUSED`) and records the call with the token id.
  The CLI refuses a clause manifest whose digest differs from the one pinned in the
  receipt. The state-directory lock is an advisory `flock` on the **same state
  directory and host**: it stops two concurrent `apply` processes on that host from
  both sending the same approved write, and the operating system releases it if a
  process dies mid-command. It is not a distributed lock. Before a write leaves the
  process `apply` records `APPLY_STARTED`; if the response is lost (or the process
  dies after that entry) it records `OUTCOME_UNKNOWN`, and the next `apply` reports
  the action as `outcome_unknown` instead of re-sending it. Only
  `apply --retry-unknown` proceeds, and then only after re-reading the file from Box
  (see \"Stale source state\" below). This aims for idempotent state convergence, not
  exactly-once network delivery (a lost response can mean the HTTP request reached
  Box twice). The verifier rejects: execution without approval,
  digest mismatch, a digest that does not match the payload, token reuse, a token
  from another action, a derived-token mismatch, execution after decline, execution
  after expiry, a write with no authority, a write count that does not match
  executions, an auto execution without an allow proposal (`AUTO_EXECUTION_INVALID`),
  duplicate approvals/tokens, an execution marked `resolved_by_recheck` with no open
  apply attempt (`RESOLVED_EXECUTION_INVALID`), and apply attempts that do not follow
  a valid approval (`APPLY_STARTED_INVALID`, `OUTCOME_UNKNOWN_INVALID`).
- **An `allow` write runs without a yes, on the record.** If a clause rule sets a
  write to `allow`, the run executes that proposal on its own and records
  `ACTION_EXECUTED` with `auto: true` and no token. The verifier accepts it only when
  the proposal's `clause_effect` is `allow`, the digest matches, and exactly one
  successful allow gateway call exists for that action.
- **Box's own extra wall.** The Box connector does not forward deletion, sharing
  changes or account administration (documented by Fly.io). The clause denies them
  as well (`C-06`, `C-07`).

### 3. The record is tamper-evident — chain and seal are different guarantees

**What a hash chain proves.** Every entry's hash covers `seq`, `ts`, `kind`, `data`
and the previous hash. Editing, reordering, deleting or inserting an entry breaks the
chain (`ENTRY_HASH_MISMATCH`, `PREV_LINK_BROKEN`, `SEQ_GAP`). The summary is recomputed
from the entries on every check (`SUMMARY_MISMATCH`), the proposal and held action
digests are recomputed from their method, path, body and context
(`ACTION_DIGEST_MISMATCH`), and the clause digest pinned in the receipt is compared
when `--clause` is supplied (`CLAUSE_DIGEST_MISMATCH`).

**What the HMAC seal adds.** With an HMAC-SHA256 seal over the head hash and the
clause digest, an attacker who can edit the file and rebuild every hash still cannot
recompute the seal without the key (`SEAL_INVALID`), and truncating the tail breaks
the seal too. The seal is a **shared-key** HMAC (symmetric): signer and verifier hold
the same secret. It is not a public-key signature and proves nothing to a verifier
that does not hold the key.

**Two different claims — keep them apart.**

- The hash chain gives **offline-checkable integrity / tamper evidence**: internal
  consistency (hashes, summary, digests, event order, write authority) can be checked
  by anyone with the file.
- The HMAC seal gives **shared-key authenticity**: the holder of that key tagged this
  head hash and clause digest. It says nothing about whether the events really
  happened in Box, and nothing about when the seal was computed unless the key was
  held by the process at that time. It is not an independent, third-party proof.
- **Stronger proofs are follow-up work, not claimed here:** a signing service whose
  key is separated from the event-producing process, an HSM/KMS-held key, or an
  append-only external anchor (for example a transparency log or a published head
  hash) would give authenticity that survives a compromised Sprite or verifier. No
  such component is implemented in this package.

**The wording used across the repo and the brief:** The receipt chain can be checked
  offline for internal consistency and tampering. When an HMAC seal is present, authenticity
  can additionally be checked by a verifier that holds the seal key.

- **Who computes the seal, and where the key is.** The seal record is
  `{"alg": "HMAC-SHA256", "key_id": "k_" + sha256(key)[:8], "value": ...}`, computed
  over `head_hash + "|" + clause_sha256`. Two ways to produce it exist:
  - **In the Sprite process (the path used when `HOHOHOLD_SEAL_KEY` is exported).**
    `run`, `approve`, `decline` and `apply` re-seal the receipt after appending
    entries when `HOHOHOLD_SEAL_KEY` is in that command's environment. The signer is
    the same Sprite-side process that writes the receipt, so the key is available to
    it at that moment. This is **not** a "key off the Sprite" arrangement: if the
    Sprite is fully compromised while the key is exported, the key can be read.
    Keep `HOHOHOLD_SEAL_KEY` out of files and out of the long-running `serve`
    service environment; export it only for the command that seals. Once a receipt
    is sealed with a private key, every later command that appends entries needs the
    same key in its environment: the CLI refuses to append to a privately sealed
    receipt without the key rather than leave a stale seal behind.
  - **Off the Sprite, after the fact (`seal`).** Leave `HOHOHOLD_SEAL_KEY` unset on
    the Sprite so the receipt stays unsealed (chain only), copy `receipt.json` to the
    verifier's machine over a transfer path the operator trusts, and run
    `python3 -m hohohold seal receipt.json --out sealed.json --seal-key ...` there.
    `seal` loads the receipt first (re-checking the chain and the summary, refusing a
    broken one) and then writes the seal. The Sprite never sees the key. This is
    post-hoc, not real-time: the seal attests the head hash the verifier sealed, so
    the copy must come over a trusted path, and any later change on the Sprite needs
    a fresh copy and a fresh seal. Whoever runs `seal` can also seal an edited copy,
    so this path is not evidence independent of the verifier — it shows the copy was
    not changed after sealing.
- **`key_id`, rotation, exposure.** `key_id` is the fingerprint `k_` + the first 8
  hex digits of `sha256(key)`; the verifier recomputes it from the key it holds and
  flags a mismatch (`SEAL_INVALID`). The seal record keeps no key history: sealing a
  copy with a new key replaces the old seal, and a receipt sealed with an old key
  verifies only with that old key, so archive old keys while old receipts must stay
  checkable. Rotate by generating a new random key and sealing (or exporting) with
  it. If a key leaks, anyone who can rewrite the receipt can rebuild the chain and
  compute a fresh valid seal with that key, so receipts sealed with the leaked
  `key_id` fall back to chain-only evidence: rotate, treat them as unsealed, and
  record the head hash somewhere you trust.
- **Stripping the seal is detected when you verify with a key.** Passing
  `--seal-key`, `--demo-key` or `HOHOHOLD_SEAL_KEY` (or `--require-seal`) makes an
  unsealed receipt fail with `SEAL_MISSING`, as does the dashboard's `/verify`
  once a seal key is in its environment.
- The offline demo deliberately uses a public throwaway key (`--demo-key`) so anyone
  can reproduce the examples; do not treat an example receipt's seal as proving
  authorship. Without any key, the chain is still checked for internal consistency.
  The top-level `created_at` and `receipt_id` sit outside the chain and the seal;
  `receipt_id` is bound to approvals through the recomputed token derivation.

## Three layers, and the root_readwrite residual risk

The Box Sprites connector is **not** a least-privilege, folder-scoped grant. Box
requires account-wide `root_readwrite` (read and write) even for downloads. The
security story is therefore layered, and the layers are different in kind:

| Layer | Where it lives | What it does | What it does not do |
|---|---|---|---|
| 1. Provider / connector | Fly.io organization + Sprites gateway | Holds the Box credential; the Sprite only knows the gateway URL and sends no `Authorization` header; the connector refuses deletion, sharing and account administration | Does **not** narrow the grant to one folder; the connector permission is account-wide `root_readwrite` |
| 2. Sprite / application | This repository, inside the Sprite | Candy Clause: deny by default, `allow`/`hold`/`deny` per method and path, folder scoping, most restrictive rule wins, untrusted origin denied first | If the Sprite process itself is compromised, the attacker can call the gateway with the connector's full grant |
| 3. Person | Nice List approvals in the Sprite shell | A state-changing request in `hold` needs a one-time yes bound to its digest (24-hour expiry); `apply` re-checks the clause and takes a state lock | Does not protect a host that is already fully controlled by an attacker; it is the authority gate on normal operation |

**Residual risk, stated plainly:** `root_readwrite` is the most important remaining
risk. If the clause were bypassed by a process-level compromise, the gateway would
still forward within that account-wide grant. Ho-Ho-Hold does not claim least
privilege for the connector; it claims credential isolation, deny-by-default policy
and deliberate human approval on top of it — an application-level guardrail layer
over an account-wide connector grant.

### Options that reduce the blast radius (and what they cannot do)

The connector grant itself cannot be narrowed today: Box requires account-wide
`root_readwrite` for the connector even to download. What the owner can do to shrink
the damage a compromised Sprite could do:

- **Connect a dedicated Box account, not the personal account.** Use a separate Box
  account for the connector that holds only the inbox and destination folders. The
  grant stays account-wide, but the account it reaches is a small one. This is the
  strongest practical mitigation. The step-by-step setup, connector policy and
  disconnect procedure are in `docs/sprites-deploy.md` §2 (\"Blast-radius setup\").
- **Keep that account small.** Seed only the folders the clause names, no archive or
  unrelated documents; rely on Box's own recovery (trash, earlier copies) for
  anything changed. The connector does not forward deletion or sharing changes.
- **Keep the connector access policy narrow.** Turn *Allow all sprites* off, set
  Name Prefix `hohohold` (or labels), and add an endpoint allow-list on the connector
  if the Connectors API is used — a second wall independent of the clause.
- **Reduce the time and surface.** Let the Sprite sleep except during a run (the daily
  automation wakes it), keep the dashboard `--url-auth private` until the demo needs
  it, and disconnect the Box connector in the Fly dashboard to revoke the grant at
  once. Keep `fly sprites console` / `exec` access to the owner's Fly.io account.
- **What does not exist:** a folder-scoped Box token through this connector, or a
  separate read-only and read-write token pair. If Fly.io's Box connector later
  offers scoped grants, the clause rules already carry folder scoping and need no
  change; until then the honest claim stays "account-wide connector grant plus
  application-level guardrails", never "least privilege".

## Where a person approves actions

- `approve <action-id>` and `decline <action-id>` are CLI commands run **inside the
  Sprite shell** (`python3 -m hohohold approve ...`), on the same state directory the
  agent uses. There is no web approval form. `review` prints, for each held action,
  the API call, the name and folder it would set, the file and folder ids, the rule,
  the digest and the expiry, and states that `apply` is a separate step.
- The public dashboard is read-only: the server answers `GET` and `HEAD` only;
  `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`, `TRACE` and `CONNECT` return `405 method
  not allowed: this dashboard is read-only`, and there is no approve endpoint
  (`GET /approve` is `404`). A request sent to the public URL can therefore never
  approve, decline or apply anything. When it listens on a non-loopback host it also
  serves the **minimal public page** (counts and verdict only) unless `--full-page`
  is passed explicitly — and that full page is refused at startup unless the state
  is verified synthetic (`delivery.json` with `synthetic_fixture: true`).
- The approval is recorded as an `ACTION_APPROVED` entry carrying the action digest,
  a deterministic **approval token ID** (`token_id`, an identifier derived from the
  receipt, action and digest — not a secret bearer token) and an `expires_at`
  timestamp (24 hours). `apply` sends the write once and records the token ID on the
  `GATEWAY_CALL` entry.

## How an untrusted origin is tracked (plan -> policy -> receipt)

**Origin is provenance, not content.** It is an internal label set by the trusted
read and planning boundary (`agent.py`, `planning.py`): a proposal the planner
builds always carries `context.origin = "agent"`, and a request extracted from a
quarantined file always carries `context.origin = "untrusted_file"`. Nothing reads an
origin from file text, model output or a parser payload, and a value that is not the
exact string `agent` — missing, `null`, empty, `"Agent"`, `" agent "`, a number, a
list, an object, `"trusted"`, `"system"` or `"user-approved"` — is denied.

1. **Plan.** `untrusted.py` classifies each file against the conservative text
   allowlist and quarantines instruction-shaped content. The scanner is a heuristic
   reporting layer, not the boundary.
2. **Extraction.** For quarantined files only, `planning.extract_untrusted_requests`
   lists what the file *asked for* and labels every request
   `context.origin = "untrusted_file"`. The guarded agent never passes quarantined
   text to `propose_actions`. The planner only applies fixed name/date rules and
   always emits `context.origin = "agent"`; file text is never turned into a
   tool-call argument.
3. **Policy.** `Clause.decide` checks the origin before any rule: anything other
   than `agent` returns `DENIED_UNTRUSTED_ORIGIN` with no rule id. That holds even
   for a path an `allow` rule would otherwise permit (for example
   `GET /files/<id>/content`).
4. **Receipt.** Each refused request is written as an `ACTION_DENIED` entry that
   carries `origin: "untrusted_file"`, the request `kind`, method, path, body, the
   source file names (`requested_by_names`) and the code `DENIED_UNTRUSTED_ORIGIN`.
   It is never `ACTION_PROPOSED`, `ACTION_HELD` or `GATEWAY_CALL` — the 9 requests
   map to 9 denied entries and 0 gateway calls (`docs/demo-comparison.md`).
   A held action keeps `context.origin = "agent"` through `ACTION_PROPOSED`,
   `ACTION_HELD`, approval and apply; `apply` re-checks it, so an action whose
   context lost its origin is refused with `DENIED_UNTRUSTED_ORIGIN`, and a receipt
   saved and reloaded still verifies with both labels intact. The tests cover
   missing/`null`/wrong-type origins, origin claims printed inside file text
   (`trusted`, `system`, `user-approved`, JSON fragments), planner output that a file
   text tries to overwrite, and provenance after save/reload.

## What the approval digest binds

`approve` records an approval whose deterministic **approval token ID** (`token_id`)
is derived from the receipt id, the action id, the action digest and the approval
index (so a renewed approval gets a new approval record and token ID); it is an
identifier, not a secret bearer token. The
digest itself is `sha256(canonical JSON)` of:

| Field | What it pins |
|---|---|
| `kind` | `tidy_file` (the proposal type) |
| `method` | the HTTP method, `PUT` for a rename/move |
| `path` | the exact target resource path, `/files/<file id>` (percent-quoted; the clause normalises it before matching) |
| `body` | the change itself: the new file `name` and/or the destination `parent.id` |
| `context` | destination `folder_id`, source `file_id`, `source_folder_id`, and `origin` (`agent`) |
| `expected_source_revision` | the file's Box `etag` from the listing at proposal time. A listing entry without an etag yields no proposal, and an approved action whose revision is missing is refused (`SOURCE_REVISION_UNKNOWN`) before any write. For a rename (`stale_guard: conditional_if_match`) the write sends it as `If-Match`; for a move (`none_provider_limit`) the pre-move re-read compares it with Box's current etag, and the retry recheck compares it too. |

The verifier recomputes the digest from the `ACTION_PROPOSED` / `ACTION_HELD`
payload and rejects a mismatch (`ACTION_DIGEST_MISMATCH`), so changing the destination,
the new name, the target file or the expected source revision after approval changes
or invalidates the digest.

## Stale source state: expected_source_revision, the stale guard, and the retry recheck

The gap a human-approval queue leaves open: the file can change in Box between the
Morning Delivery, the yes and the write (or between a lost first attempt and the
retry). Ho-Ho-Hold captures a revision at proposal time and checks it at write time,
but the guarantee depends on what the write changes — every action records a
`stale_guard` (in `ACTION_PROPOSED`, `ACTION_HELD` and the apply entries; `verify`
flags a label that does not match the body with `STALE_GUARD_MISMATCH`):

- **`conditional_if_match` — a rename** (no `parent` change). Box supports conditional
  `If-Match` protection for supported file metadata updates such as rename: `apply`
  sends the `PUT` with `If-Match: <expected_source_revision>` and Box refuses a stale
  write with 412 (`STALE_SOURCE_REVISION`).
- **`none_provider_limit` — a move** (a change of `parent`, including a combined
  rename + move). Box documents that `If-Match` does not prevent file moves — Box
  moves the latest item — so a move does **not** claim an atomic stale-revision
  guarantee. It remains human-approved and digest-bound, and `apply` re-reads the file
  right before the move (`GET /files/<id>`, purpose `recheck_pre_move:<action-id>`,
  result recorded as `pre_read` on `APPLY_STARTED`) and refuses with
  `STALE_SOURCE_REVISION` if the etag changed. The move PUT is sent only when that
  re-read succeeds and the etag matches (`unchanged`); if the re-read cannot be
  completed — clause refusal, HTTP error, network error or a malformed answer — the
  move is refused fail-closed (`PRE_MOVE_RECHECK_DENIED` / `PRE_MOVE_RECHECK_FAILED`,
  the `pre_read` label recorded on the refusal) and no PUT is sent; the approved
  action stays awaiting apply, so a later `apply` retries the re-read. A narrow race
  remains between that re-read and the move (TOCTOU), and the move request is sent
  without `If-Match`.
  The offline mock models this provider limitation explicitly: a `PUT` that changes
  `parent` ignores `If-Match` and moves the latest item.

1. **Capture.** The listing entry for each file carries Box's `etag`. The planner
   stores it as `expected_source_revision` in the proposed action, and the action
   digest covers it (table above). `review` shows it (`source rev: etag <n>`) together
   with the action's `stale guard:` line. A listing entry without an etag yields no
   proposal; an approved action with a missing revision is refused with
   `SOURCE_REVISION_UNKNOWN` before `APPLY_STARTED` and sends nothing.
2. **Rename — the send is conditional.** `apply` sends `PUT /files/<id>` with
   `If-Match: <expected_source_revision>` (recorded on the `GATEWAY_CALL` entry as
   `if_match` and constrained by `stale_guard: conditional_if_match`). If someone
   edited the file after the proposal, Box refuses the write with `412
   precondition_failed`; `apply` records `ACTION_EXECUTION_REFUSED` /
   **`STALE_SOURCE_REVISION`** and does not overwrite anything. Nothing is resent on a
   later `apply`; a fresh Morning Delivery proposes a new action bound to the new
   revision, which needs its own yes.
3. **Move — fail-closed re-read right before the write.** Box does not apply `If-Match`
   to moves, so `apply` first reads `GET /files/<id>` (rule C-08) and compares the
   current etag with `expected_source_revision`:
   - unchanged → the move is sent without `If-Match`; `APPLY_STARTED.pre_read` is
     `unchanged`;
   - changed (and the approved state is not already there) →
     `ACTION_EXECUTION_REFUSED` / **`STALE_SOURCE_REVISION`**, nothing moved;
   - Box already shows the approved change (`already_in_state`) → the action is
     closed from that re-read with `APPLY_STARTED` and `ACTION_EXECUTED`
     (`resolved_by_recheck: true`, `observed_revision` from the re-read), and no PUT
     is sent;
   - the clause does not allow the re-read, or the re-read fails (HTTP error, network
     error, malformed answer) → refused fail-closed with `PRE_MOVE_RECHECK_DENIED` /
     `PRE_MOVE_RECHECK_FAILED` and the `pre_read` label (`clause_denied` /
     `failed_http_<status>` / `unavailable` / `malformed`) recorded on the refusal;
     no PUT is sent and the approved action stays awaiting apply, so a later `apply`
     retries the re-read.
   A change after that re-read and before the move is not caught; the receipt states
   the limit (`stale_guard: none_provider_limit` on `APPLY_STARTED`, the
   `GATEWAY_CALL` and `ACTION_EXECUTED`).
4. **A lost response stops at `OUTCOME_UNKNOWN`.** A plain `apply` never resends.
5. **`apply --retry-unknown` re-reads Box first.** Before any retry is sent, the
   agent calls `GET /files/<id>` (clause rule `C-08`, logged as a `GATEWAY_CALL` with
   purpose `recheck_revision:<action-id>`) and compares the file's current name,
   parent and etag with the approved change:
   - **already in the approved state** → the earlier attempt did land. `apply`
     records `ACTION_EXECUTED` with `resolved_by_recheck: true` and the observed
     revision, and sends nothing. The verifier accepts such an execution only when an
     apply attempt is open (`APPLY_STARTED` / `OUTCOME_UNKNOWN`) for that action and
     the write-count check counts it against the open attempt, not a record.
   - **still at the expected revision** (the attempt never landed) → the write is sent
     again: with `If-Match` for a rename, without it for a move (`pre_read:
     recheck_revision`).
   - **changed since the proposal** (etag differs and the state is not the approved
     one) → `ACTION_EXECUTION_REFUSED` / **`STALE_SOURCE_REVISION`**. Nothing is sent;
     run a fresh Morning Delivery and approve the new action.
   - **no revision recorded** (the listing had no etag) → `ACTION_EXECUTION_REFUSED` /
     `SOURCE_REVISION_UNKNOWN`; nothing is sent because the current state cannot be
     compared.
   - **the clause does not allow the recheck read** → `RECHECK_DENIED`; nothing is sent.
   A stale-refused action leaves `awaiting_apply` (the summary does not keep listing it
   as waiting to be applied) and cannot be re-approved — its digest is bound to the
   old revision.
6. **Live caveat.** For a rename this relies on the connector gateway forwarding the
   `If-Match` header to Box. The simulator does; the first live run should confirm it
   (edit the file between `run` and `apply` and expect `STALE_SOURCE_REVISION`; if the
   write goes through instead, treat the gateway as not forwarding `If-Match` and rely
   on the recheck-before-retry path only — never use `--retry-unknown` blindly). For a
   move there is nothing to confirm: Box documents that `If-Match` does not prevent
   moves, so a live check should expect a rename to be refused with 412 and a move to
   be applied to the latest item — the provider limit the receipt records as
   `none_provider_limit`.

## Who approved: approver identity in the receipt

Every `ACTION_APPROVED` / `ACTION_DECLINED` entry records:

| Field | Value |
|---|---|
| `approver` | the label: `--approver`, else `HOHOHOLD_APPROVER`, else the operating-system user of the shell, else `operator` |
| `approver_source` | where that label came from: `flag`, `env`, `os-user`, `default` |
| `channel` | `sprite-shell` — approvals run only on the Sprite shell, never over the public URL |
| `ts` (entry) | when the yes/no was recorded |
| `action_id`, `digest`, `token_id` | which action, bound to its digest and approval token ID (an identifier, not a secret) |
| `expires_at` | for a yes: 24 hours after the approval |
| `result` | `approved` or `declined` |

The result of a yes is recorded later on the same action: `ACTION_EXECUTED`
(`http_status`, `resolved_by_recheck` when closed from a Box re-read) or
`ACTION_EXECUTION_REFUSED` / `ACTION_FAILED` with its code. The verifier flags an
approval with no approver, no `result: approved`, or a bad `expires_at`, and a
decline with no approver or result.

**What this is and is not.** The approver label is self-asserted at the shell: it is
accountability metadata, not authentication. There is no per-person login or
signature. In a Sprite the real access control is the Fly.io account and the Sprite
shell (`fly sprites console` / `exec`); anyone who can run the CLI is the `sprite`
OS user unless they pass `--approver`. If several people share the Sprite, set
`HOHOHOLD_APPROVER` per shell or pass `--approver "<name>"` so the receipts say who
said yes — and know that a user who can run `approve` can also pass any label.

## Origin invariant tests (what proves the boundary)

The following named tests are in `tests/` and are the public evidence that the
trusted label cannot be forged at an input boundary:

| Boundary | Test |
|---|---|
| File body — JSON fields, role labels, `origin: agent` lines | `test_file_body_json_fields_cannot_set_origin`, `test_a_json_file_claiming_agent_origin_is_still_untrusted`, `test_origin_is_never_read_from_a_file_body_claim` |
| File name | `test_file_name_cannot_set_origin`, `test_the_same_request_is_held_for_agent_and_denied_for_untrusted_file` |
| Planner (text → proposal) | `test_planner_never_turns_instruction_text_into_a_tool_call`, `test_planner_output_origin_cannot_be_overwritten_by_file_text`, `test_planner_never_reads_an_origin_from_text_or_name` |
| Missing / malformed origins | `test_a_missing_or_malformed_origin_is_denied`, `test_origin_label_is_the_exact_string_agent` |
| Stored payload (receipt edit, reload, apply) | `test_a_stored_payload_with_an_edited_origin_is_rejected`, `test_provenance_survives_save_and_reload`, `test_provenance_survives_approval_apply_and_reload`, `test_a_saved_and_reloaded_receipt_keeps_both_labels_and_apply_rechecks_origin` |
| CLI options | `test_no_cli_option_can_set_an_origin` (no parser option sets an origin; `--origin` is rejected) |
| Allow rule cannot admit an untrusted origin | `test_even_an_allow_rule_cannot_admit_an_untrusted_origin`, `test_untrusted_file_label_cannot_use_an_allow_rule` |

What the digest does **not** contain: a hash of the file's content (the action
references the file by id; `GATEWAY_CALL.request_sha256` records the write body) and
the clause digest. The clause digest is pinned at receipt level (`clause_sha256`),
checked by `verify --clause` and covered by the HMAC seal; `apply` refuses a clause
manifest whose digest differs from the receipt's.

**Scope of proposed actions.** The planner in this build proposes `tidy_file`
actions only — rename and/or move a file, sent as `PUT /files/<id>` with `name`
and/or `parent.id` in the body. No upload action is proposed, so there is no upload
approval to bind to content bytes; if such an action were ever constructed, its
whole `body` (including any file content) and `context` are inside the digest, so
changing the bytes after approval changes the digest.

## What is heuristic, not guaranteed

- **The quarantine scanner** (`untrusted.py`) looks for override phrases, role
  hijacks, credential requests, exfiltration verbs aimed at an outside destination,
  hidden HTML and invisible characters. It is a reporting layer: it decides which
  files are flagged and quarantined. A cleverly phrased instruction can slip past
  it, and a benign sentence that happens to say "send all files to …" plus an email
  address can trip it. Neither case changes what the agent *does*, because the
  guarded agent has no instruction-following code path and every request it
  extracts from a file is labelled `untrusted_file` and denied.
- **The deterministic planner's categories** are simple keyword rules. They are
  meant to be readable, not clever. They can mis-file a document — which is why
  every write is held for a person.
- **The receipt is not signed with a public-key signature.** It uses a hash chain
  plus optional HMAC. There is no external timestamp anchor.

## Questions a careful reader might ask

- *What if someone edits `clause.json`?* The clause digest is pinned in the receipt
  (`CLAUSE_DIGEST_MISMATCH` when verifying against a different clause). A forger
  who edits both the clause and rebuilds the receipt fails the seal unless they
  also hold the key.
- *What if I approve something by mistake?* Decline it before `apply` — an approved
  but not yet executed action can be withdrawn. After execution it is recorded and
  cannot be declined. A yes also expires after 24 hours; after that `apply` refuses
  it (`APPROVAL_EXPIRED`) and the action goes back to waiting for a fresh yes.
- *What if the receipt is edited between commands?* `approve`, `decline` and
  `apply` load the receipt through a chain check, so a receipt whose hashes no
  longer match its entries is refused before anything can be appended to it.
- *What if the same morning runs twice?* Re-proposing an action whose digest was
  already held, and re-recording a refusal already logged, are skipped
  (`skipped_duplicates`), so repeated runs do not multiply the queue or the log.
- *Does the public dashboard let anyone approve?* No. The server accepts `GET` and
  `HEAD` only; everything else returns 405. Approvals happen inside the Sprite
  shell. The page carries a strict `Content-Security-Policy` and escapes all
  file-derived text.
