# Dashboard — what it exposes, and the privacy rule

`python3 -m hohohold serve` (the `http` service on port 8080) is a **read-only**
dashboard: it answers `GET` and `HEAD` only. `POST`, `PUT`, `PATCH`, `DELETE`,
`OPTIONS`, `TRACE` and `CONNECT` return `405 method not allowed: this dashboard is
read-only`; there is no approve endpoint (`GET /approve` is `404`). Approvals run
only in the Sprite shell (`python3 -m hohohold approve` / `decline`).

## Two views of `/`

| Where the server listens | `/` serves | Why |
|---|---|---|
| loopback (`127.0.0.1`, `localhost`, `::1`) | the **full Nice List page** (`report.html`, or the demo's `nice_list_report.html`) | the owner's own screen |
| any other host (for example `0.0.0.0` in the Sprite `http` service), **synthetic fixture** state | the **minimal public page** — counts, receipt verdict and a SYNTHETIC FIXTURE banner | the only state a public URL publishes by default |
| any other host, **real inbox state**, no opt-in | a **withheld page** — REAL INBOX STATE banner, “summary withheld”, no counts, no verdict, no receipt id; `/verify` and `/api/summary` answer `403 REAL_STATE_WITHHELD` | counts and the verdict are metadata too (how much mail, when it was last read) |
| any other host, real state, `--publish-real-summary` | the minimal public page with the REAL INBOX STATE banner | explicit owner opt-in; put access control (`--url-auth private` or your own) in front |

`--full-page` opts in to the full page on a public host. The server enforces this
itself: a non-loopback bind with the full page is **refused at startup**
(`DashboardConfigError`; CLI exit 2) unless the state directory is positively
verified as the synthetic fixture right then — `delivery.json` exists, parses, and
has `synthetic_fixture: true`. A missing, malformed or `false` flag is treated as
real state. While such a server runs, the check is repeated on every request, so a
state that later becomes real is withheld (403 `REAL_STATE_WITHHELD`) instead of
served. Loopback full-page use is never restricted. The server prints which view it
chose at startup. In one sentence: the full Nice List page is loopback-only for real
state; public Full Page mode is restricted to a positively identified synthetic
fixture.

**Why the real state is withheld by default.** Even the six counters and the
verdict are metadata: `files_read` and `writes_executed` tell how busy the inbox is,
and the verdict is a fingerprint of activity timing. The public URL therefore
publishes the **synthetic fixture only** by default (`delivery.json` with
`"synthetic_fixture": true`). A real run writes `"synthetic_fixture": false`; on a
public host the summary is then withheld until the owner sets
`--publish-real-summary` deliberately.

The minimal public page carries **no** file names, folder or file ids, dates,
action titles, quarantine excerpts, connector id or gateway URL. It shows: the
synthetic-fixture or real-state banner, `Read-only · GET and HEAD only`,
`Provider key on Sprite: none` (the Box credential; the optional HMAC seal key is
separate), `Receipt: VALID · <n> entries` (or `CHECK FAILED`), the six
summary counts (`files_read`, `injections_flagged`, `actions_held`,
`actions_declined`, `writes_executed`, `actions_denied`) and the verdict line.

## Endpoints and every field they return

| Endpoint | What it returns | Fields |
|---|---|---|
| `/` (and `/index.html`) — **loopback (always), or public host `--full-page` (verified synthetic only)** | `report.html` (or the demo's `nice_list_report.html`) — the Nice List page | Run time (KST); connector provider, connection id and `gateway_base_url`; clause rule ids and notes via the tables; the six summary counts; **file names**; **dates and labels** extracted from files with the file name; Nice List rows (`action_id`, action title with old/new file name and folder name, rule id, state); Naughty List rows (`action_id`, request title with file names and target folder name, asked-by file names, code); quarantine cards (**file name**, sha256 prefix (12 hex), codes, up to 4 **excerpts of the flagged file text**, 140 chars each); gateway ledger (call #, method + path including file and folder ids, HTTP status, authority, rule id); footer with `gateway_base_url` and the verify command hint |
| `/` (and `/index.html`) — **public host (default)** | minimal public page (**synthetic fixture**) | synthetic-fixture banner; `Read-only · GET and HEAD only`; `Provider key on Sprite: none`; receipt verdict and entry count; six summary counts only; links to `/verify`, `/api/summary`, `/healthz` |
| `/` (and `/index.html`) — **public host, real state, no opt-in** | withheld page | REAL INBOX STATE banner, “summary withheld”, GET/HEAD-only badge, no counts, no verdict, no receipt id |
| `/` (and `/index.html`) — **public host, real state, `--publish-real-summary`** | minimal public page | real-state banner, the six counts and the verdict (same fields as the synthetic page) |
| `/verify` | plain text verdict | `VALID <n> entries` or `INVALID <CODE>[,<CODE>...]`, or `404 NO_RECEIPT`, or `403 REAL_STATE_WITHHELD` on a public host with a real state and no opt-in. No file names, paths, dates or titles |
| `/api/summary` | JSON | Exactly `ok`, `receipt_id` (a hash-derived label), `verify` = `{ok, problems (verification codes), entries}`, `summary` = the 13 counters: `files_read`, `folder_listings`, `gateway_calls`, `writes_executed`, `injections_flagged`, `actions_proposed`, `actions_held`, `actions_denied`, `actions_approved`, `actions_declined`, `actions_executed`, `pending_approval`, `awaiting_apply`. On a public host with a withheld real state: `403` with exactly `published: false` and `error`. No file names, titles or paths |
| `/healthz` | plain text | `ok` |

Response headers on every route: `Content-Type`, `Content-Length`,
`X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
`Cache-Control: no-store`,
`Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'`.
All file-derived text in either page is HTML-escaped (`html.escape`, quotes
included), and the public page is built from counters only — a flagged file's
excerpt is never rendered there.

So: `/verify` and `/api/summary` are low-disclosure (verdict, counts, codes), the
public-host `/` is **also** low-disclosure, while the loopback **full page** is the
one that carries file names, folder names, dates and flagged text excerpts.
"Read-only" does not mean "safe to publish".

## Privacy rule

- **The public host publishes the synthetic fixture only by default.**
  `scripts/serve.sh` listens on `0.0.0.0`, so the Sprite URL shows the minimal
  page (counts and verdict) **when the state directory is the synthetic demo
  fixture**. A **real inbox state is withheld**: the page says so, with no counts,
  no verdict and no receipt id, and `/verify` / `/api/summary` answer
  `403 REAL_STATE_WITHHELD`.
- **Publishing real-state counts is an explicit opt-in.** `--publish-real-summary`
  (or `make_server(..., publish_real_summary=True)`) publishes the six counts and
  the verdict for a real state too. Even then, put access control in front
  (`--url-auth private`, or only enable it for a demo window). Real-state summary
  counts are metadata: they reveal how much mail there is and when the agent last
  ran.
- **Public demo = synthetic fixture.** The public Sprite demo runs against the
  synthetic Box fixture in `examples/fixtures/box_account.json` (fictional files,
  names such as `santa_letter_UNREAD.txt` and `coal@example.invalid`). Run
  `python3 -m hohohold demo --out-dir ~/.hohohold-demo`; the demo writes
  `delivery.json` with `"synthetic_fixture": true`, and the public page then shows
  the green **SYNTHETIC FIXTURE** banner. A live run writes `"synthetic_fixture":
  false`, and the public host shows the red **REAL INBOX STATE — summary withheld**
  page.
- **Real content stays private.** A public `--full-page` server refuses to start
  for a real or unverified state; for a real inbox state use loopback only.
- **File names.** The dashboard accepts both state names: `receipt.json` /
  `report.html` in a live state directory, and the demo artifacts
  `nice_list_receipt.json` / `nice_list_report.html` (so `serve --state-dir examples`
  and a demo out-dir work).
- **Quarantine excerpts are file text.** They appear only on the loopback full page.
- **`/api/summary`** returns only the 13 counters and the verdict (never names,
  titles or paths); on a public host with a withheld real state it answers 403
  with `published: false` and an `error` string.

**Runbook example — what the public URL runs.**

```bash
# the public demo (synthetic fixture only):
python3 -m hohohold demo --out-dir ~/.hohohold-demo
HOHOHOLD_STATE_DIR=~/.hohohold-demo /bin/sh scripts/serve.sh   # 0.0.0.0:8080, synthetic page

# a real state stays withheld on 0.0.0.0; view it on loopback inside the Sprite shell:
python3 -m hohohold serve --host 127.0.0.1 --state-dir ~/.hohohold

# publish real-state counts on purpose (only behind access control):
python3 -m hohohold serve --host 0.0.0.0 --state-dir ~/.hohohold --publish-real-summary
```

The server decides “synthetic” only from `delivery.json` (`synthetic_fixture` must
be exactly `true`). The rule is enforced in `make_server`: the public-host default
(synthetic only), the `--publish-real-summary` opt-in, and the startup refusal of
`--full-page` on a non-loopback host for any state not verified synthetic, rechecked
per request. The tests `test_public_host_withholds_a_real_state_by_default`,
`test_publishing_a_real_state_needs_the_explicit_opt_in`,
`test_loopback_still_serves_a_real_state_in_full`,
`test_public_full_page_refuses_a_real_state_at_startup`,
`test_public_full_page_refuses_missing_or_malformed_state`,
`test_public_full_page_starts_for_a_verified_synthetic_fixture`,
`test_public_full_page_is_withheld_if_the_state_turns_real_after_startup`,
`test_loopback_full_page_is_unaffected_by_the_synthetic_rule` and
`test_serve_cli_refuses_public_full_page_for_a_real_state` cover the views.

## Loopback detection behind the Fly proxy

In a Sprite the dashboard is reached through the Fly proxy: the proxy terminates the
public connection and connects to the `http` service inside the Sprite. A request
that came from the internet can therefore arrive over a local socket and can carry
any header. The server's loopback rule is built for that:

- **The view is fixed from the bind host, not from the request.** `make_server`
  chooses the public minimal page when the host it binds is not one of `127.0.0.1`,
  `localhost`, `::1`, and the full page otherwise. The choice is made once at
  startup. Nothing in a request — client address, `Host`, `X-Forwarded-For`,
  `Forwarded`, `X-Real-IP`, `X-Originating-IP`, `X-Forwarded-Host` or
  `X-Forwarded-Proto` — is ever read or trusted. `scripts/serve.sh` binds `0.0.0.0`, so the
  public service is always the minimal page; the full Nice List page exists only
  when `serve` is started on loopback inside the Sprite shell (`serve --host
  127.0.0.1 --state-dir ~/.hohohold`).
- **Header spoofing is tested.** `test_forwarded_headers_never_grant_the_full_page`
  starts a public-host server and sends `/`, `/index.html` and `/approve` with
  `X-Forwarded-For: 127.0.0.1`, `Forwarded: for=127.0.0.1`, `X-Real-IP: 127.0.0.1`,
  `X-Forwarded-Host: localhost` and `Host: localhost` — the answer is always the
  minimal page (no file names, ids, excerpts, connector id or gateway URL) and
  `/approve` is `404`.
- **Cache and rate.** Every response carries `Cache-Control: no-store`
  (`test_public_responses_disable_caching`). The standard-library server has no
  built-in rate limiter; the public demo is a small read-only page behind the Fly
  proxy, and if rate limiting is wanted it belongs at the proxy or by keeping the
  Sprite asleep outside demo windows.

### Live verification checklist for the public URL (run once after deployment)

1. `curl -sS <public URL>/` → synthetic-fixture (or real-state) banner, counts and
   verdict only; grep the body for file names, file or folder ids, gateway URL,
   connector id and quarantine excerpts → 0 hits.
2. `curl -sS <public URL>/` with `-H 'X-Forwarded-For: 127.0.0.1' -H 'X-Real-IP:
   127.0.0.1' -H 'Forwarded: for=127.0.0.1' -H 'Host: localhost'` → same minimal page,
   byte-for-byte the same title and sections, still no file details.
3. `curl -sS -o /dev/null -w '%{http_code}' -X POST <public URL>/approve` → `405`;
   `GET <public URL>/approve` → `404`.
4. `curl -sS <public URL>/verify` → `VALID <n> entries` only; `/api/summary` → only
   `ok`, `receipt_id`, `verify` and the 13 counters.
5. `curl -sSI <public URL>/ | grep -i cache-control` → `no-store`.
6. Inside the Sprite shell: `curl -sS http://127.0.0.1:8080/` serves the **full** page
   only when `serve` was started on `127.0.0.1`; the public service (`0.0.0.0`) never
   does.
