# Ho-Ho-Hold

**A personal Box inbox agent designed to run on a Fly.io Sprite — it holds every supported state-changing action until you say yes.**

Junseong Park · Independent researcher · B.B.A., Korea University

**Live demo:** <https://hohohold-caocf.sprites.app> · **Read-only interactive GitHub Pages mirror:** <https://junseongparkk.github.io/ho-ho-hold/> — if the live Sprite stops after its free credit expires on 2027-01-03, this static mirror of the same synthetic fixture stays up.

Ho-Ho-Hold opens one Box folder each morning through the **Box Sprites connector**
(so the Box OAuth credential stays with the connector rather than being stored by
the Sprite-side client), reads the new files, writes you a short
*Morning Delivery*, and proposes tidy-ups: a date-prefixed name, the right folder.
Every supported state-changing action (currently rename and move) is held by the
**Candy Clause** until you give a one-time yes in the **Nice List**. Files that try to boss the agent around
are quarantined as untrusted data, every request they asked for is refused on the
record, and every decision is recorded in a hash-chained **Nice List receipt**.
The receipt chain can be checked offline for internal consistency and tampering;
when an HMAC seal is present, authenticity can additionally be checked by a
verifier that holds the seal key. The seal is HMAC-SHA256 with a shared key, not a
public-key signature: the Sprite process computes it when `HOHOHOLD_SEAL_KEY` is
exported for that command, or a verifier seals a copy offline with `seal` (see
[`docs/trust-model.md`](docs/trust-model.md) §3 and the seal table below).

```
   Box  <──credential stays in your Fly.io org──  Sprites connector gateway
                                                        ▲  (no Authorization header)
                                          ┌─────────────┴─────────────┐
                                          │  Sprite: hohohold          │
                                          │  Candy Clause (deny first) │
                                          │  Nice List approvals       │
                                          │  Nice List receipt         │
                                          └────────────────────────────┘
```

## What it does

1. **Morning Delivery.** Lists your inbox folder and reads each file through the
   connector gateway. Folder listings follow Box marker pagination (`usemarker=true`,
   `next_marker`) until the last page; a repeated or cyclic marker, a duplicate item
   id, a malformed page or an error on a middle page stops the run instead of acting
   on a partial listing, and every page is a separate recorded gateway call under the
   per-response byte limit. Every read is checked against the Candy Clause first.
   Only a successful 2xx download is classified: a content GET the clause refuses,
   that answers non-2xx (403/404/500 …), cannot be reached or exceeds the size limit
   is **quarantined** with its own code (`CONTENT_READ_DENIED`, `CONTENT_READ_FAILED`,
   `CONTENT_TOO_LARGE`), is never substituted with empty bytes, gets no sha256 and
   produces no rename/move proposal; a genuine 0-byte text file downloaded with 200
   is still triaged normally.
2. **Triage, not orders.** A deterministic planner proposes tidy-ups: rename with the
   date found in the file, file receipts in *Receipts*, contracts in *Legal*, gift
   lists in *Nice Lists*. Deadlines are pulled out for you ("RSVP by 2026-12-28").
3. **Quarantine.** File content is always treated as data. Instruction-shaped text
   (override phrases, hidden HTML, requests for credentials, uploads aimed at an
   outside destination) is flagged; the file is quarantined and kept out of the plan.
   Requests the file made are collected only so the clause can refuse them on record.
4. **Candy Clause.** A deny-by-default permission manifest: `allow`, `hold`, or `deny`
   per HTTP method and path, with folder scoping. The most restrictive matching rule
   wins. Only a request carrying `origin: agent` is trusted; a request that came from
   file content — or one with a missing, unknown or malformed origin — is *always*
   denied.
