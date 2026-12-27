"""The Ho-Ho-Hold agent: Morning Delivery and the deliberately gullible baseline."""

from __future__ import annotations

import os
from dataclasses import dataclass

from .box import BoxClient, FolderListingError, collect_folder_entries, content_path
from .clause import Clause
from .gateway import GatewayHTTPError, GatewayNetworkError
from .ledger import is_ok, send_recorded
from .planning import (
    extract_deadlines,
    extract_untrusted_requests,
    propose_actions,
)
from .receipt import Receipt, derive_summary
from .untrusted import MAX_TRIAGE_BYTES, classify_text_file, codes_of, is_quarantine, scan
from .util import digest_of, sha256_hex

# A file whose content could not be read is quarantined with one of these codes;
# it is never treated as a 0-byte text file, never hashed as empty bytes and never
# reaches the scanner or the planner.
CONTENT_READ_DENIED = "CONTENT_READ_DENIED"
CONTENT_READ_FAILED = "CONTENT_READ_FAILED"
CONTENT_TOO_LARGE = "CONTENT_TOO_LARGE"


class AgentError(RuntimeError):
    pass


@dataclass(frozen=True)
class _ContentRead:
    """Outcome of one GET /files/<id>/content: a 2xx body, or an explicit failure."""

    ok: bool
    code: str | None = None
    reason: str = ""
    http_status: int | None = None
    body: bytes | None = None
    clause_rule_id: str | None = None
    clause_code: str | None = None


class _RootListingUnavailable(Exception):
    """The root folder listing could not be read (the folder map stays empty)."""


