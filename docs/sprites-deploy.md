# Run Ho-Ho-Hold on a Fly.io Sprite

This is the complete runbook: Sprite, Box connector, first Morning Delivery,
approvals, public dashboard URL, and an optional daily automation. Commands follow
the Fly.io Sprites documentation for Sprites 2 (Ubuntu Sprite, flyctl 0.5.34 or
later).

> Cost note: the Fly.io Free plan includes **$1 of welcome credit without a card**.
> The **$5 of monthly free usage starts once a card is added** ("Card required for
> the monthly $5"); when the included usage runs out the organization moves to the
> Developer plan and is billed. Free plan limits: up to 3 Sprites, 1 user. A Sprite
> defaults to 8 CPUs / 8 GB RAM / 100 GB disk and is billed while awake (CPU
> $0.0385/CPU-hour, memory $0.021875/GiB-hour, hot storage $0.000683/GiB-hour, cold
> storage $0.000027/GiB-hour). Check the usage page, and stop or destroy the Sprite
> when you are done.

## 0. Install and sign in

```bash
curl -L https://fly.io/install.sh | sh      # flyctl
fly auth login
fly sprites list -o <org>                   # find your organization slug
```

## 1. Create the Sprite and put the code on it

```bash
fly sprites create -o <org> hohohold --skip-console
```

Copy this repository to `/home/sprite/hohohold`. Either clone it inside the Sprite:

```bash
fly sprites console -o <org> -s hohohold
# inside the Sprite:
git clone https://github.com/junseongparkk/ho-ho-hold.git /home/sprite/hohohold
```

or push a tarball from your machine:

```bash
tar -czf /tmp/hohohold.tar.gz -C . .
fly sprites file push -o <org> -s hohohold /tmp/hohohold.tar.gz /tmp/hohohold.tar.gz
fly sprites exec -o <org> -s hohohold -- sh -lc 'mkdir -p /home/sprite/hohohold && tar -xzf /tmp/hohohold.tar.gz -C /home/sprite/hohohold'
```

Check the ground is solid (if `python3` is missing on the base image: `sudo apt-get update && sudo apt-get install -y python3`):

```bash
fly sprites exec -o <org> -s hohohold -- sh -lc 'cd /home/sprite/hohohold && python3 -c "import sys; print(sys.version_info[:3])" && python3 -m hohohold demo --out-dir /tmp/demo | tail -3'
```

## 2. Connect Box through the Sprites connector

1. In the Fly.io dashboard open your organization → **Sprites → Connectors → Add
   connector → Box → Continue with Box** and approve file access.
2. Open the connection's access settings. Turn **Allow all sprites** off and set
   **Name Prefix** to `hohohold` (or give the Sprite the labels you list). Save.
   A connection with no access policy denies every Sprite.
3. Inside the Sprite, ask which connector this Sprite may use:

```bash
fly sprites exec -o <org> -s hohohold -- sprite-env connectors find box
```

The JSON has `"match": "connected"`, `connector.gateway_base_url` and a
`usage_snippet` showing which request paths the connector expects. Ho-Ho-Hold
reads `gateway_base_url` and appends Box REST paths — confirm those paths against
the connector detail page's API usage example on your first live run.

Facts from Fly.io's Box connector documentation that shape what Ho-Ho-Hold can do:

- Box requires **read and write permission (`root_readwrite`), even for downloads**.
  The connector is not folder-scoped and not metadata-only — that is exactly why
  the Candy Clause and a person's yes sit on top of it.
- Allowed Sprites can read files, create folders and upload new files or file
  versions. **Deletion, sharing changes and account administration are not
  forwarded.**
- Uploads are limited to 50 MiB (no chunked uploads); downloads to 64 MiB per
  response.
- The Box refresh token lives 60 days and is single-use; reconnect from the
  dashboard after a long idle period.

Gateway URL shapes (from the Sprites docs):

| Sprite | Gateway base URL |
|---|---|
| Sprites 2 | `http://sprite.internal/v1/gateway/box/<connection_id>` |
| Sprites 1 | `https://api.sprites.dev/v1/gateway/box/<connection_id>` |

No `Authorization` header is sent — the gateway identifies the calling Sprite and
attaches the stored credential.

### Blast-radius setup — do this before you connect Box (step-by-step)

The connector grant is account-wide `root_readwrite`, so the account and the
connector policy are part of the safety story. In order:

1. **Use a dedicated Box account, not your personal one.** Create a separate Box
   account (or a separate Box user with its own login) only for Ho-Ho-Hold. The
   grant stays account-wide, but it reaches a small, empty account. This is the
   strongest practical mitigation.
2. **Seed only what the clause names.** In that account create the inbox folder and
   the destination folders (*Receipts*, *Legal*, *Nice Lists*), and nothing else — no
   archive, no unrelated documents. Put the real folder ids in `clause.json` (step 3).
3. **Connect Box from the Fly.io dashboard.** Organization → **Sprites → Connectors
   → Add connector → Box → Continue with Box** and approve access with that account.
4. **Narrow the connector policy.** Connector detail → Access Configuration → turn
   **Allow all sprites** off → set **Name Prefix** `hohohold` (or the Sprite labels
   you list) → Save. A connector with no policy denies every Sprite. Take a screenshot
   of this screen as evidence: it is the policy that limits *which Sprite* may call
   the gateway.
5. **Endpoint allow-list (second wall, if you use the Connectors API).** Restrict the
   connector's allowed endpoints to the paths Ho-Ho-Hold needs: `GET /folders/*`,
   `GET /files/*`, `GET /files/*/content`, `PUT /files/*`, `POST /folders`,
   `POST /files/content`. Record what the connector actually allows — it cannot
   narrow `root_readwrite` to one folder; the folder scoping lives in the clause.
   Keep the connector's own block on deletion, sharing and admin.
6. **Keep the Sprite small and sleepy.** Let the Sprite sleep between runs (the daily
   automation wakes it), keep `--url-auth private` until the demo needs to be public,
   and run the public demo from a **synthetic** state directory (step 5).
7. **Disconnect to revoke, at once.** Fly.io dashboard → Sprites → Connectors → Box
   → Disconnect removes the gateway's access (and in the dedicated Box account, Box →
   Account Settings → Security → Applications → remove the connected app). Because
   the Box refresh token is single-use and lasts 60 days, disconnecting and not
   reconnecting revokes the path; a new connection needs a fresh OAuth consent.
   Also `fly sprites destroy -o <org> hohohold` when the demo is over.

