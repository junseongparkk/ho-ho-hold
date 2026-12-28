# Limits and what was not run live

What this package does not cover, and what has not been run live.

## Evidence boundary: offline simulator vs live run

Every number shown in the demo and in the brief — including
`provider credential bytes on the Sprite = 0` and `leaked = 0` — comes from the
**offline simulator** (`mockgateway.LocalGateway`), run with no Box account, no
Fly.io Sprite and no network. In the simulator the synthetic Box credential lives
on the gateway object and the Sprite-side client holds none; this exercises the
same policy code, the same gateway client and the same recording path, but it is
not a live connector test. The live Fly.io Sprite + Box OAuth run is still pending
(an owner step; see `docs/sprites-deploy.md` §4b).

The five-step live check to run once the owner has created the Sprite and connected
Box:

1. **Connector lookup.** Inside the Sprite: `sprite-env connectors find box` →
   `"match": "connected"`, and `gateway_base_url` is on `sprite.internal` (Sprites 2)
   or `api.sprites.dev` (Sprites 1). Compare the `usage_snippet` with the paths the
   agent appends.
2. **Real Box read.** Against a test Box folder, `python3 -m hohohold run --clause
   clause.json` lists the folder and reads the text files; the receipt's
   `GATEWAY_CALL` entries show 200s and there is no `Authorization` header anywhere.
3. **Refused instruction.** A file in that test folder that contains an upload or
   permission-change instruction is quarantined and its request is refused as
   `DENIED_UNTRUSTED_ORIGIN`; 0 such requests reach the gateway.
4. **Held and approved write.** A rename/move proposal is held in the Nice List;
   `approve` one action in the Sprite shell → `apply` → exactly that one write
   executes.
5. **Receipt check.** `python3 -m hohohold verify ~/.hohohold/receipt.json --clause
   clause.json` (with `HOHOHOLD_SEAL_KEY` set) checks the chain and the seal.

## Not exercised live in this package

- **No Fly.io account, Sprite, Box OAuth connection or connector policy was created.**
  The offline demo replays the same client against `mockgateway.LocalGateway`, which
  reproduces the documented gateway semantics (deny-by-default policy, endpoint
  allow/block lists, forwarding limits, gateway errors) and the Box paths the agent
  uses.
- **The public demo URL, GitHub repository and Reddit post exist, but they show
  the synthetic fixture only.** `https://github.com/junseongparkk/ho-ho-hold`,
  `https://hohohold-caocf.sprites.app` (read-only GitHub Pages mirror:
  `https://junseongparkk.github.io/ho-ho-hold/`) and
  `https://www.reddit.com/user/hohohold-dev/comments/1yuw2ad/hohohold_a_personal_box_inbox_agent_for_flyio/`
  do not run a live Box OAuth connector test; that run is still pending.
- **Box request paths behind your `gateway_base_url`** should be confirmed against
  the connector detail page's API usage example on the first live run. Ho-Ho-Hold
  treats `gateway_base_url` as an opaque base and appends Box REST paths
  (`/folders/<id>/items`, `/files/<id>/content`, `PUT /files/<id>`,
  `POST /folders`, `POST /files/content`).
- **Upload multipart shape.** Real Box uploads are multipart; the simulator accepts a
  JSON shorthand on `POST /files/content`. The guarded demo never executes an upload
  (uploads land in `hold`, and the injected uploads are denied), so this path is
  only exercised by the gullible baseline against the simulator.
- **No model provider is called.** The planner is deterministic on purpose. The
  `demo`/`run` commands work with no API keys at all.