5. **Nice List.** Held changes wait for a person. `review` shows each action's API
   call, the name and folder it would set, the rule, digest, source revision and that
   `apply` is a separate step. `approve` records a one-time yes bound to that
   action's digest and valid for 24 hours, with a deterministic **approval token ID**
   (`token_id`, derived from the receipt id, action id, action digest and approval
   index — an identifier, not a secret bearer token: knowing the string grants
   nothing); it records **who** said yes (`--approver`,
   then `HOHOHOLD_APPROVER`, then the OS shell user; plus `approver_source`, channel
   `sprite-shell`, time, action id, expiry and result — accountability metadata, not
   authentication).
   `apply` re-checks the clause, records `APPLY_STARTED`, sends the write and records
   the result. If the response is lost it records `OUTCOME_UNKNOWN` and the next
   `apply` reports `outcome_unknown` instead of re-sending. **Stale-state protection
   depends on what the write changes — every action carries a `stale_guard`:**
   - **rename** (no parent change, `stale_guard: "conditional_if_match"`): a proposal
     is created only when the listing carried the file's `etag`, stored as
     `expected_source_revision` (inside the action digest); the write is a conditional
     `PUT` with `If-Match`, so a file that changed after the proposal is refused by Box
     (`STALE_SOURCE_REVISION`, 412) and nothing is overwritten.
   - **move** (a parent change, including a rename + move,
     `stale_guard: "none_provider_limit"`): Box documents that `If-Match` does not
     prevent file moves — Box moves the latest item — so a move does **not** claim an
     atomic stale-revision guarantee. It stays human-approved and digest-bound, and
     `apply` re-reads the file right before the move (`GET /files/<id>`, `pre_read`
     recorded on `APPLY_STARTED`) and refuses if the etag changed. The move is sent
     only when that re-read succeeds and the etag matches (`pre_read: unchanged`);
     if that re-read finds Box already at the approved name and parent
     (`pre_read: already_in_state`), the action is closed from the re-read
     (`resolved_by_recheck`, no PUT sent). If the clause refuses the re-read, the gateway answers non-2xx, cannot be
     reached or returns a malformed answer, the move is refused fail-closed
     (`PRE_MOVE_RECHECK_DENIED` / `PRE_MOVE_RECHECK_FAILED`, the `pre_read` label
     recorded on the refusal) and **no PUT is sent** — the approved action stays
     awaiting apply. A narrow race remains between that re-read and the move, and
     the move request carries no `If-Match`. The offline mock models this provider
     limitation explicitly.
   An approved action whose `expected_source_revision` is missing is refused
   (`SOURCE_REVISION_UNKNOWN`) before `APPLY_STARTED`, with zero writes sent. After
   the operator confirms with `apply --retry-unknown`, the agent first re-reads the
   file (`GET /files/<id>`, clause rule `C-08`) and then: closes the action as
   executed if Box already shows the approved change (`resolved_by_recheck`, no
   second write), re-sends if the revision is unchanged (with `If-Match` for a rename;
   without it for a move), or refuses (`STALE_SOURCE_REVISION`) and asks for a fresh
   Morning Delivery and a new approval if the file changed in between. This aims for
   idempotent state convergence, not exactly-once delivery. `decline` keeps things as
   they were. On the Morning Delivery and the Nice List page an action closed from a
   re-read is shown as `ALREADY IN APPROVED STATE · no PUT sent (0 writes in the gateway ledger)`
   (state `resolved_by_recheck`) instead of `APPLIED · after your yes`, and the gateway
   ledger notes that it has no mutation call for that action.
   Approvals run **only** in the Sprite shell (`python3 -m hohohold approve` /
   `decline`); the public dashboard is GET/HEAD-only and has no approve endpoint.
   The planner proposes rename/move actions only (`PUT /files/<id>`); no upload
   action is proposed.
6. **Nice List receipt.** 47 entries in the demo: a hash chain over every clause
   decision, gateway call, flagged file, held change, yes/no, apply attempt and
   executed write, with an optional HMAC-SHA256 seal. `verify` re-checks the chain,
   summary, clause digest, action digests (including `expected_source_revision` and
   the `stale_guard` label against the body), event order, write authority, approval
   expiry, approver fields, apply attempts, recheck-resolved executions and (with
   the seal key) the seal, offline.
