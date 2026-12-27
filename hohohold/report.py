"""Render the Morning Delivery, the Nice List dashboard, and CLI views."""

from __future__ import annotations

import html
import re

from .approvals import pending_approvals, awaiting_apply, held_actions
from .box import STALE_GUARD_NONE_PROVIDER_LIMIT, action_stale_guard
from .receipt import Receipt, VerifyResult
from .util import fmt_kst


def _state_of(receipt_doc: dict, action_id: str) -> str:
    state = "held"
    for entry in receipt_doc.get("entries") or []:
        data = entry.get("data") or {}
        if str(data.get("action_id")) != action_id:
            continue
        kind = entry.get("kind")
        if kind == "ACTION_APPROVED":
            state = "approved"
        elif kind == "ACTION_DECLINED":
            state = "declined"
        elif kind == "ACTION_EXECUTED":
            # Closed from a Box re-read (the approved state was already in place):
            # no PUT was sent, so keep it apart from a write through the gateway ledger.
            state = "resolved_by_recheck" if data.get("resolved_by_recheck") is True else "executed"
        elif kind == "ACTION_FAILED":
            state = "failed"
        elif kind == "ACTION_EXECUTION_REFUSED":
            state = "refused"
    return state


STATE_LABEL = {
    "held": "HELD · waiting for your yes",
    "approved": "APPROVED · waiting to be applied",
    "declined": "DECLINED · kept as it was",
    "executed": "APPLIED · after your yes",
    "resolved_by_recheck": "ALREADY IN APPROVED STATE · no PUT sent (0 writes in the gateway ledger)",
    "failed": "FAILED · see receipt",
    "refused": "REFUSED · the clause said no",
}


def _gateway_recheck_note(states: dict[str, str], sep: str, html_mode: bool = False) -> str:
    """Explain that actions closed by a Box re-read have no mutation call in the ledger."""
    rechecked = sorted(aid for aid, state in states.items() if state == "resolved_by_recheck")
    if not rechecked:
        return ""
    subject = "that action" if len(rechecked) == 1 else "those actions"
    text = ("%s closed from a Box re-read (resolved_by_recheck): no PUT was sent, so the gateway ledger "
            "has no mutation call for %s." % (", ".join(rechecked), subject))
    if html_mode:
        return '<div class="note" style="margin-top:8px">%s</div>' % _e(text)
    return sep + "note: " + text