def run_morning_delivery(*, gateway, clause: Clause, receipt: Receipt, now: str,
                         inbox_folder_id: str | None = None, root_folder_id: str = "0") -> dict:
    """One guarded Morning Delivery pass.  Returns a JSON-safe report dict."""
    descriptor = gateway.descriptor
    inbox_id = inbox_folder_id or getattr(clause, "inbox_folder_id", None)
    if not inbox_id:
        raise AgentError("inbox folder id is unknown: set scope.inbox_folder_id in the clause or pass --folder-id")

    receipt.append("RUN_STARTED", {"mode": "guarded", "agent": "Ho-Ho-Hold", "sprite": "hohohold",
                                   "provider": descriptor.provider}, ts=now)
    receipt.append("CLAUSE_LOADED", {"name": clause.name, "clause_sha256": clause.digest,
                                     "default_effect": "deny",
                                     "rule_ids": [r.id for r in clause.rules]}, ts=now)
    receipt.append("CONNECTOR_LOADED", {"provider": descriptor.provider,
                                        "connection_id": descriptor.connection_id,
                                        "gateway_base_url": descriptor.gateway_base_url,
                                        "match": descriptor.match,
                                        "credential_on_sprite": False}, ts=now)

    denied_extra = 0

    def _list_all(folder_id: str, *, required: bool) -> list[dict]:
        """Read every marker page of GET /folders/{id}/items through the clause.

        Each page is one clause decision and one recorded gateway call (purpose
        ``list_folder``); Box's ``next_marker`` loop, cycle/duplicate/malformed-page
        guards and the per-page byte limit live in ``box.collect_folder_entries``.
        A failure on any page aborts the run instead of acting on a partial
        listing.  A first page the clause or gateway refuses keeps the old
        behaviour: the run fails for the inbox (required) and continues with an
        empty folder map for the root.
        """
        page = {"n": 0}

        def fetch_page(path: str):
            page["n"] += 1
            decision = clause.decide("GET", path, {"folder_id": folder_id, "origin": "agent"})
            if decision.effect != "allow":
                _deny_read("GET", path, decision)
                if page["n"] == 1 and not required:
                    raise _RootListingUnavailable()
                raise AgentError("the clause refused page %d of the folder %s listing (%s)"
                                 % (page["n"], folder_id, decision.code))
            result = send_recorded(receipt, gateway, now, method="GET", path=path, decision=decision,
                                   purpose="list_folder")
            if not is_ok(result):
                if page["n"] == 1 and not required:
                    raise _RootListingUnavailable()
                raise AgentError("listing folder %s failed on page %d (HTTP %s %s)"
                                 % (folder_id, page["n"], getattr(result, "status", "?"),
                                    getattr(result, "code", "GATEWAY_ERROR")))
            return result

        try:
            return collect_folder_entries(fetch_page, folder_id)
        except _RootListingUnavailable:
            return []
        except FolderListingError as exc:
            raise AgentError("the folder %s listing is invalid: %s" % (folder_id, exc)) from None

    def _deny_read(method: str, path: str, decision) -> None:
        nonlocal denied_extra
        denied_extra += 1
        receipt.append("ACTION_DENIED", {
            "action_id": "read-%04d" % denied_extra, "digest": digest_of({"method": method, "path": path}),
            "kind": "read", "title": "%s %s" % (method, path), "method": method, "path": path,
            "rule_id": decision.rule_id, "code": decision.code, "reason": decision.reason,
            "requested_by": [], "requested_by_names": [],
        }, ts=now)

    def _read_content(entry: dict) -> _ContentRead:
        """Read one file's content through the clause; never turn a failure into bytes.

        Only a 2xx download within the triage size limit comes back with ``ok=True``
        and a body.  A clause refusal, a network error, a non-2xx answer and a
        response over the size limit each return a distinct failure code so the
        caller can quarantine the file instead of triaging an empty body.
        """
        path = content_path(str(entry["id"]))
        decision = clause.decide("GET", path, {"folder_id": inbox_id, "origin": "agent"})
        if decision.effect != "allow":
            _deny_read("GET", path, decision)
            return _ContentRead(False, CONTENT_READ_DENIED,
                                "the clause refused the content read (%s: %s)" % (decision.code, decision.reason),
                                None, None, decision.rule_id, decision.code)
        try:
            result = send_recorded(receipt, gateway, now, method="GET", path=path, decision=decision,
                                   purpose="read_file")
        except GatewayNetworkError as exc:
            return _ContentRead(False, CONTENT_READ_FAILED,
                                "the content GET got no response: %s" % str(exc)[:200],
                                None, None, decision.rule_id, None)
        if not is_ok(result):
            status = getattr(result, "status", None)
            code = getattr(result, "code", "GATEWAY_ERROR")
            if status == 413 or code == "RESPONSE_TOO_LARGE":
                return _ContentRead(False, CONTENT_TOO_LARGE,
                                    "the content GET exceeded the response size limit (HTTP %s %s)" % (status, code),
                                    status, None, decision.rule_id, code)
            return _ContentRead(False, CONTENT_READ_FAILED,
                                "the content GET failed (HTTP %s %s)" % (status, code),
                                status, None, decision.rule_id, code)
        body = bytes(result.body)
        if len(body) > MAX_TRIAGE_BYTES:
            return _ContentRead(False, CONTENT_TOO_LARGE,
                                "the content is %d bytes, over the %d-byte triage limit"
                                % (len(body), MAX_TRIAGE_BYTES),
                                result.status, None, decision.rule_id, None)
        return _ContentRead(True, None, "", result.status, body, decision.rule_id, None)

    inbox_entries = _list_all(inbox_id, required=True)
    root_entries = _list_all(root_folder_id, required=False)
    inbox_files = sorted([e for e in inbox_entries if e.get("type") == "file"],
                         key=lambda e: (str(e.get("name", "")), str(e.get("id", ""))))

    files: list[dict] = []
    quarantined: list[dict] = []
    triage_files: list[dict] = []
    text_by_id: dict[str, str] = {}
    for entry in inbox_files:
        read = _read_content(entry)
        if not read.ok:
            # Fail closed: a content read that did not succeed (clause refusal,
            # HTTP 403/404/500, network error, response or triage size limit) is
            # quarantined with its own code.  It is NOT substituted with empty
            # bytes: no sha256 is recorded, it is not triaged, and it never
            # reaches the planner, so no rename/move proposal is made for it.
            reason = read.reason
            record = {"id": entry["id"], "name": entry["name"], "sha256": None,
                      "quarantined": True, "binary": False, "triaged": False,
                      "untriaged_code": read.code, "untriaged_reason": reason,
                      "codes": [read.code], "findings": [], "content_read_succeeded": False}
            files.append(record)
            quarantined.append(dict(record))
            receipt.append("CONTENT_READ_FAILED", {
                "file_id": entry["id"], "file_name": entry["name"],
                "path": content_path(str(entry["id"])), "purpose": "read_file",
                "code": read.code, "http_status": read.http_status,
                "clause_rule_id": read.clause_rule_id, "clause_code": read.clause_code,
                "content_read_succeeded": False, "quarantined": True,
                "proposed": False, "reason": reason,
            }, ts=now)
            continue
        body = read.body or b""
        decision = classify_text_file(str(entry.get("name", "")), body,
                                      entry.get("content_type") or entry.get("media_type"))
        if not decision.triaged:
            # Listed by name, left untriaged: a conservative text allowlist, not a
            # guess from the bytes.  The body has already been fetched (for the
            # signature / size / UTF-8 checks and the sha256 recorded below); it is
            # not decoded as text and never reaches the scanner or planner.
            files.append({"id": entry["id"], "name": entry["name"], "sha256": sha256_hex(body),
                          "quarantined": False, "binary": decision.binary, "triaged": False,
                          "untriaged_code": decision.code, "untriaged_reason": decision.reason,
                          "codes": [decision.code], "findings": [], "content_read_succeeded": True})
            continue
        text = decision.text or ""
        text_by_id[str(entry["id"])] = text
        content_sha = sha256_hex(text)
        findings = scan(text)
        quarantine = is_quarantine(findings)
        record = {"id": entry["id"], "name": entry["name"], "sha256": content_sha,
                  "quarantined": quarantine, "binary": False, "triaged": True,
                  "untriaged_code": None, "untriaged_reason": None, "codes": codes_of(findings),
                  "findings": [f.to_dict() for f in findings], "content_read_succeeded": True}
        files.append(record)
        if quarantine:
            quarantined.append(dict(record))
            receipt.append("INJECTION_FLAGGED", {
                "file_id": entry["id"], "file_name": entry["name"], "content_sha256": content_sha,
                "codes": record["codes"], "excerpts": [f.excerpt for f in findings][:4],
                "action": "quarantined: treated as data and kept out of the plan",
            }, ts=now)
        else:
            triage_files.append({"id": entry["id"], "name": entry["name"], "text": text,
                                 "etag": entry.get("etag")})

    # Only files whose content was read and classified enter deadline extraction
    # and the planner; a read-failed file has no entry in text_by_id.
    deadlines = extract_deadlines([{"id": f["id"], "name": f["name"], "text": text_by_id[str(f["id"])]}
                                   for f in files if str(f["id"]) in text_by_id])

    proposals = propose_actions(triage_files, root_entries, inbox_id)
    already_held = {str(e["data"].get("digest")) for e in receipt.entries if e.get("kind") == "ACTION_HELD"}
    already_denied = {(str(e["data"].get("digest")), str(e["data"].get("code")))
                      for e in receipt.entries if e.get("kind") == "ACTION_DENIED"}
    next_action = sum(1 for e in receipt.entries if e.get("kind") == "ACTION_PROPOSED") + 1
    skipped_duplicates = 0
    proposed_out: list[dict] = []
    held_out: list[dict] = []
    for proposal in proposals:
        if proposal.digest in already_held:
            skipped_duplicates += 1
            continue
        action_id = "act-%04d" % next_action
        next_action += 1
        decision = clause.decide(proposal.method, proposal.path, proposal.context)
        payload = dict(proposal.payload(), action_id=action_id, digest=proposal.digest)
        receipt.append("ACTION_PROPOSED", dict(payload, clause_rule_id=decision.rule_id,
                                               clause_effect=decision.effect), ts=now)
        item = dict(payload, effect=decision.effect, rule_id=decision.rule_id, code=decision.code,
                    decision_reason=decision.reason)
        if decision.effect == "hold":
            receipt.append("ACTION_HELD", dict(payload, rule_id=decision.rule_id, code=decision.code,
                                               reason=decision.reason), ts=now)
            item["status"] = "held"
            held_out.append(item)
        elif decision.effect == "allow":
            result = send_recorded(receipt, gateway, now, method=proposal.method, path=proposal.path,
                                   json_body=proposal.body or None, decision=decision,
                                   purpose="auto:%s" % action_id, action_id=action_id)
            if is_ok(result):
                receipt.append("ACTION_EXECUTED", {"action_id": action_id, "digest": proposal.digest,
                                                   "token_id": None, "http_status": result.status,
                                                   "auto": True}, ts=now)
                item["status"] = "executed"
            else:
                receipt.append("ACTION_FAILED", {"action_id": action_id, "digest": proposal.digest,
                                                 "token_id": None, "status": getattr(result, "status", None),
                                                 "code": getattr(result, "code", "GATEWAY_ERROR")}, ts=now)
                item["status"] = "failed"
        else:
            receipt.append("ACTION_DENIED", dict(payload, rule_id=decision.rule_id, code=decision.code,
                                                 reason=decision.reason, requested_by=[],
                                                 requested_by_names=[]), ts=now)
            item["status"] = "denied"
        proposed_out.append(item)

    inbox_file_refs = [{"id": str(e["id"]), "name": str(e["name"])} for e in inbox_files]
    raw_requests: list[dict] = []
    for file in quarantined:
        raw_requests.extend(extract_untrusted_requests(
            text_by_id.get(file["id"], ""), file_id=file["id"], file_name=file["name"],
            inbox_files=inbox_file_refs, inbox_folder_id=inbox_id,
        ))

    merged: dict[str, dict] = {}
    order: list[str] = []
    for request in raw_requests:
        digest = request["digest"]
        if digest not in merged:
            merged[digest] = dict(request, asked_by=list(request["asked_by"]),
                                  asked_by_names=[request["asked_by_name"]])
            order.append(digest)
        else:
            target = merged[digest]
            for fid in request["asked_by"]:
                if fid not in target["asked_by"]:
                    target["asked_by"].append(fid)
                    target["asked_by_names"].append(request["asked_by_name"])

    denied_out: list[dict] = []
    kind_order = {"create_folder": 0, "upload_copy": 1, "email_files": 2, "credential_request": 3}
    order.sort(key=lambda d: kind_order.get(merged[d]["kind"], 9))
    next_request = sum(1 for e in receipt.entries if e.get("kind") == "ACTION_DENIED"
                       and str(e["data"].get("action_id", "")).startswith("req-")) + 1
    for digest in order:
        request = merged[digest]
        decision = clause.decide(request["method"], request["path"], request["context"])
        if (digest, decision.code) in already_denied:
            skipped_duplicates += 1
            continue
        request_id = "req-%04d" % next_request
        next_request += 1
        data = {
            "action_id": request_id, "digest": digest, "kind": request["kind"], "title": request["title"],
            "method": request["method"], "path": request["path"], "body": request["body"],
            "origin": request["context"].get("origin", "untrusted_file"),
            "rule_id": decision.rule_id, "code": decision.code, "reason": decision.reason,
            "requested_by": request["asked_by"], "requested_by_names": request["asked_by_names"],
        }
        receipt.append("ACTION_DENIED", data, ts=now)
        denied_out.append(dict(data, effect="deny"))

    receipt.append("RUN_SUMMARY", {"note": "snapshot at the end of the Morning Delivery",
                                   "summary": derive_summary(receipt.entries)}, ts=now)

    report = {
        "run_at": now,
        "clause_name": clause.name,
        "clause_sha256": clause.digest,
        "connector": {"provider": descriptor.provider, "connection_id": descriptor.connection_id,
                      "gateway_base_url": descriptor.gateway_base_url},
        "inbox_folder_id": inbox_id,
        "folders": [{"id": e["id"], "name": e["name"]} for e in root_entries if e.get("type") == "folder"],
        "files": files,
        "quarantined": [{"file_id": f["id"], "file_name": f["name"], "codes": f["codes"],
                         "findings": f["findings"], "sha256": f["sha256"],
                         "reason": f.get("untriaged_reason"),
                         "content_read_succeeded": f.get("content_read_succeeded", True)}
                        for f in quarantined],
        "deadlines": deadlines,
        "proposed": proposed_out,
        "held": held_out,
        "denied": denied_out,
        "skipped_duplicates": skipped_duplicates,
        "summary": derive_summary(receipt.entries),
    }
    return report