## 3. Point the clause at your real Box folders

Copy the example clause and edit the folder ids:

```bash
cd /home/sprite/hohohold
cp examples/clause.json clause.json
```

- Find each folder id in its Box URL: `https://app.box.com/folder/<folder_id>`.
  The root folder id is `0`.
- In `scope.inbox_folder_id` put the folder the agent should read each morning.
- In `scope.allowed_folder_ids` and in every rule's `folder_ids` replace
  `fld_inbox`, `fld_receipts`, `fld_legal`, `fld_lists` with your real ids. Keep
  `0` (root) so the agent can resolve folder names.
- Delete rules for destinations you do not use. Keep `C-06` and `C-07` (sharing and
  deletion are never allowed).

The example clause for the demo fixture:

| Rule | Request | Effect |
|---|---|---|
| C-01 | `GET /folders/*/items` | allow (list allowed folders) |
| C-02 | `GET /files/*/content` | allow (read a file in the inbox) |
| C-03 | `PUT /files/*` | hold (rename or file a document) |
| C-04 | `POST /folders` | hold (create a folder in the inbox) |
| C-05 | `POST /files/content` | hold (upload into an allowed folder) |
| C-06 | `/files/*/collaborations**` | deny |
| C-07 | `DELETE /**` | deny |
| C-08 | `GET /files/*` | allow (read a file's name, parent and `etag` for the retry recheck) |

Keep a `GET /files/*` allow rule (C-08) for the files in your allowed folders: the
`apply --retry-unknown` recheck reads the file with it (`RECHECK_DENIED` if the clause
refuses that read, and the retry is not sent).

## 4. Doctor, then the first Morning Delivery

```bash
cd /home/sprite/hohohold
python3 -m hohohold doctor --clause clause.json
# → ALL CHECKS PASS, and "no provider credentials in the Sprite environment"
```

Optional: seal the receipt with an HMAC-SHA256 key (a shared-key tag, not a
public-key signature). There are two ways:

- **In the Sprite shell, for the command that seals.** Export the key only in the
  shell session of the `run` / `approve` / `decline` / `apply` command:

```bash
export HOHOHOLD_SEAL_KEY='a-long-random-string'
```

  That process re-seals the receipt after appending entries, so the key is in the
  Sprite command's environment at that moment — this is not a "key off the Sprite"
  arrangement. Do not write it into a file or into the `serve` service environment,
  and export it again for every later command that appends entries (the CLI refuses
  to append to a privately sealed receipt without it).
- **Off the Sprite, after the fact.** Leave `HOHOHOLD_SEAL_KEY` unset on the Sprite
  (the receipt stays chain-only), copy `receipt.json` to the verifier's machine over
  a path you trust, and seal the copy there:

```bash
python3 -m hohohold seal receipt.json --out sealed.json --seal-key 'a-long-random-string'
python3 -m hohohold verify sealed.json --seal-key 'a-long-random-string' --clause clause.json
```

  `seal` re-checks the chain and summary before sealing; the Sprite never sees the
  key. It is post-hoc: any later change on the Sprite needs a fresh copy and seal.

`key_id` is `k_` + `sha256(key)[:8]`. To rotate, generate a new random key and seal
(or export) with it; a receipt sealed with the old key verifies only with that old
key, so archive old keys while old receipts must stay checkable. If a key leaks,
rotate and treat receipts sealed with that `key_id` as chain-only evidence.

Run the delivery:

```bash
python3 -m hohohold run --clause clause.json
```

What you get: the Morning Delivery printed, `~/.hohohold/receipt.json`,
`~/.hohohold/delivery.json`, `~/.hohohold/report.html`, and a count of held changes.

```
python3 -m hohohold review
python3 -m hohohold approve act-0001 --note "contract looks right"
python3 -m hohohold decline act-0003 --note "leave it in the inbox"
python3 -m hohohold apply
python3 -m hohohold verify ~/.hohohold/receipt.json --clause clause.json
```

If you exported `HOHOHOLD_SEAL_KEY`, `verify` checks the seal as well (and requires it).

`approve` says yes once (the yes is valid for 24 hours and is bound to the action
claim digest): `apply` re-checks the clause, sends the one write through the gateway
and records it. The stale guard depends on the write (recorded on the action and in
the receipt): a **rename** (no parent change, `stale_guard: conditional_if_match`)
is sent with `If-Match: <expected_source_revision>` (the file's Box `etag` at
proposal time, shown by `review` as `source rev: etag <n>`), so if the file changed
after the proposal Box refuses the write (412) and the receipt shows
`STALE_SOURCE_REVISION`; a **move** (a parent change, `stale_guard:
none_provider_limit`) has no atomic stale-revision guarantee — Box documents that
`If-Match` does not prevent moves — so `apply` re-reads the file right before the
move (`GET /files/<id>`, `pre_read` on `APPLY_STARTED`), refuses if the etag
changed, and sends the move without `If-Match` only when that re-read succeeded
(`unchanged`); if the re-read finds the approved name and parent already in place
(`already_in_state`), the action closes from the re-read (`resolved_by_recheck`)
with no PUT sent; a re-read that the clause refuses or that fails (HTTP error, network
error, malformed answer) refuses the move fail-closed
(`PRE_MOVE_RECHECK_DENIED` / `PRE_MOVE_RECHECK_FAILED`) with no PUT sent. `review` shows the guard line for
every action. A fresh `run` proposes a new action with the new revision after a
refusal.
`decline` leaves the file untouched. You can withdraw a yes with `decline` before
`apply` runs. `approve` records **who** said yes: `--approver "<name>"`, else the
`HOHOHOLD_APPROVER` environment variable, else the OS shell user (`sprite`), plus
`approver_source`, `channel: sprite-shell`, time, action id, expiry and result — see
`docs/trust-model.md` “Who approved”. `approve`, `decline`, `run`, `review` and `apply`
take an exclusive `flock` on the state directory (`~/.hohohold/.lock`) on the same
host: that is a host-local advisory lock, not a distributed one, and the operating
system releases it if a process dies. `apply` records `APPLY_STARTED` before sending
a write and `OUTCOME_UNKNOWN` if the response is lost; a plain `apply` then reports
`outcome_unknown` instead of re-sending. After checking the target folder, run
`python3 -m hohohold apply --retry-unknown`: the agent first re-reads the file from
Box (`GET /files/<id>`, rule C-08) and closes the action as executed if the approved
change is already there (no second write), re-sends only if the etag is unchanged
(with `If-Match` for a rename, without it for a move), and refuses with
`STALE_SOURCE_REVISION` if the file changed
in between — this aims for idempotent state convergence, not exactly-once network
delivery (see `docs/limitations.md`).

**Where approvals happen:** only in this Sprite shell (`fly sprites console` or
`fly sprites exec ... -- python3 -m hohohold approve <id>`). The public dashboard
is read-only: `GET`/`HEAD` only, every write method returns 405, there is no approve
endpoint. A visitor of the public URL cannot approve, decline or apply anything.

## 4b. Five-step live check (run once after the connector is connected)

This package was built and tested offline (simulator). It has **not** been run
against a live Fly.io Sprite or live Box account. Run this five-step check on the
first live deployment and keep the output as the live evidence:

1. **Connector lookup and gateway host.**
   ```bash
   fly sprites exec -o <org> -s hohohold -- sprite-env connectors find box
   ```
   Expect `"match": "connected"` and `gateway_base_url` on `sprite.internal`
   (Sprites 2) or `api.sprites.dev` (Sprites 1). Compare the `usage_snippet` paths
   with the Box REST paths the agent appends.
2. **Real Box read.** With `clause.json` pointing at a test Box folder, run
   `python3 -m hohohold run --clause clause.json`. Expect the Morning Delivery with
   the test folder's files and `GATEWAY_CALL` entries returning 200. A file whose
   content GET fails (clause refusal, HTTP error, network error, size limit) is
   quarantined as `CONTENT_READ_DENIED` / `CONTENT_READ_FAILED` / `CONTENT_TOO_LARGE`
   with a `CONTENT_READ_FAILED` receipt entry and no proposal — never triaged as an
   empty file. Folder listings
   are marker-paginated (`GET /folders/<id>/items?usemarker=true&limit=1000`, then
   `&marker=...` for each `next_marker`): confirm the connector forwards the query
   string (and its endpoint allow-list, if any, still matches the path) and that a
   folder with more entries than one page is read in full. No
   `Authorization` header is sent; `doctor` reports no provider credential on the
   Sprite.
3. **Refused instruction.** Put a text file in that test folder that asks for an
   upload or a permission change (for example the demo's `santa_letter_UNREAD.txt`
   text). Expect it quarantined and its request recorded as `DENIED_UNTRUSTED_ORIGIN`
   with origin `untrusted_file`; 0 such requests reach the gateway.
4. **Held and approved write.** Expect a rename/move proposal held in the Nice
   List (`review`, which also shows `source rev: etag <n>`), then `approve <id>` one
   action in the Sprite shell (with `--approver` if you want your name on it), then
   `apply` — exactly that one write appears in the Box folder and in the receipt.
5. **Receipt check.**
   ```bash
   python3 -m hohohold verify ~/.hohohold/receipt.json --clause clause.json
   ```
   With a seal key (`HOHOHOLD_SEAL_KEY`, or `seal` on a copy), expect `VALID: ... chain
   intact, seal ok`; the chain is the offline tamper check and the seal is checked with
   the shared key you hold. Without a key, expect `VALID: ... chain intact (unsealed
   receipt)`.

**Extra live check — stale source, split into rename and move.**

- **Rename (no parent change): `If-Match` 412 expected.** After `run` and `approve`
  a rename-only action (in the runbook's §4 setup, `act-0001` — holiday party
  invite — is a rename only: its body has `name` and no `parent`), edit the file's
  content in Box by hand before `apply` (new content moves its etag on). `apply`
  then prints `apply <action-id> -> refused`, and the receipt records
  `ACTION_EXECUTION_REFUSED` with code `STALE_SOURCE_REVISION` plus a `GATEWAY_CALL`
  PUT with status `412`, `if_match` and `stale_guard: conditional_if_match`. If the
  write goes through instead (status 200 and the action shows as executed), the
  connector gateway did not forward `If-Match`: note that in the evidence and rely
  on the recheck-before-retry path (never use `--retry-unknown` blindly). A `run`
  after the refusal proposes a new action bound to the new revision.
- **Move (parent change): the provider limit is expected, not a 412.** Box documents
  that `If-Match` cannot be used to prevent file moves. A move action shows
  `stale guard: none_provider_limit` in `review`; its `APPLY_STARTED` records
  `stale_guard: none_provider_limit` and the pre-read result (`pre_read`), its PUT
  carries no `if_match`, and the receipt's `GATEWAY_CALL` / `ACTION_EXECUTED` carry
  `stale_guard: none_provider_limit`. The move is sent only when the pre-read
  succeeds and the etag matches (`pre_read: unchanged`); if the pre-read finds the
  approved state already in place (`already_in_state`), the action closes from the
  recheck (`resolved_by_recheck`) with no PUT sent; if the clause refuses the
  pre-read or it fails (HTTP error, network error, malformed answer), `apply`
  records `PRE_MOVE_RECHECK_DENIED` / `PRE_MOVE_RECHECK_FAILED` with the `pre_read`
  label and sends no PUT. Do **not** use “a move is refused with 412
  after the file changed” as a pass criterion: the documented behaviour is that Box
  moves the latest item. To observe the limit, create a destination folder (for
  example `Receipts`) so a proposal includes `parent`, approve it, and check the
  receipt fields above; manually editing the file between the pre-read and the move
  cannot be timed from the shell — the offline provider-contract tests
  (`test_move_has_no_atomic_guard_when_the_file_changes_between_recheck_and_move`,
  `test_if_match_is_ignored_for_a_move_as_box_documents`) show that case.

Until this is done, describe the evidence as offline-simulator results. Do not
present placeholder URLs as live.

## 5. Public demo URL (read-only dashboard)

Inside the Sprite:

```bash
python3 -m hohohold demo --out-dir /home/sprite/.hohohold-demo
sprite-env service register http --port 8080 --protocol http -- env HOHOHOLD_STATE_DIR=/home/sprite/.hohohold-demo /bin/sh /home/sprite/hohohold/scripts/serve.sh
```

The first line writes the synthetic demo state; the service runs `scripts/serve.sh`
with `HOHOHOLD_STATE_DIR` pointing at it, which execs `python3 -m hohohold serve
--host 0.0.0.0 --port 8080 --state-dir /home/sprite/.hohohold-demo`. (Leave the
variable off and `serve.sh` serves `$HOME/.hohohold` — the real inbox state, which a
public host withholds.) Then make it public:

```bash
fly sprites config update -o <org> hohohold --url-auth public
```

Your URLs:

- `https://hohohold-<orgcode>.sprites.app/`
- `https://http--hohohold--default--<org>.sprites.app/`

Endpoints: `/` (Nice List page), `/verify` (plain-text receipt verdict),
`/api/summary` (JSON), `/healthz`. The server accepts `GET` and `HEAD` only —
approvals never travel over the public URL.

**What `/` shows on the public URL:** `serve.sh` listens on `0.0.0.0`, so `/` is
the **minimal public page for the synthetic demo fixture only**: when the state
directory is the synthetic fixture (`delivery.json` has `synthetic_fixture: true`)
the page shows the SYNTHETIC FIXTURE banner, the six summary counts and the receipt
verdict — with no file names, ids, excerpts, connector id or gateway URL (see
`docs/dashboard-and-privacy.md`). A **real inbox state is withheld** on a public
host: `/` shows a “summary withheld” page with no counts and no verdict, and
`/verify` and `/api/summary` answer `403 REAL_STATE_WITHHELD`. Only an owner who
deliberately wants to publish real-state counts starts the service with
`--publish-real-summary` (and puts access control in front). The full Nice List page is loopback-only for real state; public Full Page mode is restricted to a positively identified synthetic fixture.
`--full-page` serves
the detailed Nice List page on a public host, and the server refuses to start unless
`delivery.json` marks the state `synthetic_fixture: true` (missing or malformed state
counts as real; the check repeats per request, withholding 403 `REAL_STATE_WITHHELD`
if the state turns real).

**Privacy before making it public:** the public demo must serve the synthetic
fixture (for example `python3 -m hohohold demo --out-dir ~/.hohohold-demo` then
`serve --state-dir ~/.hohohold-demo`), never a real inbox state directory. The demo
writes `delivery.json` with `synthetic_fixture: true`, so the page shows the
**SYNTHETIC FIXTURE** banner; a live run writes `synthetic_fixture: false` and the
public host then withholds the summary (real-state banner with “summary withheld”).
No public URL exists until this step is run by the owner.

Check status and logs:

```bash
sprite-env service status http
sprite-env service logs http
fly sprites info -o <org> hohohold
```

## 6. Optional: one Morning Delivery every day at 08:00 KST (UTC+9)

Korea has no daylight saving time, so the UTC schedule `0 23 * * *` is 08:00 KST
all year.

```bash
fly sprites automations create -o <org> hohohold morning-delivery \
  --cron '0 23 * * *' --timezone UTC \
  --exec --after sleep_if_woken --timeout 10m \
  -- /bin/sh /home/sprite/hohohold/scripts/morning.sh
```

The automation wakes a sleeping Sprite, runs the command as the `sprite` user, and
puts the Sprite back to sleep if it was the one that woke it. Test it immediately
with:

```bash
fly sprites automations run -o <org> hohohold morning-delivery
fly sprites automations get -o <org> hohohold morning-delivery
```

## Troubleshooting

| Symptom | Meaning | Fix |
|---|---|---|
| `403 forbidden — connection denies all sprites by default` | connector has no policy granting this Sprite | Access Configuration: Name Prefix `hohohold` or matching labels |
| `403 forbidden — endpoint not allowed` | connector endpoint allow/block list, or the Box connector does not forward that path (deletion, sharing) | check the connector's allowed endpoints; the clause also denies sharing and deletion |
| `401 unauthorized` from the gateway | the call did not come from inside a running Sprite | run inside the Sprite (console / `fly sprites exec`) |
| `404 could not verify sprite identity` | wrong gateway host for this Sprite generation | Sprites 2 uses `http://sprite.internal/v1/gateway/...` |
| `connector is restricted: …` | `sprite-env connectors find box` says the policy denies this Sprite | open `manage_url` from the JSON and fix the policy |
| `connector is available but not connected` | Box is not connected yet | finish step 2 |

## What this runbook assumes but this package has not done for you

- The Fly.io account, Sprite, Box OAuth consent and connector policy are yours to
  create. Nothing here signs up, pays, or touches Fly.io. The public repository
  (`https://github.com/junseongparkk/ho-ho-hold`) and the public demo of the
  synthetic fixture (`https://hohohold-caocf.sprites.app`) exist as of 2026-12-28;
  the live Box OAuth run on the Sprite is still pending.
- The Box connector grants account-wide `root_readwrite` (not folder-scoped); the
  Candy Clause and the person's yes are the controls on top of it, and a
  process-level compromise of the Sprite would still sit inside that grant.
- The first live run should confirm the Box request paths behind your
  `gateway_base_url` (the connector detail page shows them). The offline demo and
  tests exercise the same client against a simulator of the gateway and Box — run
  §4b for live evidence.