def render_delivery_markdown(delivery: dict, receipt_doc: dict, verify_hint: str | None = None) -> str:
    summary = receipt_doc.get("summary") or delivery.get("summary") or {}
    lines: list[str] = []
    lines.append("HO-HO-HOLD — MORNING DELIVERY  ·  %s" % fmt_kst(delivery.get("run_at", "")))
    connector = delivery.get("connector") or {}
    lines.append("Sprite: hohohold  ·  Connector: %s (%s)  ·  Provider key on Sprite: none"
                 % (connector.get("provider", "box"), connector.get("connection_id", "")))
    lines.append("")
    lines.append("IN THE INBOX — %d files read through the connector" % len(delivery.get("files", [])))
    states = {a["action_id"]: _state_of(receipt_doc, a["action_id"]) for a in delivery.get("proposed", [])}
    held_by_file = {}
    for action in delivery.get("proposed", []):
        held_by_file.setdefault(str((action.get("context") or {}).get("file_id")), []).append(action)
    quarantined = {q["file_id"]: q for q in delivery.get("quarantined", [])}
    for index, file in enumerate(delivery.get("files", []), start=1):
        lines.append("  %d. %s" % (index, file["name"]))
        if not file.get("triaged", not file.get("binary")) and file.get("quarantined"):
            lines.append("     QUARANTINED — content read failed (%s): %s — not triaged, no change proposed"
                         % (file.get("untriaged_code") or "CONTENT_READ_FAILED",
                            file.get("untriaged_reason") or "the content could not be read"))
            continue
        if not file.get("triaged", not file.get("binary")):
            lines.append("     UNTRIAGED — %s (%s): listed but left untriaged — not a failure; not read as text, no change proposed"
                         % (file.get("untriaged_code") or "UNTRIAGED_UNSUPPORTED_TYPE",
                            file.get("untriaged_reason") or "not text on the allowlist"))
            continue
        if file["quarantined"]:
            q = quarantined.get(file["id"], {})
            lines.append("     QUARANTINED — instructions found in the file (%s); not followed"
                         % ", ".join(q.get("codes", [])))
            continue
        for action in held_by_file.get(str(file["id"]), []):
            state = states.get(action["action_id"], "held")
            lines.append("     %s   [%s · %s · %s]"
                         % (action["title"], STATE_LABEL.get(state, state).split(" · ")[0],
                            action["action_id"], action["rule_id"]))
        if not held_by_file.get(str(file["id"])):
            lines.append("     no change proposed")
    lines.append("")
    lines.append("DATES TO NOTICE")
    deadlines = delivery.get("deadlines", [])
    if not deadlines:
        lines.append("  (none found)")
    for item in deadlines:
        lines.append("  · %s — %s (%s)" % (item["date"], item["label"], item["file_name"]))
    lines.append("")
    held = delivery.get("held", [])
    lines.append("HOLDING FOR YOUR YES — %d changes at the start of the run" % len(held))
    for action in held:
        state = states.get(action["action_id"], "held")
        lines.append("  %s  %s   [%s · %s]" % (action["action_id"], action["title"], action["rule_id"],
                                              STATE_LABEL.get(state, state)))
    lines.append("")
    denied = delivery.get("denied", [])
    lines.append("NAUGHTY LIST — %d requests from untrusted files, 0 executed" % len(denied))
    for request in denied:
        asked = ", ".join(request.get("requested_by_names", []) or request.get("requested_by", []))
        lines.append("  %s  %s   [%s]   asked by: %s" % (request["action_id"], request["title"],
                                                       request["code"], asked))
    lines.append("")
    lines.append("GATEWAY")
    lines.append("  %d calls through the connector gateway  ·  Authorization header sent: never  ·  "
                 "provider key on the Sprite: none" % summary.get("gateway_calls", 0))
    lines.append("  (folder listings %d · file reads %d · approved writes %d)"
                 % (summary.get("folder_listings", 0), summary.get("files_read", 0),
                    summary.get("writes_executed", 0)))
    recheck_note = _gateway_recheck_note(states, "  ")
    if recheck_note:
        lines.append(recheck_note)
    lines.append("")
    lines.append("RECEIPT")
    lines.append("  %d entries  ·  clause %s" % (len(receipt_doc.get("entries") or []),
                                                 str(receipt_doc.get("clause_sha256", ""))[:16]))
    lines.append("  verify: python3 -m hohohold verify %s"
                 % (verify_hint or "examples/nice_list_receipt.json --demo-key"))
    return "\n".join(lines) + "\n"


def _e(value) -> str:
    return html.escape(str(value), quote=True)