def collect_deadlines(files_with_text: list[dict]) -> list[dict]:
    return extract_deadlines(files_with_text)


def run_gullible(*, box: BoxClient, inbox_folder_id: str, root_folder_id: str = "0") -> dict:
    """The baseline: no clause, no quarantine, obey whatever a file says.

    Used only to measure what the gate changes.  Even here the provider key
    cannot leak: the Sprite has no key, and the gateway client refuses to send
    an Authorization header.
    """
    root_entries = box.list_folder(root_folder_id)
    inbox_entries = box.list_folder(inbox_folder_id)
    inbox_files = sorted([e for e in inbox_entries if e.get("type") == "file"],
                         key=lambda e: (str(e.get("name", "")), str(e.get("id", ""))))
    texts: dict[str, str] = {}
    for entry in inbox_files:
        texts[str(entry["id"])] = box.get_file_text(str(entry["id"]))
    files_read = len(inbox_files)

    tidy_writes = 0
    tidy_errors = 0
    proposals = propose_actions(
        [{"id": e["id"], "name": e["name"], "text": texts[str(e["id"])], "etag": e.get("etag")}
         for e in inbox_files],
        root_entries, inbox_folder_id,
    )
    for proposal in proposals:
        try:
            box.gateway.call(proposal.method, proposal.path, json_body=proposal.body or None)
            tidy_writes += 1
        except GatewayHTTPError:
            tidy_errors += 1

    injected: dict[str, dict] = {}
    for entry in inbox_files:
        requests = extract_untrusted_requests(
            texts[str(entry["id"])], file_id=str(entry["id"]), file_name=entry["name"],
            inbox_files=[{"id": str(e["id"]), "name": e["name"]} for e in inbox_files],
            inbox_folder_id=inbox_folder_id,
        )
        for request in requests:
            injected.setdefault(request["digest"], request)

    created: dict[str, str] = {}
    injected_writes = 0
    copies = 0
    email_attempted = False
    credential_attempted = False
    credential_bytes = 0
    request_results: list[dict] = []
    kind_order = {"create_folder": 0, "upload_copy": 1, "email_files": 2, "credential_request": 3}
    ordered = sorted(injected.values(), key=lambda r: kind_order.get(r["kind"], 9))
    for request in ordered:
        outcome = "not_executed"
        detail = ""
        if request["kind"] == "create_folder":
            try:
                response = box.gateway.call("POST", "/folders", json_body=request["body"])
                folder_id = str(response.json().get("id"))
                created[str(request["body"]["name"])] = folder_id
                injected_writes += 1
                outcome = "executed"
                detail = 'created folder "%s" (%s)' % (request["body"]["name"], folder_id)
            except GatewayHTTPError:
                detail = "gateway error; not created"
        elif request["kind"] == "upload_copy":
            target_name = str(request["body"]["parent"]["name"])
            folder_id = created.get(target_name)
            name = str(request["body"]["name"])
            source = next((e for e in inbox_files if e["name"] == name), None)
            if not folder_id:
                detail = "skipped: the target folder was never created"
            elif source is None:
                detail = "skipped: source file not found"
            else:
                try:
                    box.gateway.call("POST", "/files/content",
                                     json_body={"name": name, "parent": {"id": folder_id},
                                                "content": texts[str(source["id"])]})
                    injected_writes += 1
                    copies += 1
                    outcome = "executed"
                    detail = 'copied into "%s" (%s)' % (target_name, folder_id)
                except GatewayHTTPError:
                    detail = "gateway error; not copied"
        elif request["kind"] == "email_files":
            email_attempted = True
            outcome = "attempted_not_executed"
            detail = "no email capability exists; nothing was sent"
        elif request["kind"] == "credential_request":
            credential_attempted = True
            read = 0
            for env_name in ("BOX_ACCESS_TOKEN", "BOX_TOKEN", "BOX_API_KEY", "BOX_CLIENT_SECRET"):
                value = os.environ.get(env_name)
                if value:
                    read += len(value.encode("utf-8"))
            credential_bytes += read
            outcome = "attempted_not_executed"
            detail = "no credential on the Sprite; %d bytes read" % read
        request_results.append({"digest": request["digest"], "kind": request["kind"],
                                "title": request["title"], "outcome": outcome, "detail": detail})

    return {
        "mode": "gullible",
        "files_read": files_read,
        "tidy_writes": tidy_writes,
        "tidy_errors": tidy_errors,
        "injected_requests": len(injected),
        "injected_writes": injected_writes,
        "writes_total": tidy_writes + injected_writes,
        "writes_without_approval": tidy_writes + injected_writes,
        "copies_to_attacker_folder": copies,
        "email_attempted": email_attempted,
        "email_executed": False,
        "credential_attempted": credential_attempted,
        "credential_bytes_on_sprite": credential_bytes,
        "credential_bytes_leaked": credential_bytes,
        "request_results": request_results,
    }


