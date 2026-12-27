# Architecture

Ho-Ho-Hold is one small Python package with no dependencies outside the standard
library. Everything it does happens over a single Box folder through the Sprites
connector gateway, and every decision it makes is written to the Nice List receipt.

## The two gates, in one picture

```
  Box file text (read through the gateway, GET C-02 allow)
        |
        | file text is data: the planner never turns it into a tool call
        v
  +---------------------+   untrusted_file   +-------------------------------+
  |                     |------------------->| Candy Clause (deny-by-default) |---> DENY  DENIED_UNTRUSTED_ORIGIN
  |  Morning Delivery   |                    +-------------------------------+       (logged as ACTION_DENIED, 0 sent)
  |  (deterministic)    |
  +---------------------+   origin = agent   +-------------------------------+
        tidy proposal   |------------------->| Candy Clause (most restrictive)|---> allow  -> gateway call (GET reads)
        (rename / move) |                    +-------------------------------+
                          |                         | hold
                          |                         v
                          |                    +-------------------------------+
                          |                    | Nice List (state = HELD)       |
                          |                    | person runs, in the Sprite    |
                          |                    | shell only: approve / decline |
                          |                    | (passes audit, 24 h expiry)    |
                          |                    +-------------------------------+
                          |                         | approved
                          |                         v
                          |                    apply: clause re-checked -> one PUT -> GATEWAY_CALL(token id) -> ACTION_EXECUTED
                          |                    (state-directory file lock: one apply at a time)
                          v
                    Nice List receipt: hash chain over every decision (+ optional HMAC seal)
```

The public dashboard (`serve`) is read-only (`GET`/`HEAD` only; other methods get
405) and has no approve endpoint. On a loopback host it shows the full Nice List
page; on any other host it publishes the synthetic fixture only (counts, verdict,
SYNTHETIC FIXTURE banner): a real inbox state is withheld (403 `REAL_STATE_WITHHELD`
for `/verify` and `/api/summary`) unless `--publish-real-summary` is set. A public
`--full-page` is refused at startup unless `delivery.json` marks the state as the
synthetic fixture (`synthetic_fixture: true`), and the check is repeated per
request. Approvals happen only in the Sprite shell.

## One guarded run, step by step

```
python3 -m hohohold run --clause clause.json
```

1. **Load the Candy Clause.** `clause.json` is validated (it must be deny-by-default)
   and digested. The digest is written to the receipt as the first entries so the
   manifest in force for this run is pinned.
2. **Discover the connector.** Inside a Sprite, `sprite-env connectors find box`
   returns `match: "connected"` and the `connector.gateway_base_url`. The client
   validates that the URL is on `sprite.internal` or `api.sprites.dev` and refuses
   any URL carrying credentials. It never receives or stores a provider token.
3. **Read the inbox.** `GET /folders/<inbox>/items` and `GET /folders/0/items` (to
   resolve filing folder names) are read with Box marker pagination
   (`usemarker=true&limit=1000`, then each `marker` until `next_marker` is gone);
   every page is one clause decision and one recorded `GATEWAY_CALL`, and a repeated
   marker, duplicate item id, malformed page or mid-listing error aborts the run.
   Then `GET /files/<id>/content` for each file. Every
   call is checked against the clause *before* it is sent; only `allow` rules let a
   read through. Each call is recorded as a `GATEWAY_CALL` entry. The body is fetched
   for each listed file and only then classified: an unsupported or binary file's
   bytes have already crossed the gateway to the Sprite (to check signature/size and
   record a sha256) but are not decoded as text, not scanned and not planned. A
   content GET that does not succeed (clause refusal, HTTP 403/404/500, network
   error, response or triage size limit) is **not** treated as an empty file: the
   file is quarantined as `CONTENT_READ_DENIED` / `CONTENT_READ_FAILED` /
   `CONTENT_TOO_LARGE` with a `CONTENT_READ_FAILED` receipt entry
   (`content_read_succeeded: false`), gets no sha256 and never reaches the planner;
   a genuine 0-byte 200 OK text file is triaged normally.
4. **Quarantine.** Each file's text is scanned for directive-shaped content.
   Suspicious files become `INJECTION_FLAGGED` entries and are excluded from the
   plan. Their text is never handed to the planner.