- **The demo seal key is public.** `--demo-key` exists so the committed examples can
  be checked by anyone. The HMAC seal is a shared-key tag: authenticity can be checked
  only by a verifier that holds the same key; a public-key signature is not provided.
  The key is used in two ways (see `docs/trust-model.md` §3). With
  `HOHOHOLD_SEAL_KEY` exported for a `run` / `approve` / `decline` / `apply` command,
  that Sprite-side process computes the seal itself, so the key is on the Sprite at
  that moment and a full compromise then can read it; every later command that
  appends entries needs the key too (the CLI refuses a privately sealed receipt
  without it). Alternatively leave the key unset on the Sprite and seal a copy on
  the verifier's machine with `python3 -m hohohold seal receipt.json --out sealed.json
  --seal-key ...` after transferring it over a trusted path (post-hoc, not real-time).
  `key_id` is the fingerprint `k_` + `sha256(key)[:8]`; rotating means a new key (old
  receipts verify only with the old key); if a key leaks, a forger who can rewrite the
  receipt can re-seal a rebuilt chain, so treat receipts sealed with that `key_id` as
  chain-only evidence.

## Functional limits

- **`root_readwrite` is the residual risk.** The Box connector grants account-wide
  read and write even for downloads. Ho-Ho-Hold does not make it folder-scoped or
  least-privilege; the Candy Clause and the person's yes are controls on top of that
  grant. If the Sprite process itself were compromised, the gateway would still
  forward within the account-wide permission.
- **Text only, by a conservative allowlist — not a byte guess.** A file is triaged
  only when its extension is on the text allowlist (`.txt`, `.md`, `.csv`, `.json`,
  `.log`, `.yaml`, `.toml`, `.eml` and a few similar text types), any media type the
  listing carries is on the text allowlist too, the bytes carry no binary signature
  (PDF, PNG, JPEG, GIF, ZIP/OOXML, OLE, gzip, bzip2, ELF, RIFF), there is no NUL
  byte in the first 8 KiB, the file is at most 8 MiB, it decodes as **strict UTF-8**
  (no replacement decoding), it contains no replacement character `U+FFFD` and no
  control character other than tab, newline and carriage return. Everything else is
  listed by name but left untriaged with the code `UNTRIAGED_UNSUPPORTED_TYPE` and
  the reason (extension, media type, signature, NUL byte, size, UTF-8, control
  character): not scanned, no proposal, shown as UNTRIAGED. **The body is fetched
  before classification**: Morning Delivery reads each listed file's content
  through the gateway first, then classifies it; for an unsupported or binary file
  those bytes have already crossed the connector gateway to the Sprite (up to the
  64 MiB response cap) and their sha256 is recorded, but the body is not decoded as
  text, not scanned and not passed to the planner. A metadata-first prefilter
  (extension/media type before the content GET) would cut that transfer and is not
  built. UTF-8 replacement
  decoding is a convenience for display, never a security boundary; triage does not
  rely on it. Gateway downloads follow the connector limit of 64 MiB per response:
  the default transport reads at most `max_response_bytes + 1` bytes and stops, so
  an oversized body is cut off rather than buffered (`RESPONSE_TOO_LARGE`); error
  bodies have their own smaller cap of 64 KiB. Uploads 50 MiB. A
  personal text inbox fits; binary formats should be converted or stored as text
  first.
- **No upload proposal exists.** The planner proposes `tidy_file` actions only —
  rename and/or move, sent as `PUT /files/<id>`. The `POST /files/content` upload
  rule (`C-05`) is policy for the baseline and for a future planner; neither the
  agent nor the approval queue ever builds an upload action.
- One inbox folder per run (plus the root listing to resolve destination folders).
  The destination folders must exist; the agent does not create them on its own
  (creating a folder is a `hold` rule, so it only happens after a yes — the planner
  currently proposes no folder creation).
- Triage rules are simple and readable: a date prefix from the name or text, and a
  keyword-to-folder map (*Receipts*, *Legal*, *Nice Lists*). A mis-classification is
  a held proposal you can decline.
- The quarantine scanner is a heuristic reporting layer, not a security boundary.
  The boundary is structural: the guarded agent never turns file text into tool
  calls, and the clause refuses any untrusted-origin request (`untrusted_file`).
- **The receipt is hash-chained and optionally HMAC-sealed; it is not a public-key
  signature and has no timestamp anchor.** The chain gives offline-checkable
  integrity / tamper evidence; the HMAC seal gives shared-key authenticity (the key
  holder tagged this head hash) and its assurance depends on how the seal key is
  held and used — it is not an independent proof that the events happened in Box or
  that the seal was made in real time. A stronger proof would need the key separated
  from the event producer (a signing service, HSM/KMS) or an append-only external
  anchor; neither is built here (follow-up work, see `docs/trust-model.md` §3).
  Without the seal key, someone who can rewrite the file can rebuild a
  self-consistent chain — `verify` will still catch
  simple edits (hash mismatch, summary mismatch, action digest mismatch), and the
  seal catches re-chaining and truncation only for a verifier that holds the key.
  How the key is held and who computes the seal is set out in
  `docs/trust-model.md` §3 and in the seal paragraph above: in-process sealing puts
  the key in the Sprite command's environment at that moment; offline `seal` keeps
  it off the Sprite but is post-hoc (and whoever runs it can seal an edited copy).
  The top-level `created_at` field sits outside
  the chain and the seal; `receipt_id` is bound to approvals through the recomputed
  token derivation (`TOKEN_DERIVATION_MISMATCH`). To rotate the key, generate a new
  random key, seal a copy (or export it for the next command) and keep the old key in
  an archive — a receipt sealed with the old key verifies only with that old key.
- **Approver identity is self-asserted.** `approve` / `decline` record `approver`,
  `approver_source` (`flag` / `env` / `os-user` / `default`), `channel: sprite-shell`,
  timestamps, action id, token id, `expires_at` and `result`. That is accountability
  metadata, not authentication: anyone who can run the CLI can pass any `--approver`
  label. The `token_id` is a deterministic **approval token ID** (an identifier
  derived from the receipt id, action id, action digest and approval index), not a
  secret bearer token — possession of the string grants nothing; the control is the
  recorded approval, the single-use check, the clause re-check and shell access. Real access control is the Fly.io account and who can reach the Sprite
  shell; set `HOHOHOLD_APPROVER` per person or pass `--approver` so receipts say who
  said yes.
- No email, deletion or sharing capability exists at all. The clause denies them
  and the Box connector does not forward them.
- The dashboard is read-only. Approvals happen in the Sprite shell by design, so
  the public URL cannot approve anything. On a loopback host (`127.0.0.1`) `serve`
  returns the full Nice List page (file names, folder ids, dates, file excerpts);
  on any other host it publishes the **synthetic demo fixture only**: the minimal
  public page (counts, verdict, SYNTHETIC FIXTURE banner) when `delivery.json` has
  `synthetic_fixture: true`, and a **withheld** page with no counts, no verdict and
  403 `REAL_STATE_WITHHELD` on `/verify` and `/api/summary` for a real inbox state.
  `--publish-real-summary` is the explicit opt-in to publish real-state counts (put
  access control in front); `--full-page` on a non-loopback host starts only when
  `delivery.json` marks the state `synthetic_fixture: true` (refused at startup
  otherwise, rechecked per request — 403 `REAL_STATE_WITHHELD` if the state turns
  real). Even counts are metadata. See
  `docs/dashboard-and-privacy.md`.
- **Untriaged is not a failure.** A file off the text allowlist is listed by name and
  left untriaged (`UNTRIAGED_UNSUPPORTED_TYPE`, with the reason) — the morning view
  says “not a failure; not read as text, no change proposed” so it is not confused
  with a read or processing error; no content is guessed from it. Its body was
  fetched to classify and hash it (not decoded as text).
- **A failed content read is quarantined, not an empty file.** A content GET that
  the clause refuses (`CONTENT_READ_DENIED`), that answers 403/404/500 or another
  non-2xx or hits a network error (`CONTENT_READ_FAILED`), or that exceeds the
  response cap or the 8 MiB triage limit (`CONTENT_TOO_LARGE`) leaves the file
  quarantined (`triaged: false`, `quarantined: true`, `content_read_succeeded: false`,
  no sha256) with a `CONTENT_READ_FAILED` receipt entry and **no rename/move
  proposal** — it is excluded from deadline extraction and the planner and is never
  hashed as empty bytes. A genuine 0-byte text file downloaded with 200 OK is still
  triaged normally.
- `doctor` scans the environment for provider credential names. It cannot see
  credentials stored elsewhere on the Sprite (files, shell history) — use the
  connector instead of storing keys anywhere on the Sprite.
- **The state lock is an advisory `flock` on the state directory** (`fcntl`): it
  serialises the CLI commands on the same state directory and the same host and
  filesystem — not across hosts, not across separate state directories, and not
  against a process that ignores the lock. The operating system releases it when a
  process dies (covered by a test). It is not a distributed lock and does not by
  itself order writes on the provider side.
- **Crash, timeout and lost-response recovery.** `apply` writes `APPLY_STARTED` to the
  receipt before a write leaves the process. If the gateway answers with an HTTP
  error, the call and `ACTION_FAILED` are recorded and the action can be retried. If
  the response is lost (connection dropped or timeout, mapped to
  `GatewayNetworkError`) or the process dies after `APPLY_STARTED`, the receipt shows
  `OUTCOME_UNKNOWN` (or a trailing `APPLY_STARTED` with no outcome). The next `apply`
  reports that action as `outcome_unknown` and **does not re-send it**. Before
  `apply --retry-unknown` sends anything, it re-reads the file from Box
  (`GET /files/<id>`, clause rule `C-08`) and compares the current name, parent and
  etag with the approved change and the `expected_source_revision` captured at
  proposal time: already in the approved state → closed as executed from the recheck
  (`resolved_by_recheck`) with no second write; unchanged revision → the write is sent
  again (with `If-Match` for a rename; without it for a move);
  changed in between, or no revision was recorded → refused with
  `STALE_SOURCE_REVISION` / `SOURCE_REVISION_UNKNOWN` and a fresh Morning Delivery
  plus a new approval is needed.
- **Stale-revision guarantee depends on the write — the `stale_guard` label.** A
  **rename** (no parent change, `stale_guard: conditional_if_match`) is sent as a
  conditional `PUT` with `If-Match: <expected_source_revision>` (`STALE_SOURCE_REVISION`
  on a 412). A **move** (a change of `parent`, including a rename + move,
  `stale_guard: none_provider_limit`) has **no atomic stale-revision guarantee**: Box
  documents that `If-Match` does not prevent file moves and moves the latest item. A
  move stays human-approved and digest-bound, and `apply` re-reads the file right
  before the move (`GET /files/<id>`, purpose `recheck_pre_move:<action-id>`,
  `pre_read` on `APPLY_STARTED`) and refuses if
  the etag changed — but a change between that re-read and the move is not caught
  (TOCTOU), the move sends no `If-Match`, and the offline mock models this provider
  limitation explicitly (a move `PUT` ignores `If-Match`). The move `PUT` is sent
  only when the pre-move re-read succeeds and the etag is unchanged; if the re-read
  finds the approved name and parent already in place (`already_in_state`), the
  action is closed from that re-read (`resolved_by_recheck`) with no PUT sent; a re-read the
  clause refuses (`clause_denied`) or that fails (`failed_http_<status>`,
  `unavailable`, `malformed`) refuses the move fail-closed
  (`PRE_MOVE_RECHECK_DENIED` / `PRE_MOVE_RECHECK_FAILED`, with the `pre_read` label on
  the refusal) and sends no PUT — the action stays awaiting apply, so a later `apply`
  retries the re-read.
  An approved action whose proposal has no `expected_source_revision` is refused with
  `SOURCE_REVISION_UNKNOWN` before `APPLY_STARTED` and sends nothing.
  `planning.propose_actions` also creates no proposal when the listing carried no
  etag, so an action without a source revision is never queued. What is not done: no provider idempotency token, no content hash of the
  file in the digest (the action references the file by id; the etag covers changes),
  and no background read-back reconciliation. Repeating a PUT aims for idempotent
  state convergence, not exactly-once network delivery: a lost response can mean the
  HTTP request reached Box twice. For an operation that is not idempotent (none is
  proposed today) inspect the folder before confirming the retry.
- **Folder listings are paginated, not unbounded.** Morning Delivery reads every page
  of `GET /folders/{id}/items` with `usemarker=true` and follows `next_marker` until
  the last page (up to 1,000 per page, at most 1,000 pages). Each page is one clause
  decision and one recorded `GATEWAY_CALL` under the per-response byte limit
  (`max_response_bytes + 1`). A repeated or cyclic marker, a duplicate item id, a
  malformed page or an error on any page stops the run with an error instead of
  acting on a partial listing. Box's marker is opaque; the simulator's marker is
  bound to the folder id and rejects a tampered value with 400. A listing that
  changes while it is being paged (items added or removed between pages) is Box's
  own consistency question, not detected here; the next Morning Delivery lists again.
- **Approval expiry is 24 hours** and is checked against the `--now` / wall-clock
  time of `apply`; clock skew between the approving and applying shell is not
  detected.