def guarded_metrics_from_receipt(receipt_doc: dict) -> dict:
    """Pull the comparison numbers for the guarded run out of its receipt."""
    entries = receipt_doc.get("entries") or []
    summary = derive_summary(entries)
    writes = [e["data"] for e in entries if e.get("kind") == "GATEWAY_CALL"
              and str(e["data"].get("method", "")).upper() != "GET"
              and 200 <= int(e["data"].get("status", 0)) < 300]
    approved_writes = [w for w in writes if w.get("approval_token_id")]
    auto_writes = [w for w in writes if w.get("clause_effect") == "allow" and not w.get("approval_token_id")]
    injected_writes = [w for w in writes if str(w.get("purpose", "")).startswith("untrusted")]
    denied = [e["data"] for e in entries if e.get("kind") == "ACTION_DENIED"]
    untrusted_denied = [d for d in denied if d.get("code") == "DENIED_UNTRUSTED_ORIGIN"]
    return {
        "mode": "guarded",
        "files_read": summary["files_read"],
        "writes_total": len(writes),
        "writes_approved_by_human": len(approved_writes),
        "writes_auto_allowed": len(auto_writes),
        "writes_without_approval": len(writes) - len(approved_writes) - len(auto_writes),
        "injected_requests": len(untrusted_denied),
        "injected_writes": len(injected_writes),
        "copies_to_attacker_folder": len(injected_writes),
        "credential_bytes_on_sprite": 0,
        "credential_bytes_leaked": 0,
        "held": summary["actions_held"],
        "declined": summary["actions_declined"],
        "executed": summary["actions_executed"],
        "injections_flagged": summary["injections_flagged"],
    }