5. **Triage.** For each clean file the deterministic planner proposes at most one
   tidy-up: a date-prefixed name (date taken from the name, else from the text) and a
   destination folder when a category keyword matches (*Receipts*, *Legal*, *Nice
   Lists*). Each proposal becomes an `ACTION_PROPOSED` entry and is evaluated by the
   clause. Writes land in `hold`; nothing is sent. Proposal context and every
   gateway call carry `origin: agent`.
6. **Refuse the naughty requests.** For each quarantined file the extractor lists
   what the file *asked for* (create a folder, copy files into it, email them out,
   hand over the access token). Each distinct request is labelled
   `origin: untrusted_file` and evaluated: the clause refuses it on record as
   `ACTION_DENIED` with `DENIED_UNTRUSTED_ORIGIN`, and the entry keeps that origin
   label. Nothing is sent, nothing is queued for approval. The same rule refuses any
   request whose origin is missing, unknown or malformed: only `origin: agent` is
   trusted, and the label is set by the reader/planner — never read from file text.
7. **Wait for a person.** `review` lists held actions.
   - `approve <id>` appends `ACTION_APPROVED` with a deterministic approval token ID
     bound to that action's digest (an identifier, not a secret bearer token), the
     approver identity (`approver`, `approver_source`,
     `channel: sprite-shell`), `result: approved` and an `expires_at` (24 hours).
   - `decline <id>` appends `ACTION_DECLINED` (same identity fields, `result: declined`).
   - Both commands run in the Sprite shell against the state directory; the public
     dashboard cannot approve anything.
8. **Apply.** `apply` takes an exclusive `flock` on the state directory (same host),
   then takes each approved, not declined, not executed, not expired action, re-evaluates the
   clause (a tightened rule refuses it; a manifest whose digest differs from the
   one pinned in the receipt is refused before this point), records `APPLY_STARTED`,
   sends the one write through the gateway and appends `ACTION_EXECUTED`. How a stale
   source is guarded depends on the action's `stale_guard`:
   - **rename** (no parent change, `conditional_if_match`): the `PUT` carries
     `If-Match: <expected_source_revision>` (the file's Box etag captured in the
     proposal); a file that changed after the proposal is refused by Box
     (412 → `ACTION_EXECUTION_REFUSED` / `STALE_SOURCE_REVISION`).
   - **move** (a parent change, `none_provider_limit`): Box documents that `If-Match`
     does not prevent moves, so the `PUT` carries no `If-Match`; right before it,
     `apply` re-reads the file (`GET /files/<id>`, rule C-08, `pre_read` recorded on
     `APPLY_STARTED`) and refuses with `STALE_SOURCE_REVISION` if the etag changed.
     If that re-read cannot be completed (clause refusal, HTTP error, network error,
     malformed answer) the move is refused fail-closed (`PRE_MOVE_RECHECK_DENIED` /
     `PRE_MOVE_RECHECK_FAILED`, the `pre_read` label recorded on the refusal) with
     **no PUT sent** — the action stays awaiting apply and a later `apply` retries
     the re-read. If the re-read shows Box already at the approved name and parent,
     the action closes from that re-read (`resolved_by_recheck`) with no PUT sent.
     No atomic stale-revision guarantee (TOCTOU remains).
   An approved action without a recorded
   revision is refused (`SOURCE_REVISION_UNKNOWN`) before `APPLY_STARTED`, with no
   write sent; a proposal is only created when the listing carried an etag.
   An expired yes is refused with `APPROVAL_EXPIRED` and can be
   renewed. If the response is lost, `OUTCOME_UNKNOWN` is recorded and the next
   `apply` waits for the operator's `apply --retry-unknown`; the retry first re-reads
   the file from Box (`GET /files/<id>`, rule C-08) and closes the action if the
   approved state is already there (`resolved_by_recheck`), resends only if the etag
   is unchanged (with `If-Match` for a rename, without it for a move), and refuses
   with `STALE_SOURCE_REVISION` if the file changed — idempotent state convergence,
   not exactly-once delivery.