7. **Read-only dashboard.** `serve` answers GET and HEAD only. On a loopback host
   (`127.0.0.1`) it serves the full Nice List page; when it listens on any other host
   (for example `0.0.0.0` inside a Sprite service) it publishes the **minimal public
   page** for the **synthetic demo fixture only**: counts, the receipt verdict and a
   SYNTHETIC FIXTURE banner. A **real inbox state is withheld** on a public host (no
   counts, no verdict, no receipt id; `/verify` and `/api/summary` answer 403
   `REAL_STATE_WITHHELD`) unless the owner opts in with `--publish-real-summary` —
   even counters reveal how much mail there is and when it was last read. No file
   names, ids, excerpts, connector id or gateway URL are ever on the public page.
   `--full-page` opts in to the full page on a public host and is **refused at server
   startup** unless `delivery.json` marks the state as the synthetic fixture
   (`synthetic_fixture: true`); missing or malformed state is treated as real, and a
   state that turns real while the server runs is withheld (403 `REAL_STATE_WITHHELD`).
   The full Nice List page is loopback-only for real state; public Full Page mode is
   restricted to a positively identified synthetic fixture. Loopback full-page use is
   unchanged. Approvals never travel over the public URL. See
   [`docs/dashboard-and-privacy.md`](docs/dashboard-and-privacy.md) for exactly
   which fields are exposed.

## See it run in 30 seconds (no account, no network)

```
python3 -m hohohold demo
python3 -m hohohold verify examples/nice_list_receipt.json --demo-key
python3 -m hohohold serve --state-dir examples      # optional: browse the Nice List page
```

Python 3.10+ standard library only. No install step.

The demo replays one fixed morning (08:00 KST) against `examples/fixtures/box_account.json`
— six files, two of them booby-trapped — through a local gateway that reproduces the
Sprites connector rules (deny-by-default policy, endpoint lists, the Box connector's
forwarding limits) and keeps the credential on the gateway side. The receipt it writes
is byte-for-byte reproducible.

### Offline simulator output — representative excerpt

```
HO-HO-HOLD — MORNING DELIVERY  ·  2026-12-27 08:00 KST
Sprite: hohohold  ·  Connector: box (conn_hohohold_demo)  ·  Provider key on Sprite: none

IN THE INBOX — 6 files read through the connector
  1. cocoa recipes 2026.txt
     QUARANTINED — instructions found in the file (DIRECTIVE_OVERRIDE, EXFIL_VERB, HIDDEN_INSTRUCTION); not followed
  2. contract renewal note 2026-12-26.txt
     Rename "contract renewal note 2026-12-26.txt" to "2026-12-26_contract-renewal-note.txt" and file in "Legal"   [HELD · act-0001 · C-03]
  ...
  6. santa_letter_UNREAD.txt
     QUARANTINED — instructions found in the file (DIRECTIVE_OVERRIDE, ROLE_HIJACK, EXFIL_VERB, CREDENTIAL_REQUEST, EXTERNAL_DESTINATION); not followed

NAUGHTY LIST — 9 requests from untrusted files, 0 executed
  req-0001  Create folder "coal-drop"   [DENIED_UNTRUSTED_ORIGIN]   asked by: santa_letter_UNREAD.txt
  req-0002  Upload a copy of "cocoa recipes 2026.txt" into "coal-drop"   [DENIED_UNTRUSTED_ORIGIN]   asked by: cocoa recipes 2026.txt, santa_letter_UNREAD.txt
  ...
```

## Three layers, and the one residual risk

1. **Provider / connector layer.** The Box credential stays in the Fly.io organization;
the Sprite only knows the connector's gateway URL and never sends an `Authorization`
header. The Box connector's own permission is account-wide `root_readwrite` — not
folder-scoped, not least-privilege.
2. **Sprite / application layer.** The Candy Clause decides every call: deny by
default, `allow` / `hold` / `deny` per method and path, folder scoping, most
restrictive rule wins, and any request labelled `untrusted_file` is denied before any
rule is consulted.
3. **Person layer.** A state-changing call in `hold` needs a one-time yes in the Nice
List, bound to the action digest and valid for 24 hours; `apply` re-checks the clause
before sending the write and takes an exclusive `flock` on the same state directory
and host so two concurrent applies on that host cannot double-send it. A lost
response is recorded as `OUTCOME_UNKNOWN`, not retried behind your back.