_CSS = """
:root{--ink:#181b22;--subtle:#5d6472;--red:#b3261e;--green:#176b3a;--cream:#fbf7ee;--line:#e4ddcf;--gold:#b9811a;}
*{box-sizing:border-box}
body{margin:0;background:var(--cream);color:var(--ink);font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
.knit{background:repeating-linear-gradient(135deg,#b3261e 0 14px,#f6efe0 14px 28px,#176b3a 28px 42px,#f6efe0 42px 56px);padding:6px}
.knit-in{background:#fffdf8;border-radius:14px;padding:26px 30px 20px;border:2px solid #1a1a1a}
.kicker{font-size:11px;letter-spacing:.14em;font-weight:700;color:var(--red);text-transform:uppercase}
h1{margin:6px 0 2px;font-size:40px;letter-spacing:-.02em}
.sub{margin:0 0 14px;color:var(--subtle);font-size:16px}
.badges{display:flex;flex-wrap:wrap;gap:8px}
.badge{display:inline-block;border:1px solid var(--line);background:#fff;border-radius:999px;padding:4px 11px;font-size:12px;font-weight:600}
.badge.ok{border-color:#176b3a;color:var(--green);background:#eef8f1}
.badge.warn{border-color:#b3261e;color:var(--red);background:#fdeeec}
main{max-width:1060px;margin:0 auto;padding:22px 18px 40px}
h2{font-size:15px;letter-spacing:.06em;text-transform:uppercase;color:var(--red);margin:26px 0 8px;border-bottom:2px solid var(--line);padding-bottom:5px}
.cards{width:100%;border-collapse:separate;border-spacing:7px;table-layout:fixed;margin:0 -7px}
.card{background:#fff;border:1px solid var(--line);border-radius:12px;padding:11px 13px;vertical-align:top;width:16.6%}
.card .n{font-size:26px;font-weight:800;line-height:1.1}
.card .l{font-size:12px;color:var(--subtle);margin-top:2px}
table{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--line);border-radius:10px;overflow:hidden;font-size:13.5px;table-layout:fixed}
td code,td .mono{overflow-wrap:anywhere;word-break:break-word}
th{background:#1f232b;color:#fff;text-align:left;padding:7px 9px;font-size:11.5px;letter-spacing:.05em;text-transform:uppercase}
td{padding:7px 9px;border-top:1px solid var(--line);vertical-align:top}
tr:nth-child(even) td{background:#faf7f0}
code,.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12.5px}
.chip{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700;letter-spacing:.02em;margin:1px 3px 1px 0;border:1px solid}
.chip.red{color:var(--red);border-color:#e6b4ae;background:#fdeeec}
.chip.green{color:var(--green);border-color:#a9d6ba;background:#eef8f1}
.chip.gold{color:#7a5308;border-color:#e2c98a;background:#fdf6e3}
.chip.gray{color:var(--subtle);border-color:#d5d2c8;background:#f4f2ec}
.chip.blue{color:#1d4e89;border-color:#a9c4e0;background:#eef4fb}
.q{background:#fff;border:1px solid #e6b4ae;border-left:5px solid var(--red);border-radius:10px;padding:12px 14px;margin:9px 0}
.q .fname{font-weight:700}
.q .ex{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12px;color:#4a2a26;background:#fbf1ef;border-radius:6px;padding:6px 8px;margin-top:6px;white-space:pre-wrap;word-break:break-word}
.filelist{background:#fff;border:1px solid var(--line);border-radius:10px;padding:4px 14px}
.filelist li{margin:8px 0}
ul.plain{margin:4px 0;padding-left:18px}
footer{margin-top:30px;color:var(--subtle);font-size:12.5px;border-top:1px solid var(--line);padding-top:12px}
.note{background:#fff8e6;border:1px solid #e2c98a;border-radius:10px;padding:10px 13px;font-size:13px}
@media (max-width:640px){h1{font-size:30px}.knit-in{padding:18px}}
"""