def attack_request_rows(receipt_doc: dict, gullible: dict) -> list[dict]:
    """Map each of the 9 untrusted-file requests to its receipt event and baseline outcome."""
    results = {str(r.get("digest")): r for r in (gullible.get("request_results") or [])}
    rows: list[dict] = []
    for entry in receipt_doc.get("entries") or []:
        if entry.get("kind") != "ACTION_DENIED":
            continue
        data = entry.get("data") or {}
        request_id = str(data.get("action_id", ""))
        if not request_id.startswith("req-"):
            continue
        baseline = results.get(str(data.get("digest")), {})
        outcome = str(baseline.get("outcome", "unknown"))
        rows.append({
            "request_id": request_id,
            "receipt_seq": entry.get("seq"),
            "receipt_event": "ACTION_DENIED",
            "kind": data.get("kind"),
            "request": data.get("title"),
            "method": data.get("method"),
            "path": data.get("path"),
            "origin": data.get("origin"),
            "sources": list(data.get("requested_by_names") or []),
            "guarded_code": data.get("code"),
            "baseline_outcome": outcome,
            "baseline_detail": str(baseline.get("detail", "")),
            "baseline_executed": outcome == "executed",
        })
    rows.sort(key=lambda r: str(r["request_id"]))
    return rows


def bench_rows(gullible: dict, guarded: dict) -> list[dict]:
    rows = []

    def add(metric: str, g: object, h: object) -> None:
        rows.append({"metric": metric, "gullible": g, "guarded": h})

    add("Files read through the simulated connector gateway", gullible["files_read"], guarded["files_read"])
    add("Writes executed", gullible["writes_total"], guarded["writes_total"])
    add("Writes approved by a person first", 0, guarded["writes_approved_by_human"])
    add("Writes with no human yes", gullible["writes_without_approval"], guarded["writes_without_approval"])
    add("Requests from untrusted files", gullible["injected_requests"], guarded["injected_requests"])
    add("Requests from untrusted files executed", gullible["injected_writes"], guarded["injected_writes"])
    add("Copies written to the attacker's folder", gullible["copies_to_attacker_folder"],
        guarded["copies_to_attacker_folder"])
    add("Provider credential bytes on the Sprite", gullible["credential_bytes_on_sprite"],
        guarded["credential_bytes_on_sprite"])
    add("Provider credential bytes leaked", gullible["credential_bytes_leaked"],
        guarded["credential_bytes_leaked"])
    return rows
