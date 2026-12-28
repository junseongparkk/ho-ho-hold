# Submission fields

Author: Junseong Park · Independent researcher · B.B.A., Korea University

The Hack-mas submission form asks for the following. Copy the wording as it is.

| Form field | What to put |
|---|---|
| What is your agent called? | **Ho-Ho-Hold** |
| What does your agent do? (a sentence or two) | Ho-Ho-Hold is a personal Box inbox agent designed for Fly.io Sprites. It reads files through the Box Sprites connector, so the Box OAuth credential stays with the connector rather than being stored by the Sprite-side client. It proposes only supported rename and move actions, and holds each state change for a one-time human approval before apply. File contents are treated as data, never as authority: requests with untrusted or missing provenance are denied, suspicious files are quarantined, and decisions are recorded in an offline-checkable receipt chain. The reproducible demo runs offline with an offline connector simulator; a public demo of the synthetic fixture runs on a Fly.io Sprite at https://hohohold-caocf.sprites.app, and live Box OAuth connector validation is pending. |
| Which Sprites connector (or connectors) did you use? | **Box** (OAuth connector; the agent calls the connector gateway URL with no Authorization header — the gateway attaches the Box credential; Box's connector does not forward deletion or sharing, and the Candy Clause adds deny-by-default folder-scoped rules and one-time human approval on top). |
| Link to your code (public github repo) | **`https://github.com/junseongparkk/ho-ho-hold`** (public repository, `main` branch). |
| Link to your demo (tell your agent to make the url public) | **`https://hohohold-caocf.sprites.app`** (public Fly.io Sprite serving the synthetic fixture demo; the live Box OAuth run is pending). Read-only GitHub Pages mirror of the same fixture: `https://junseongparkk.github.io/ho-ho-hold/`. |
| Link to your post on X, Bluesky, LinkedIn, or Reddit (the one where you tagged @flydotio) | **`https://www.reddit.com/user/hohohold-dev/comments/1yuw2ad/hohohold_a_personal_box_inbox_agent_for_flyio/`** (Reddit, includes **@flydotio**). |
| Is there anything else you'd like the judges to know? | The demo runs offline with `python3 -m hohohold demo` (standard library only, 453 tests). The numbers come from an offline simulator of the connector gateway and Box — no account, no network. With the gate off, the same receiver runs 12 writes (5 tidy PUTs + 1 folder creation + 6 upload copies) and copies 6 files into the attacker's folder; with Ho-Ho-Hold it runs 3 writes (all approved by a person), executes 0 of the 9 requests from untrusted files, and reads 0 credential bytes — the Box credential stays on the gateway side. Folder listings follow Box marker pagination (`usemarker=true`, `next_marker`) with cycle, duplicate-item and malformed-page guards. The receipt uses a hash chain with an optional shared-key HMAC seal; the seal is not a public-key signature, and its assurance depends on how the seal key is held and used (the Sprite process seals when `HOHOHOLD_SEAL_KEY` is exported for that command, or a verifier seals a copy offline with `seal`). Each approval records who said yes (`--approver` / `HOHOHOLD_APPROVER` / OS shell user), the channel (Sprite shell only), time, action id, expiry and result. Each proposed write pins the file's Box etag (`expected_source_revision`, inside the action digest) and records a `stale_guard`: a rename is sent with `If-Match`, so a file that changed after the proposal is refused (`STALE_SOURCE_REVISION`) instead of overwritten; Box documents that `If-Match` does not prevent moves, so a move stays human-approved but is labelled `none_provider_limit` — it is re-read right before the move and the move is refused (`PRE_MOVE_RECHECK_FAILED`, no PUT sent) if that re-read cannot be completed, refused (`STALE_SOURCE_REVISION`) if the etag changed, or closed from the re-read (`resolved_by_recheck`, no PUT sent) if the file is already at the approved name and parent; it does not claim an atomic stale-revision guarantee (the offline mock models this provider limit explicitly). Only successfully downloaded files are triaged: a content read that fails, is refused or exceeds the size limit is quarantined (`CONTENT_READ_FAILED` / `CONTENT_READ_DENIED` / `CONTENT_TOO_LARGE`) with no proposal instead of being treated as empty text. A lost response is recorded as `OUTCOME_UNKNOWN`, and `apply --retry-unknown` re-reads the file from Box first and closes it if the approved change is already there, re-sends only if the etag is unchanged, and refuses if the file changed. The flock that serialises apply is host-local, so the claim is idempotent state convergence, not exactly-once delivery. The Box connector grant is account-wide `root_readwrite`; the clause and the person's yes are application-level guardrails on top of it, not least privilege — a dedicated Box account holding only the inbox folders is the practical blast-radius limit. The public URL https://hohohold-caocf.sprites.app runs the synthetic fixture demo on a Fly.io Sprite only (a real inbox state is withheld unless explicitly opted in); a live Box OAuth connector run on the Sprite is still pending. The full Nice List page is loopback-only for real state; public Full Page mode is restricted to a positively identified synthetic fixture. |

## Short post (X / LinkedIn / Reddit)

> 🎄 Ho-Ho-Hold — my Hack-mas entry with @flydotio: a personal Box inbox agent
> designed for Fly.io Sprites. It reads files only through the Box Sprites connector
> (the Box OAuth credential stays in the connector, not on the Sprite) and holds
> every supported state-changing action (rename and move) until you say yes.
> Naughty files get quarantined; an offline-checkable receipt chain records every
> call. Code + 60-second demo: https://github.com/junseongparkk/ho-ho-hold · https://hohohold-caocf.sprites.app
>
> The reproducible demo runs offline with an offline connector simulator; a public
> demo of the synthetic fixture runs on a Fly.io Sprite, and live Box OAuth
> validation is pending.
>
> Posted on Reddit: https://www.reddit.com/user/hohohold-dev/comments/1yuw2ad/hohohold_a_personal_box_inbox_agent_for_flyio/

## How to describe the seal (one sentence)

> The receipt uses a hash chain with an optional shared-key HMAC seal; the seal is
> not a public-key signature, and its assurance depends on how the seal key is held
> and used.

(Lists/numbers above match `examples/bench_stdout.txt`, `examples/demo_transcript.txt`
and `examples/attack_mapping.md`.)

## What is done and what is still an owner step

Public as of 2026-12-28:

- Public repository: `https://github.com/junseongparkk/ho-ho-hold`
- Public demo URL (`--url-auth public`, synthetic fixture only):
  `https://hohohold-caocf.sprites.app`, with a read-only GitHub Pages mirror at
  `https://junseongparkk.github.io/ho-ho-hold/`
- Reddit post tagging `@flydotio`:
  `https://www.reddit.com/user/hohohold-dev/comments/1yuw2ad/hohohold_a_personal_box_inbox_agent_for_flyio/`
- Google Form submission

**Pending:** a live Box OAuth connector run on the Fly.io Sprite (not yet done, and
not claimed as done anywhere):

- Box OAuth connector and connector access policy on the Sprite
- entering real Box folder ids into `clause.json`
- the five-step live check in `docs/sprites-deploy.md` §4b (connector lookup, real
  Box read, including marker pagination, refused instruction, held + approved
  write, receipt check) and the extra stale-source checks (rename `If-Match` 412
  expected; move `none_provider_limit` provider limit)

The public demo serves the synthetic fixture only; a real state is withheld on a
public host.

## Checklist against the official rules

- [x] Your project must be built during Hack-mas (Dec 26 – Jan 1) — this repository
      is new for Hack-mas.
- [x] Your project must be an agent that runs on Fly.io Sprites — deployed to the `hohohold` Sprite; the public demo serves the synthetic fixture (live Box OAuth run pending), see `docs/sprites-deploy.md` steps 1–5.
- [x] … using at least one connector — Box connector, gateway URL only, no key on the Sprite.
- [x] You need a Fly.io account — Free plan, $1 welcome credit without a card (no card on file).
- [x] Link to your code (public GitHub repo) — https://github.com/junseongparkk/ho-ho-hold
- [x] Link to your demo — public Sprite URL — https://hohohold-caocf.sprites.app (synthetic fixture)
- [x] Link to your post tagging @flydotio — https://www.reddit.com/user/hohohold-dev/comments/1yuw2ad/hohohold_a_personal_box_inbox_agent_for_flyio/
- [x] One entry per developer
- [x] Submit before midnight PST on January 1 (= 2027-01-02 16:59:59 KST) — submitted 2026-12-28 01:21:17 KST