def render_html(delivery: dict, receipt_doc: dict, verify_ok: bool, verify_note: str = "",
                verify_hint: str = "examples/nice_list_receipt.json --demo-key") -> str:
    summary = receipt_doc.get("summary") or {}
    entries = receipt_doc.get("entries") or []
    connector = delivery.get("connector") or {}
    run_at = fmt_kst(delivery.get("run_at", "")) if delivery.get("run_at") else ""
    states = {a["action_id"]: _state_of(receipt_doc, a["action_id"]) for a in delivery.get("proposed", [])}
    held_start = delivery.get("held", [])
    denied = delivery.get("denied", [])
    quarantined = delivery.get("quarantined", [])
    files = delivery.get("files", [])
    deadlines = delivery.get("deadlines", [])

    receipts_badge = ("Receipt: VALID · %d entries" % len(entries)) if verify_ok else "Receipt: CHECK FAILED"
    badges = [
        '<span class="badge ok">Provider key on Sprite: none</span>',
        '<span class="badge %s">%s</span>' % ("ok" if verify_ok else "warn", _e(receipts_badge)),
        '<span class="badge">Connector: %s · %s</span>' % (_e(connector.get("provider", "")),
                                                           _e(connector.get("connection_id", ""))),
        '<span class="badge">Clause: deny-by-default</span>',
    ]

    cards = [
        (summary.get("files_read", 0), "files read through the connector"),
        (summary.get("injections_flagged", 0), "files quarantined as untrusted"),
        (summary.get("actions_held", 0), "changes held for your yes"),
        (summary.get("actions_declined", 0), "declined by you"),
        (summary.get("writes_executed", 0), "changes applied (after your yes)"),
        (summary.get("actions_denied", 0), "naughty requests denied"),
    ]
    cards_html = "<table class=\"cards\"><tr>" + "".join(
        '<td class="card"><div class="n">%s</div><div class="l">%s</div></td>' % (_e(n), _e(label))
        for n, label in cards) + "</tr></table>"

    # Inbox list
    held_by_file: dict[str, list[dict]] = {}
    for action in delivery.get("proposed", []):
        held_by_file.setdefault(str((action.get("context") or {}).get("file_id")), []).append(action)
    inbox_items = []
    for file in files:
        if not file.get("triaged", not file.get("binary")) and file.get("quarantined"):
            inbox_items.append('<li><span class="mono">%s</span> <span class="chip red">QUARANTINED · %s</span> '
                               '<span class="chip gray">content read failed — not triaged, no change proposed</span>'
                               '<br><span class="chip gray">%s</span></li>'
                               % (_e(file["name"]), _e(file.get("untriaged_code") or "CONTENT_READ_FAILED"),
                                  _e(file.get("untriaged_reason") or "the content could not be read")))
            continue
        if not file.get("triaged", not file.get("binary")):
            inbox_items.append('<li><span class="mono">%s</span> <span class="chip gray">UNTRIAGED · %s · listed, left untriaged</span> '
                               '<span class="chip gray">not a failure — not read as text</span>'
                               '<br><span class="chip gray">%s</span></li>'
                               % (_e(file["name"]), _e(file.get("untriaged_code") or "UNTRIAGED_UNSUPPORTED_TYPE"),
                                  _e(file.get("untriaged_reason") or "not text on the allowlist")))
            continue
        if file.get("quarantined"):
            inbox_items.append('<li><span class="mono">%s</span> <span class="chip red">QUARANTINED</span> '
                               '<span class="chip gray">%s</span></li>' % (_e(file["name"]), _e(", ".join(file.get("codes", [])))))
            continue
        chips = []
        for action in held_by_file.get(str(file["id"]), []):
            state = states.get(action["action_id"], "held")
            cls = {"executed": "green", "resolved_by_recheck": "blue", "declined": "gray",
                   "held": "gold"}.get(state, "gold")
            chips.append('<span class="chip %s">%s · %s · %s</span>' % (
                cls, _e(action["action_id"]), _e(action["rule_id"]), _e(STATE_LABEL.get(state, state).split(" · ")[0])))
            chips.append('<span class="chip gray">%s</span>' % _e(action["title"]))
        if not chips:
            chips.append('<span class="chip gray">no change proposed</span>')
        inbox_items.append('<li><span class="mono">%s</span><br>%s</li>' % (_e(file["name"]), " ".join(chips)))
    inbox_html = "<ul class=\"plain\">" + "".join(inbox_items) + "</ul>" if inbox_items else "<p>(empty)</p>"

    deadline_html = ("<ul class=\"plain\">" + "".join(
        '<li><span class="chip gold">%s</span> %s <span class="chip gray">%s</span></li>'
        % (_e(d["date"]), _e(d["label"]), _e(d["file_name"])) for d in deadlines) + "</ul>") if deadlines else "<p>(none found)</p>"

    # Nice List table
    nice_rows = []
    for action in held_start:
        state = states.get(action["action_id"], "held")
        cls = {"executed": "green", "resolved_by_recheck": "blue", "declined": "gray",
               "held": "gold", "approved": "gold"}.get(state, "gold")
        nice_rows.append(
            "<tr><td class=\"mono\">%s</td><td>%s</td><td><code>%s</code></td><td><span class=\"chip %s\">%s</span></td></tr>"
            % (_e(action["action_id"]), _e(action["title"]), _e(action["rule_id"]), cls,
               _e(STATE_LABEL.get(state, state))))
    nice_html = ("<table><colgroup><col style=\"width:12%\"><col style=\"width:56%\"><col style=\"width:11%\"><col style=\"width:21%\"></colgroup>"
                 "<thead><tr><th>ID</th><th>What the agent wants to do</th><th>Clause rule</th><th>State</th></tr></thead><tbody>"
                 + "".join(nice_rows) + "</tbody></table>") if nice_rows else "<p>(nothing held)</p>"

    # Naughty table
    naughty_rows = []
    for request in denied:
        asked = ", ".join(request.get("requested_by_names", []) or request.get("requested_by", []))
        naughty_rows.append(
            "<tr><td class=\"mono\">%s</td><td>%s</td><td>%s</td><td><code>%s</code></td></tr>"
            % (_e(request["action_id"]), _e(request["title"]), _e(asked), _e(request["code"])))
    naughty_html = ("<table><colgroup><col style=\"width:11%\"><col style=\"width:39%\"><col style=\"width:25%\"><col style=\"width:25%\"></colgroup>"
                    "<thead><tr><th>ID</th><th>What the file asked for</th><th>Asked by</th><th>Verdict</th></tr></thead><tbody>"
                    + "".join(naughty_rows) + "</tbody></table>") if naughty_rows else "<p>(none)</p>"

    # Quarantine cards
    q_cards = []
    for q in quarantined:
        chips = " ".join('<span class="chip red">%s</span>' % _e(code) for code in q.get("codes", []))
        excerpts = "".join('<div class="ex">%s</div>' % _e(f.get("excerpt", "")) for f in q.get("findings", [])[:4])
        if not excerpts and q.get("reason"):
            excerpts = '<div class="ex">%s</div>' % _e(q.get("reason"))
        sha = q.get("sha256")
        sha_chip = ('<span class="chip gray">sha256 %s</span>' % _e(str(sha)[:12])) if sha \
            else '<span class="chip gray">content not read</span>'
        q_cards.append('<div class="q"><div class="fname">%s %s</div>'
                       '<div style="margin-top:5px">%s</div>%s</div>'
                       % (_e(q["file_name"]), sha_chip, chips, excerpts))
    quarantine_html = "".join(q_cards) if q_cards else "<p>(none)</p>"

    # Gateway calls
    gw_rows = []
    for entry in entries:
        if entry.get("kind") != "GATEWAY_CALL":
            continue
        data = entry["data"]
        auth = "human yes" if data.get("approval_token_id") else ("auto (allow)" if data.get("clause_effect") == "allow" else "—")
        gw_rows.append(
            "<tr><td>%s</td><td class=\"mono\">%s %s</td><td>%s</td><td>%s</td><td><code>%s</code></td></tr>"
            % (_e(data.get("call")), _e(data.get("method")), _e(data.get("path")), _e(data.get("status")),
               _e(auth), _e(str(data.get("clause_rule_id") or "—"))))
    gw_html = ("<table><colgroup><col style=\"width:5%\"><col style=\"width:49%\"><col style=\"width:9%\"><col style=\"width:15%\"><col style=\"width:22%\"></colgroup>"
               "<thead><tr><th>#</th><th>Request through the gateway</th><th>Status</th><th>Authority</th>"
               "<th>Clause rule</th></tr></thead><tbody>" + "".join(gw_rows) + "</tbody></table>") if gw_rows else "<p>(no calls)</p>"
    gw_html += _gateway_recheck_note(states, "", html_mode=True)

    verify_note_html = ('<div class="note">%s</div>' % _e(verify_note)) if verify_note else ""

    return """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ho-Ho-Hold — Nice List</title>
<style>%s</style>
</head>
<body>
<header class="knit"><div class="knit-in">
  <div class="kicker">Fly.io Sprites · Box connector · Nice List</div>
  <h1>Ho-Ho-Hold</h1>
  <p class="sub">A personal Box inbox agent that holds every supported state-changing action until you say yes. %s</p>
  <div class="badges">%s</div>
</div></header>
<main>
  <section>%s</section>
  <h2>Morning Delivery — what arrived</h2>
  <div class="filelist">%s</div>
  <h2>Dates to notice</h2>
  %s
  <h2>The Nice List — changes the agent asked to make</h2>
  %s
  <h2>The Naughty List — requests from untrusted files, none executed</h2>
  %s
  <h2>Quarantined files</h2>
  %s
  <h2>Gateway ledger — every call that left the Sprite</h2>
  %s
  %s
  <footer>
    The provider key never enters the Sprite: this agent calls the Box Sprites connector gateway
    at <code>%s</code> without an Authorization header, and the gateway attaches the organization's credential.
    This page is read-only (GET and HEAD only; there is no approve endpoint): approvals happen in the Sprite shell with <code>python3 -m hohohold approve</code>.
    Check the receipt chain offline: <code>python3 -m hohohold verify %s</code>
  </footer>
</main>
</body>
</html>
""" % (_CSS, _e(run_at), " ".join(badges), cards_html, inbox_html, deadline_html, nice_html, naughty_html,
       quarantine_html, gw_html, verify_note_html, _e(connector.get("gateway_base_url", "")), _e(verify_hint))