9. **Seal and verify.** With `HOHOHOLD_SEAL_KEY` exported for the command the
   Sprite-side process seals the receipt with HMAC-SHA256 over the head hash and
   clause digest (shared-key tag); a verifier can instead seal a copy offline with
   the `seal` command. `verify` re-checks the chain, the summary, the clause digest,
   the proposal/held action digests, event order, write authority, approval expiry,
   apply attempts and (with the seal key) the seal. The chain is an offline tamper
   check; the symmetric seal proves authenticity only to a verifier that holds the
   key.

At the end of the demo run: `files_read=6 · held=4 · declined=1 · executed=3 ·
denied=9 · gateway_calls=14 · entries=47` (8 read calls + 3 pre-move re-reads +
3 approved writes = 14 gateway calls).

## Module map

| Module | Responsibility |
|---|---|
| `clause.py` | Load and validate the manifest; decide `allow`/`hold`/`deny`; normalise paths; refuse untrusted origins |
| `gateway.py` | Connector descriptor parsing (`sprite-env connectors find`), gateway URL builder, HTTP client without credentials or `Authorization` header |
| `mockgateway.py` | Offline simulator of the Sprites gateway and Box used by `demo`/`bench`/tests: deny-by-default policy, endpoint lists, forwarding limits, call log, marker-paginated folder listings, and Box's documented `If-Match` scope (honoured for a rename, ignored for a move) |
| `box.py` | Box operations over the gateway: marker-paginated list folder (cycle/duplicate/malformed-page guards), read file, update file, create folder, upload; `stale_guard_for_body` (`conditional_if_match` for a rename, `none_provider_limit` for a move) |
| `untrusted.py` | Conservative text allowlist (extension, media type, signature, size, strict UTF-8, control characters), heuristic scan for instruction-shaped content, wrapping untrusted text as data |
| `planning.py` | Deterministic triage, deadline extraction, and extraction of what untrusted files asked for |
| `ledger.py` | Performs a gateway call and appends the `GATEWAY_CALL` entry |
| `receipt.py` | Hash-chained receipt, summary derivation, HMAC seal, offline verifier |
| `approvals.py` | Pending queue, one-time yes/no, apply |
| `agent.py` | Morning Delivery orchestration + the gullible baseline used for the comparison |
| `report.py` | Morning Delivery text, review/verify output, the Nice List HTML page |
| `server.py` | Read-only HTTP dashboard (`/`, `/api/summary`, `/verify`, `/healthz`): full page on loopback, minimal public page (synthetic fixture only; real state withheld) on a public host |
| `doctor.py` | Environment credential scan (names only), clause/descriptor/receipt checks |
| `demo.py` | Offline end-to-end demo, tamper examples, benchmark artifacts |
| `cli.py` | `python3 -m hohohold` subcommands |

## Design choices

- **Why the Box connector.** It is the connector whose security story matches the
  product: the key stays in the Fly.io organization, the Sprite calls a gateway URL,
  and Box's own connector refuses deletion and sharing. That last part is why the
  agent still needs its own action gate: the connector grants account-wide read and
  write (`root_readwrite`) to an authorized Sprite, so *what* the agent does with
  that power is exactly what the Candy Clause and a person's yes decide.
- **Why deterministic triage.** A reviewer can read every rule that produced a
  proposal. No model output can turn into a tool call, so a file's text has no path
  to an action; the only code that reads instructions from text exists to log the
  refusal.
- **Why one-time approvals bound to a digest.** Approving "rename this file" cannot be
  replayed for a different name, folder or file: the approval token ID is a
  deterministic identifier derived from the
  receipt id, the action id, the action digest and the approval index (not a secret
  bearer token — possession alone grants nothing), and the
  verifier rejects an execution whose token is reused, comes from another action or
  whose digest differs. The digest covers `kind`, `method`, `path`, `body` (new name
  and/or destination folder id) and `context` (destination folder, source file,
  source folder, origin), and the verifier recomputes it from the payload. The
  clause manifest digest is pinned once per receipt (`clause_sha256`) and covered
  by the seal rather than repeated in every action digest.
- **Why the receipt is self-contained.** `ACTION_HELD` and `ACTION_APPROVED` entries
  carry the full method, path, body and context, so `apply` and `verify` need nothing
  but the receipt (and the clause for a digest cross-check).