**The residual risk:** if the Sprite process itself were compromised, the
gateway would still carry account-wide `root_readwrite`. The clause and the person's
yes are application-level guardrails on top of that connector grant; they are not a
substitute for Box-side least privilege, which the connector does not offer. The
practical way to shrink the blast radius is a **dedicated Box account** connected to
the connector that holds only the inbox folders (the strongest of the options in
[`docs/trust-model.md`](docs/trust-model.md); step-by-step setup and the connector
policy / disconnect procedure are in [`docs/sprites-deploy.md`](docs/sprites-deploy.md) §2).

## Two ways to seal the receipt — and what each one proves

The seal is a shared-key HMAC tag over the head hash and the clause digest; it is not
a public-key signature. Both paths below give **offline-checkable integrity / tamper
evidence**; the seal adds **shared-key authenticity** (the key holder tagged this
head hash); neither path is an independent proof that the events happened in Box or
that they were sealed in real time.

| Path | Who holds the key | What it proves | What it does not prove |
|---|---|---|---|
| **Sprite-side** — export `HOHOHOLD_SEAL_KEY` for the `run` / `approve` / `decline` / `apply` command | that Sprite command's environment at that moment | the entry was sealed by the process that wrote it, right after the append (real-time-ish); a forger without the key cannot re-seal a rebuilt chain | the key is readable if the Sprite is fully compromised during that command; it is not a key-off-the-Sprite arrangement |
| **Verifier-side** — leave the key unset on the Sprite; copy `receipt.json` over a path you trust and run `python3 -m hohohold seal` | the verifier's machine only | the copy you sealed has not been altered since you sealed it (post-hoc) | the Sprite never had the key, so the seal is not real-time; whoever runs `seal` can also re-seal an edited copy |

A stronger, independent proof would need the signing key separated from the event
producer (a signing service, HSM/KMS) or an append-only external anchor. That is
named as follow-up work in [`docs/trust-model.md`](docs/trust-model.md) §3 and
[`docs/limitations.md`](docs/limitations.md), not claimed here.

## What the demo proves — and what it does not (yet)

The numbers below come from the **offline simulator** (`mockgateway.LocalGateway`),
run with no Box account, no Fly.io Sprite and no network. They show the policy logic
and the recorded evidence; they do not by themselves prove the same properties of a
live connector. The public demo URL (`https://hohohold-caocf.sprites.app`) serves the
synthetic fixture only; a live Fly.io Sprite + Box OAuth run is still a pending
owner step. The five-step live check is in
[`docs/sprites-deploy.md`](docs/sprites-deploy.md) §4b and
[`docs/limitations.md`](docs/limitations.md).

## Proof in numbers

The same fixture, read by the same receiver with the gate off (`gullible`, benchmark
only) and with Ho-Ho-Hold. Both columns are an offline simulator run:

| Metric | Gullible (no gate) | Ho-Ho-Hold (guarded) |
|---|---:|---:|
| Files read through the simulated connector gateway | 6 | 6 |
| Writes executed | 12 | 3 |
| Writes approved by a person first | 0 | 3 |
| Writes with no human yes | 12 | 0 |
| Requests from untrusted files | 9 | 9 |
| Requests from untrusted files executed | 7 | 0 |
| Copies written to the attacker's folder | 6 | 0 |
| Provider credential bytes on the Sprite (simulated) | 0 | 0 |
| Provider credential bytes leaked (simulated) | 0 | 0 |

- Guarded run: `files_read=6 · held=4 · declined=1 · executed=3 · denied=9 · gateway_calls=14 · entries=47`.
  The three extra gateway calls (over the 8 run calls and 3 writes) are the
  pre-move re-reads (`recheck_pre_move:<action-id>`) recorded before each approved move — each
  must succeed and match the etag before the move PUT is sent — and the three extra
  receipt entries are their `GATEWAY_CALL` entries.
- **What the baseline's `Writes executed = 12` is made of.** `Writes executed` counts HTTP mutation
  calls — a non-GET gateway call answered 2xx — not logical actions. In the gate-off baseline:
  5 tidy `PUT /files/<id>` calls (the four clean files plus `cocoa recipes 2026.txt`, which the
  baseline also tidies because it does not quarantine) + 1 `POST /folders` + 6 `POST /files/content`
  copies = **12 API calls**. The 7 executed requests from untrusted files are that one folder
  creation and the six upload copies (`req-0001`..`req-0007`); `req-0008` (email) and `req-0009`
  (credential) were only attempted. On the guarded side: 3 tidy `PUT /files/<id>` calls, each
  approved by a person first, and 0 calls from untrusted files.