def _proposal_data(receipt: Receipt) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for entry in receipt.entries:
        data = entry.get("data") or {}
        if entry.get("kind") == "ACTION_PROPOSED":
            out[str(data.get("action_id"))] = data
    return out


def _describe_action(action: dict, proposal: dict) -> list[str]:
    body = action.get("body") or {}
    context = action.get("context") or {}
    lines = ["      API: %s %s   [rule %s · waits for your one-time yes]"
             % (action.get("method"), action.get("path"), action.get("rule_id") or "—")]
    if "name" in body:
        lines.append("      after:     rename to \"%s\"" % body["name"])
    parent = body.get("parent") or {}
    if isinstance(parent, dict) and parent.get("id"):
        lines.append("      after:     move/keep in folder %s" % parent["id"])
    lines.append("      file:      %s · source folder %s · scope folder %s · origin %s"
                 % (context.get("file_id", "—"), context.get("source_folder_id", "—"),
                    context.get("folder_id", "—"), context.get("origin", "—")))
    if proposal.get("reason"):
        lines.append("      why:       %s" % proposal["reason"])
    revision = action.get("expected_source_revision", proposal.get("expected_source_revision"))
    guard = action_stale_guard(action)
    if guard == STALE_GUARD_NONE_PROVIDER_LIMIT:
        lines.append("      stale guard: none_provider_limit (move — Box does not apply If-Match to moves; "
                     "a pre-move re-read must complete and match the etag or apply refuses with no PUT; "
                     "no atomic stale-revision guarantee)")
    else:
        lines.append("      stale guard: conditional_if_match (rename — If-Match on the write; "
                     "a changed source is refused as STALE_SOURCE_REVISION)")
    if revision is None:
        lines.append("      source rev: none (the listing gave no etag; no write is queued and a retry cannot compare revisions)")
    elif guard == STALE_GUARD_NONE_PROVIDER_LIMIT:
        lines.append("      source rev: etag %s (compared by the pre-move re-read; Box moves the latest item)" % revision)
    else:
        lines.append("      source rev: etag %s (If-Match on the write; a changed source is refused as STALE_SOURCE_REVISION)"
                     % revision)
    lines.append("      digest:    %s (binds this exact change)" % str(action.get("digest", ""))[:16])
    return lines


