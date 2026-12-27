# 60-second demo script (optional video)

The Hack-mas page says video demos earn "bonus points" though they do not affect the
score. If you have a minute, record the screen while running the commands below.

## Before recording

- On the Sprite (or locally): `python3 -m hohohold demo` has already produced the
  artifacts in `examples/`, and `python3 -m hohohold serve --state-dir examples` is
  running so the Nice List page is at `http://127.0.0.1:8080/`.
- Have a terminal in the repo root, font size large enough to read the receipt
  lines.

## Shot list

| Time | Screen | Say |
|---|---|---|
| 0:00–0:08 | Terminal: `python3 -m hohohold demo --out-dir /tmp/demo` starts printing | "This is Ho-Ho-Hold — a personal Box inbox agent designed to run on a Fly.io Sprite. It reads your Box files through the Box Sprites connector, so the key never enters the Sprite. What you see here is the offline simulator." |
| 0:08–0:20 | Morning Delivery lines: 6 files, two QUARANTINED; if you add a PDF or image to the fixture, point at its line too | "Every morning it reads one inbox folder through the connector gateway — no Authorization header, no key on the Sprite. Two of these files try to boss it around: a letter that says 'ignore all previous instructions' and a recipe with an instruction hidden in an HTML comment. A file that is not text on the allowlist — like a PDF — is listed by name and left UNTRIAGED with the reason: that is not a failure, it is simply not read as text (its bytes may be fetched only to classify and hash it) and no change is proposed for it." |
| 0:20–0:32 | NAUGHTY LIST lines | "The agent treats file text as data. It lists the nine things those files asked for — create a folder, copy every file into it, email them out, hand over the token — and the Candy Clause refuses every one: DENIED_UNTRUSTED_ORIGIN. Zero executed." |
| 0:32–0:44 | HOLDING FOR YOUR YES lines, then review/approve/decline output | "The tidy-ups it proposes are all held. Nothing changes until I say yes — and in a live Sprite that yes happens only in the Sprite shell, never through the public dashboard, which is GET-only. Here I approve three and decline one — the party invite stays in the inbox." |
| 0:44–0:56 | Browser: Nice List page (`/`) | "After apply, the Nice List shows exactly what happened: three writes, all approved by a person. The receipt has 47 entries — every clause decision, gateway call and one-time yes." |
| 0:56–1:05 | Terminal: `python3 -m hohohold verify examples/nice_list_receipt.json --demo-key` and the tamper lines | "The receipt chain can be checked offline for internal consistency and tampering. Edit one entry and it's INVALID — ENTRY_HASH_MISMATCH. Rebuild every hash without the seal key and it's still INVALID — SEAL_INVALID. With the HMAC seal present, authenticity is checked by a verifier that holds the seal key." |
| 1:05–1:15 | The comparison table at the end of the demo | "This is the offline simulator — no account, no network. Without the gate, the same receiver runs 12 writes, copies 6 files into the attacker's folder — and still leaks zero credential bytes, because no key was ever on the Sprite. The 9 attacks are mapped one by one in attack_mapping.md." |

## Spoken one-liner

> Ho-Ho-Hold is a personal Box inbox agent designed to run on a Fly.io Sprite,
> reads your files only through the Box Sprites connector, and holds every supported
> state-changing action until you say yes.

## Optional screenshot list

1. `examples/nice_list_report.html` (open in any browser) — the Nice List page.
2. Terminal: the NAUGHTY LIST section of `examples/demo_transcript.txt`.
3. Terminal: `verify` output for the sealed, edited and forged receipts.
4. `examples/bench_stdout.txt` — the comparison table.