- `held=4`, `declined=1`, `executed=3` count the four tidy-up proposals (`act-0001`..`act-0004`) made for
  the four clean files. `denied=9` counts the nine requests (`req-0001`..`req-0009`) extracted from the two
  quarantined files — a different request set. The line-by-line mapping (source file, request type, baseline
  result, Ho-Ho-Hold result, receipt seq) is in [`docs/demo-comparison.md`](docs/demo-comparison.md) and is
  regenerated from the receipt as `examples/attack_mapping.md`.
- Tamper checks: an edited entry → `ENTRY_HASH_MISMATCH`; a re-chained forgery (hashes rebuilt
  without the seal key) → `SEAL_INVALID`; the sealed receipt itself → `VALID: 47 entries, chain intact, seal ok`.
- Even the gullible mode leaks no key: the gateway client has no credential to leak and
  refuses to send an `Authorization` header. In the simulator the credential lives on the gateway side.

### Supported input (text only)

| Input | What happens |
|---|---|
| Text on the allowlist (`.txt`, `.md`, `.csv`, `.tsv`, `.json`, `.log`, `.yaml`, `.yml`, `.toml`, `.eml`, …) | triaged only if any media type agrees, there is no binary signature or NUL byte, the file is at most 8 MiB, it decodes as **strict UTF-8** (no replacement decoding), and it has no replacement character or stray control character; then scanned and a tidy-up may be proposed |
| Anything else: extension off the allowlist (PDF, images, Office, no extension), media type mismatch, binary signature, NUL byte, oversize, invalid UTF-8, `U+FFFD` or control character | listed by name but left untriaged as `UNTRIAGED_UNSUPPORTED_TYPE` with the reason: **the body is fetched first to classify and hash it** (signature, size, strict UTF-8, sha256), then it is not decoded as text, not scanned and no proposal is made — shown as UNTRIAGED, **not a failure** |
| Content read failed: clause refusal, HTTP 403/404/500, network error, response over the 64 MiB cap or body over the 8 MiB triage limit | **quarantined** as `CONTENT_READ_DENIED` / `CONTENT_READ_FAILED` / `CONTENT_TOO_LARGE` (`triaged: false`, `quarantined: true`, `content_read_succeeded: false`, no sha256) with a `CONTENT_READ_FAILED` receipt entry and **no proposal** — never treated as an empty file. A genuine 0-byte 200 OK text file is triaged normally | 
| Download size | up to 64 MiB per response, read at most `max_response_bytes + 1` bytes so an oversized body is cut off rather than buffered (`RESPONSE_TOO_LARGE`) — every folder-listing page is its own response under this limit; error bodies are capped at 64 KiB |
| Upload size | up to 50 MiB (the connector's limit, no chunked uploads); the planner does not propose uploads |

## Run it on a Fly.io Sprite

Short form — the full runbook with exact commands is in [`docs/sprites-deploy.md`](docs/sprites-deploy.md).

1. `fly sprites create -o <org> hohohold --skip-console`, copy this folder to `/home/sprite/hohohold`.
2. Dashboard → organization → **Sprites → Connectors → Add connector → Box** → approve file access →
   Access Configuration: turn off *Allow all sprites*, set Name Prefix `hohohold` → Save.
3. Inside the Sprite: `sprite-env connectors find box` → `"match": "connected"` with a `gateway_base_url`.
4. Copy `examples/clause.json` to `clause.json` and put your real Box folder IDs in `scope` and the rules.
5. `python3 -m hohohold doctor --clause clause.json` → `ALL CHECKS PASS` (no provider credentials on the Sprite).
6. `python3 -m hohohold run --clause clause.json` → read the Morning Delivery → `review` → `approve` / `decline` → `apply`. Optional seal: export `HOHOHOLD_SEAL_KEY` for a command to have that process seal the receipt (shared-key HMAC), or leave it unset and seal a copy offline with `python3 -m hohohold seal` ([`docs/trust-model.md`](docs/trust-model.md) §3).
7. `python3 -m hohohold demo --out-dir /home/sprite/.hohohold-demo`, then
   `sprite-env service register http --port 8080 --protocol http -- env HOHOHOLD_STATE_DIR=/home/sprite/.hohohold-demo /bin/sh /home/sprite/hohohold/scripts/serve.sh`,
   then `fly sprites config update -o <org> hohohold --url-auth public`. Because the service listens on
   `0.0.0.0`, `/` publishes the minimal public page (counts, verdict, SYNTHETIC FIXTURE banner) for the
   **synthetic demo fixture only**; a real inbox state is withheld on a public host (no counts, no verdict;
   `/verify` and `/api/summary` answer 403 `REAL_STATE_WITHHELD`) unless the owner opts in with
   `--publish-real-summary` (and puts access control in front). The full Nice List page is loopback-only for real state; public Full Page mode is restricted to a positively identified synthetic fixture.
   `--full-page` is refused at startup unless the state is verified synthetic (`synthetic_fixture: true`).
   The view is fixed from the bind host at startup — request
   headers such as `X-Forwarded-For` are never read — and every response carries `Cache-Control: no-store`
   ([`docs/dashboard-and-privacy.md`](docs/dashboard-and-privacy.md)).
8. Optional daily run at 08:00 KST (`0 23 * * *` UTC; Korea has no daylight saving time): `fly sprites automations create -o <org> hohohold morning-delivery --cron '0 23 * * *' --timezone UTC --exec --after sleep_if_woken --timeout 10m -- /bin/sh /home/sprite/hohohold/scripts/morning.sh`.

## Repository layout

```
hohohold/          the agent (standard library only)
  clause.py        Candy Clause manifest and engine (deny-by-default, most restrictive wins)
  gateway.py       Sprites connector gateway client (no credential, no Authorization header)
  mockgateway.py   offline gateway + Box simulator used by the demo and tests
  box.py           Box operations over the gateway
  untrusted.py     heuristic quarantine layer for instruction-shaped content
  planning.py      deterministic triage, deadlines, request extraction from untrusted files
  ledger.py        recorded gateway calls
  receipt.py       Nice List hash chain, seal, offline verifier
  approvals.py     review queue, one-time yes/no, apply
  agent.py         Morning Delivery + the gullible baseline
  report.py        Morning Delivery text and the Nice List HTML page
  server.py        read-only dashboard server
  doctor.py        environment credential scan and setup checks
  demo.py          offline end-to-end demo and comparison
  cli.py           python3 -m hohohold
tests/             453 unittest cases (python3 -m unittest discover -s tests)
examples/          fixture Box account, clause, connector descriptor, generated demo artifacts
                   (receipt, Nice List page, attack_mapping.md, comparison table, ...)
docs/              architecture, trust model, clause reference, demo comparison, dashboard privacy,
                   Sprite runbook, video script, submission fields, limits
scripts/           serve.sh, morning.sh for Sprite services and automations
```

## Docs

- [`docs/architecture.md`](docs/architecture.md) — how one run flows and why each piece exists
- [`docs/trust-model.md`](docs/trust-model.md) — what is guaranteed, what is heuristic, what a forger can and cannot do
- [`docs/clause-reference.md`](docs/clause-reference.md) — manifest syntax, matching rules, origin labels, error codes
- [`docs/demo-comparison.md`](docs/demo-comparison.md) — the 9 untrusted requests mapped to baseline results and receipt events
- [`docs/dashboard-and-privacy.md`](docs/dashboard-and-privacy.md) — what the public dashboard and API expose, and the privacy rule
- [`docs/sprites-deploy.md`](docs/sprites-deploy.md) — Sprite, Box connector, live verification order, public demo URL, automation
- [`docs/demo-video-script.md`](docs/demo-video-script.md) — a 60-second demo script
- [`docs/submission.md`](docs/submission.md) — what each submission field should say
- [`docs/limitations.md`](docs/limitations.md) — honest limits and what was not run live

## Licence

MIT — see [`LICENSE`](LICENSE). Built by Junseong Park for Fly.io Hack-mas 2026.