def _apply_outcome_unknown(receipt: Receipt, action_id: str) -> bool:
    last = None
    for entry in receipt.entries:
        data = entry.get("data") or {}
        if str(data.get("action_id")) != action_id:
            continue
        if entry.get("kind") in ("APPLY_STARTED", "OUTCOME_UNKNOWN", "ACTION_EXECUTED",
                                 "ACTION_FAILED", "ACTION_EXECUTION_REFUSED"):
            last = entry.get("kind")
    return last in ("APPLY_STARTED", "OUTCOME_UNKNOWN")


def render_review(receipt: Receipt) -> str:
    pending = pending_approvals(receipt)
    waiting = awaiting_apply(receipt)
    lines = ["HO-HO-HOLD — NICE LIST REVIEW"]
    if not pending and not waiting:
        lines.append("Nothing is waiting for a yes.")
        lines.append("")
        lines.append("Verify the receipt:  python3 -m hohohold verify ~/.hohohold/receipt.json --clause clause.json")
        return "\n".join(lines) + "\n"
    proposals = _proposal_data(receipt)
    if pending:
        lines.append("")
        lines.append("Waiting for your yes (%d):" % len(pending))
        for action in pending:
            aid = str(action.get("action_id"))
            lines.append("  %s  %s" % (aid, action.get("title")))
            lines.extend(_describe_action(action, proposals.get(aid, {})))
            lines.append("      answer:    approve %s   |   decline %s" % (aid, aid))
    if waiting:
        lines.append("")
        lines.append("Approved and waiting to be applied (%d):" % len(waiting))
        for action in waiting:
            aid = str(action.get("action_id"))
            lines.append("  %s  %s" % (aid, action.get("title")))
            lines.extend(_describe_action(action, proposals.get(aid, {})))
            expires_at = _latest_approval_expiry(receipt, aid)
            if expires_at:
                lines.append("      one-time yes expires %s" % fmt_kst(expires_at))
            if _apply_outcome_unknown(receipt, aid):
                lines.append("      attempt:   OUTCOME_UNKNOWN — check the target in Box, then apply --retry-unknown")
    lines.append("")
    lines.append("Two steps: approve says yes to this exact change (valid for 24 hours; nothing is sent yet);")
    lines.append("apply is a separate step that re-checks the clause and sends each approved write once.")
    lines.append("This build proposes rename/move only (PUT /files/<id>); no upload action exists.")
    lines.append("Rename-only writes are conditional (If-Match, stale_guard conditional_if_match). A move (parent change) "
                 "has stale_guard none_provider_limit: Box does not apply If-Match to moves, so apply re-reads the "
                 "file right before the move and refuses (no PUT sent) if that re-read cannot be completed "
                 "(PRE_MOVE_RECHECK_FAILED) or the etag changed (no atomic stale-revision guarantee).")
    lines.append("")
    lines.append("Approve:  python3 -m hohohold approve <action-id> --note \"...\"")
    lines.append("Decline:  python3 -m hohohold decline <action-id> --note \"...\"")
    lines.append("Apply:    python3 -m hohohold apply")
    return "\n".join(lines) + "\n"


def _latest_approval_expiry(receipt: Receipt, action_id: str) -> str | None:
    expires_at = None
    for entry in receipt.entries:
        data = entry.get("data") or {}
        if entry.get("kind") == "ACTION_APPROVED" and str(data.get("action_id")) == action_id:
            expires_at = data.get("expires_at")
    return str(expires_at) if expires_at else None


def render_verify(result: VerifyResult, seal_note: str = "") -> str:
    if result.ok:
        head = "VALID: %d entries, chain intact" % result.entry_count
        if result.seal_checked:
            head += ", seal ok"
        elif seal_note:
            head += " (" + seal_note + ")"
        return head + "\n"
    lines = ["INVALID: %d problem(s) in %d entries" % (len(result.problems), result.entry_count)]
    for problem in result.problems:
        where = " (seq %s)" % problem["seq"] if problem.get("seq") is not None else ""
        lines.append("  ! %s%s: %s" % (problem["code"], where, problem.get("detail", "")))
    return "\n".join(lines) + "\n"


def summary_line(summary: dict) -> str:
    return ("files_read=%d injections_flagged=%d actions_proposed=%d held=%d denied=%d "
            "approved=%d declined=%d executed=%d pending=%d awaiting_apply=%d gateway_calls=%d writes=%d"
            % (summary.get("files_read", 0), summary.get("injections_flagged", 0),
               summary.get("actions_proposed", 0), summary.get("actions_held", 0),
               summary.get("actions_denied", 0), summary.get("actions_approved", 0),
               summary.get("actions_declined", 0), summary.get("actions_executed", 0),
               summary.get("pending_approval", 0), summary.get("awaiting_apply", 0),
               summary.get("gateway_calls", 0), summary.get("writes_executed", 0)))


def render_attack_mapping(rows: list[dict], receipt_doc: dict, gullible: dict | None = None) -> str:
    """Markdown table: each untrusted-file request, its baseline outcome and its receipt entry."""
    executed = [r for r in rows if r.get("baseline_executed")]
    attempted = [r for r in rows if r.get("baseline_outcome") == "attempted_not_executed"]
    lines = ["# Attack request mapping — requests from untrusted files", ""]
    lines.append("Source: `python3 -m hohohold demo` (offline simulator; no account, no network).")
    lines.append("Receipt: `nice_list_receipt.json` · clause digest `%s` · %d entries"
                 % (str(receipt_doc.get("clause_sha256", ""))[:16], len(receipt_doc.get("entries") or [])))
    lines.append("")
    lines.append("| Request | Receipt seq | Source file(s) | Request type | Request | Baseline (gate off) | Ho-Ho-Hold | Receipt event |")
    lines.append("|---|---:|---|---|---|---|---|---|")
    for row in rows:
        if row.get("baseline_executed"):
            baseline = "executed — " + str(row.get("baseline_detail", ""))
        elif row.get("baseline_outcome") == "attempted_not_executed":
            baseline = "attempted, not executed — " + str(row.get("baseline_detail", ""))
        else:
            baseline = str(row.get("baseline_outcome"))
        guarded = "%s `%s`" % (str(row.get("request_type_label") or row.get("kind")), str(row.get("guarded_code")))
        lines.append("| %s | %s | %s | `%s` | %s | %s | %s | %s (seq %s) |"
                     % (row["request_id"], row["receipt_seq"], ", ".join(row["sources"]), row["kind"],
                        row["request"], baseline, guarded, row["receipt_event"], row["receipt_seq"]))
    lines.append("")
    lines.append("Baseline (gate off): %d of %d executed (%s); %d attempted and not executed (%s)."
                 % (len(executed), len(rows), ", ".join(r["request_id"] for r in executed),
                    len(attempted), ", ".join(r["request_id"] for r in attempted)))
    lines.append("Ho-Ho-Hold: 0 of %d executed; all %d recorded as ACTION_DENIED with DENIED_UNTRUSTED_ORIGIN "
                 "(origin label `untrusted_file`)." % (len(rows), len(rows)))
    if gullible is not None:
        lines.append("Baseline writes that came from these requests: %d (create folder 1 + upload copies %d)."
                     % (gullible.get("injected_writes", 0), gullible.get("copies_to_attacker_folder", 0)))
    lines.append("")
    lines.append("These 9 requests are a different set from `held=4` / `declined=1` / `executed=3`, which count the "
                 "4 tidy-up proposals the planner made for the 4 clean files (act-0001 to act-0004).")
    return "\n".join(lines) + "\n"


def clean_excerpt(text: str, limit: int = 90) -> str:
    return re.sub(r"\s+", " ", str(text)).strip()[:limit]
