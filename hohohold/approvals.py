"""The Nice List approval queue: a person's one-time yes or no, then apply.

``apply_approved`` records ``APPLY_STARTED`` before a write leaves the process.  If
the gateway accepted the write but the response was lost, it records
``OUTCOME_UNKNOWN`` instead of guessing: the next ``apply`` will not re-send that
action until the operator confirms with ``retry_unknown=True``.  Before a retry is
sent, ``apply`` re-reads the file from Box (``GET /files/<id>``) and compares its
current name, parent and ``etag`` with the approved change and the
``expected_source_revision`` captured at proposal time:

* already in the approved state -> closed as executed from the recheck, no resend;
* unchanged revision             -> the earlier attempt did not land; the write
  may be re-sent;
* changed since the proposal    -> refused (``STALE_SOURCE_REVISION``); run a fresh
  Morning Delivery and approve the new action.

How a write is protected against a stale source depends on what it changes (the
``stale_guard`` recorded on the action and in the receipt):

* **rename** (no ``parent`` change, ``stale_guard: "conditional_if_match"``) — Box
  supports conditional ``If-Match`` protection for supported file metadata updates
  such as rename, so the send carries ``If-Match: <expected_source_revision>`` and
  a write whose source moved on is refused (412 -> ``STALE_SOURCE_REVISION``).
* **move** (a ``parent`` change, ``stale_guard: "none_provider_limit"``) — Box
  documents that ``If-Match`` does not prevent file moves (Box moves the latest
  item).  A move stays human-approved and digest-bound, and ``apply`` re-reads the
  file immediately before the move (``GET /files/<id>``, clause rule C-08) and
  refuses the operation without sending the PUT if that check cannot be completed
  — the clause refuses the re-read, the read fails or times out, or the answer is
  malformed (``PRE_MOVE_RECHECK_DENIED`` / ``PRE_MOVE_RECHECK_FAILED``, with the
  ``pre_read`` label recorded) — or if the etag changed
  (``STALE_SOURCE_REVISION``).  If the re-read shows Box already in the approved
  state, the action is closed from that re-read (``resolved_by_recheck``) and no
  PUT is sent.  No atomic stale-revision guarantee is claimed: a narrow race
  remains between that re-read and the move request, and the move is not sent as
  a conditional write.

An action with no recorded revision (the listing had no etag) is refused with
``SOURCE_REVISION_UNKNOWN`` before ``APPLY_STARTED`` is written and before anything
is sent.  Re-sending aims for idempotent state convergence, not exactly-once
network delivery.
"""

from __future__ import annotations

import json
from datetime import timedelta

from .box import (
    STALE_GUARD_CONDITIONAL_IF_MATCH,
    STALE_GUARD_NONE_PROVIDER_LIMIT,
    action_stale_guard,
    file_path,
)
from .gateway import GatewayNetworkError
from .ledger import is_ok, send_recorded
from .receipt import Receipt, make_token_id, verify_document
from .util import digest_of, now_iso, parse_iso

APPROVAL_TTL_HOURS = 24
STALE_REFUSAL_CODES = ("STALE_SOURCE_REVISION", "SOURCE_REVISION_UNKNOWN")
PRE_MOVE_RECHECK_FAILED = "PRE_MOVE_RECHECK_FAILED"
PRE_MOVE_RECHECK_DENIED = "PRE_MOVE_RECHECK_DENIED"


class ApprovalError(ValueError):
    pass


def approval_expiry(now: str, ttl_hours: int = APPROVAL_TTL_HOURS) -> str:
    """ISO timestamp after which a one-time yes stops being usable."""
    return now_iso(parse_iso(now) + timedelta(hours=ttl_hours))


def is_approval_expired(approval: dict | None, now: str) -> bool:
    if not approval:
        return False
    expires_at = approval.get("expires_at")
    if not expires_at:
        return False
    try:
        return parse_iso(now) > parse_iso(str(expires_at))
    except ValueError:
        return False


def held_actions(receipt: Receipt) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for entry in receipt.entries:
        if entry.get("kind") == "ACTION_HELD":
            data = entry["data"]
            out[str(data.get("action_id"))] = data
    return out


def _closed(receipt: Receipt) -> tuple[set[str], set[str], set[str]]:
    approved: set[str] = set()
    declined: set[str] = set()
    executed: set[str] = set()
    for entry in receipt.entries:
        data = entry.get("data") or {}
        aid = str(data.get("action_id"))
        if entry.get("kind") == "ACTION_APPROVED":
            approved.add(aid)
        elif entry.get("kind") == "ACTION_DECLINED":
            declined.add(aid)
        elif entry.get("kind") == "ACTION_EXECUTED":
            executed.add(aid)
    return approved, declined, executed


def _approvals_for(receipt: Receipt, action_id: str) -> list[dict]:
    return [entry["data"] for entry in receipt.entries
            if entry.get("kind") == "ACTION_APPROVED"
            and str((entry.get("data") or {}).get("action_id")) == action_id]


def _expired_refusals(receipt: Receipt) -> set[str]:
    """Actions whose latest yes was refused for expiry and has not been renewed."""
    refused: set[str] = set()
    for entry in receipt.entries:
        data = entry.get("data") or {}
        aid = str(data.get("action_id"))
        kind = entry.get("kind")
        if kind == "ACTION_EXECUTION_REFUSED" and data.get("code") == "APPROVAL_EXPIRED":
            refused.add(aid)
        elif kind == "ACTION_APPROVED" and aid in refused:
            refused.discard(aid)
    return refused


def pending_approvals(receipt: Receipt) -> list[dict]:
    """Held actions still waiting for a person's yes or no."""
    held = held_actions(receipt)
    approved, declined, _executed = _closed(receipt)
    expired = _expired_refusals(receipt)
    out = []
    for aid, data in held.items():
        if (aid not in approved or aid in expired) and aid not in declined:
            out.append(data)
    out.sort(key=lambda d: str(d.get("action_id")))
    return out


def awaiting_apply(receipt: Receipt) -> list[dict]:
    held = held_actions(receipt)
    approved, declined, executed = _closed(receipt)
    expired = _expired_refusals(receipt)
    stale = _stale_refusals(receipt)
    out = []
    for aid, data in held.items():
        if (aid in approved and aid not in declined and aid not in executed and aid not in expired
                and aid not in stale):
            out.append(data)
    out.sort(key=lambda d: str(d.get("action_id")))
    return out


def _stale_refusals(receipt: Receipt) -> set[str]:
    """Actions refused because the source changed in Box; they need a fresh proposal."""
    refused: set[str] = set()
    for entry in receipt.entries:
        data = entry.get("data") or {}
        aid = str(data.get("action_id"))
        kind = entry.get("kind")
        if kind == "ACTION_EXECUTION_REFUSED" and data.get("code") in STALE_REFUSAL_CODES:
            refused.add(aid)
        elif kind == "ACTION_APPROVED" and aid in refused:
            refused.discard(aid)
    return refused


def _approval_for(receipt: Receipt, action_id: str) -> dict | None:
    found = None
    for entry in receipt.entries:
        if entry.get("kind") == "ACTION_APPROVED" and str(entry["data"].get("action_id")) == action_id:
            found = entry["data"]
    return found


def _latest_action_entry(receipt: Receipt, action_id: str) -> dict | None:
    """The latest lifecycle entry for an action (gateway calls are the ledger, not a state)."""
    latest = None
    for entry in receipt.entries:
        data = entry.get("data") or {}
        if str(data.get("action_id")) != action_id:
            continue
        if entry.get("kind") == "GATEWAY_CALL":
            continue
        latest = entry
    return latest


def _already_refused(receipt: Receipt, action_id: str, token_id: str, code: str) -> bool:
    """True when the latest entry for the action already records this exact refusal."""
    latest = _latest_action_entry(receipt, action_id)
    if latest is None or latest.get("kind") != "ACTION_EXECUTION_REFUSED":
        return False
    data = latest.get("data") or {}
    return data.get("code") == code and str(data.get("token_id") or "") == token_id


def approve_action(receipt: Receipt, action_id: str, *, now: str, note: str = "",
                   approver: str = "operator", approver_source: str = "default",
                   channel: str = "sprite-shell") -> dict:
    held = held_actions(receipt)
    if action_id not in held:
        raise ApprovalError("no held action with id %r" % action_id)
    approvals = _approvals_for(receipt, action_id)
    if approvals and not is_approval_expired(approvals[-1], now):
        raise ApprovalError("action %s was already approved" % action_id)
    approved, declined, executed = _closed(receipt)
    if action_id in declined:
        raise ApprovalError("action %s was declined and cannot be approved" % action_id)
    if action_id in executed:
        raise ApprovalError("action %s was already executed" % action_id)
    data = held[action_id]
    digest = str(data.get("digest"))
    token_id = make_token_id(receipt, action_id, digest, approval_index=len(approvals))
    return receipt.append("ACTION_APPROVED", {
        "action_id": action_id, "digest": digest, "token_id": token_id,
        "approver": approver, "approver_source": approver_source, "channel": channel,
        "result": "approved", "note": note, "title": data.get("title", ""),
        "expires_at": approval_expiry(now),
    }, ts=now)


def decline_action(receipt: Receipt, action_id: str, *, now: str, note: str = "",
                   approver: str = "operator", approver_source: str = "default",
                   channel: str = "sprite-shell") -> dict:
    held = held_actions(receipt)
    if action_id not in held:
        raise ApprovalError("no held action with id %r" % action_id)
    approved, declined, executed = _closed(receipt)
    if action_id in executed:
        raise ApprovalError("action %s was already executed" % action_id)
    if action_id in declined:
        raise ApprovalError("action %s was already declined" % action_id)
    data = held[action_id]
    return receipt.append("ACTION_DECLINED", {
        "action_id": action_id, "digest": data.get("digest"), "approver": approver,
        "approver_source": approver_source, "channel": channel, "result": "declined",
        "note": note, "title": data.get("title", ""),
    }, ts=now)


def _unresolved_attempt(receipt: Receipt, action_id: str) -> bool:
    """True when the last apply outcome for this action is unknown.

    Either an ``OUTCOME_UNKNOWN`` was recorded for a lost response, or an
    ``APPLY_STARTED`` was written and the process died before any outcome could be
    recorded.  Both mean: the write may or may not have reached Box.
    """
    last = None
    for entry in receipt.entries:
        data = entry.get("data") or {}
        if str(data.get("action_id")) != action_id:
            continue
        if entry.get("kind") in ("APPLY_STARTED", "OUTCOME_UNKNOWN", "ACTION_EXECUTED", "ACTION_FAILED",
                                 "ACTION_EXECUTION_REFUSED"):
            last = entry.get("kind")
    return last in ("APPLY_STARTED", "OUTCOME_UNKNOWN")


def _revision_of(action: dict) -> str | None:
    raw = action.get("expected_source_revision")
    if isinstance(raw, bool) or not isinstance(raw, (str, int)):
        return None
    text = str(raw).strip()
    return text or None


def _file_state(payload) -> dict:
    if not isinstance(payload, dict):
        return {}
    parent = payload.get("parent") if isinstance(payload.get("parent"), dict) else {}
    return {"name": payload.get("name"), "parent_id": parent.get("id"), "etag": payload.get("etag")}


def _matches_desired(state: dict, action: dict) -> bool:
    """True when the file in Box already shows the approved change (name and/or parent)."""
    body = action.get("body") or {}
    if "name" in body and state.get("name") != body.get("name"):
        return False
    parent = body.get("parent") if isinstance(body.get("parent"), dict) else {}
    if parent.get("id") and state.get("parent_id") != parent.get("id"):
        return False
    return True


def _refuse(receipt: Receipt, action_id: str, digest: str, token_id: str, rule_id, code: str,
            reason: str, now: str) -> None:
    if not _already_refused(receipt, action_id, token_id, code):
        receipt.append("ACTION_EXECUTION_REFUSED", {
            "action_id": action_id, "digest": digest, "token_id": token_id,
            "rule_id": rule_id, "code": code, "reason": reason,
        }, ts=now)


STALE_NOTE = ("the file changed in Box since this action was proposed; run a fresh Morning Delivery "
              "and approve the new action")


def _refuse_pre_move(receipt: Receipt, action_id: str, digest: str, token_id: str, rule_id,
                     code: str, pre_read: str, reason: str, now: str) -> None:
    """Record a fail-closed pre-move refusal (deduplicated by code, pre_read and token)."""
    latest = _latest_action_entry(receipt, action_id)
    if latest is not None and latest.get("kind") == "ACTION_EXECUTION_REFUSED":
        data = latest.get("data") or {}
        if (data.get("code") == code and data.get("pre_read") == pre_read
                and str(data.get("token_id") or "") == token_id):
            return
    receipt.append("ACTION_EXECUTION_REFUSED", {
        "action_id": action_id, "digest": digest, "token_id": token_id,
        "rule_id": rule_id, "code": code, "pre_read": pre_read, "reason": reason,
    }, ts=now)


def _pre_move_recheck(receipt: Receipt, gateway, clause, now: str, *, action: dict, action_id: str,
                      digest: str, token_id: str, decision, revision: str, path: str):
    """Fail-closed re-read of the source file immediately before a move write.

    Box documents that ``If-Match`` does not prevent file moves, so a move has no
    atomic stale-revision guarantee.  Before sending it, ``apply`` reads the file
    (``GET /files/<id>``, clause rule ``C-08``) and compares the current etag with
    the revision captured at proposal time.  The move PUT is sent only when that
    re-read succeeds and the etag is unchanged (``unchanged``); a changed file is
    refused with ``STALE_SOURCE_REVISION`` and nothing is moved.  When the re-read
    cannot be completed — the clause refuses it (``clause_denied``), the gateway
    answers non-2xx (``failed_http_<status>``), cannot be reached (``unavailable``)
    or returns a malformed file object (``malformed``) — the move is refused
    (``PRE_MOVE_RECHECK_DENIED`` / ``PRE_MOVE_RECHECK_FAILED``) with the
    ``pre_read`` label recorded on the refusal, and no PUT is sent.  The action
    stays approved and awaiting apply, so a later ``apply`` retries the re-read.
    If the re-read shows Box already in the approved state (``already_in_state``),
    the caller closes the action from that re-read (``resolved_by_recheck``) and
    sends no PUT.  A change after this re-read and before the move is not caught
    (TOCTOU).  Returns ``(pre_read_label, refusal_result_or_None, observed_or_None)``;
    ``observed`` carries the re-read's ``revision`` (etag) and ``http_status`` when
    the label is ``already_in_state``.
    """
    context = action.get("context") or {}
    file_id = str(context.get("file_id") or path.rsplit("/", 1)[-1])
    recheck_path = file_path(file_id)
    pre_decision = clause.decide("GET", recheck_path, {
        "folder_id": context.get("folder_id"), "file_id": file_id, "origin": "agent"})
    if pre_decision.effect != "allow":
        label = "clause_denied"
        _refuse_pre_move(
            receipt, action_id, digest, token_id, pre_decision.rule_id, PRE_MOVE_RECHECK_DENIED, label,
            "the clause does not allow GET %s to recheck the source before the move (%s); the move was "
            "not sent (fail closed). Re-run apply once the re-check read is allowed (rule C-08), or "
            "decline this action." % (recheck_path, pre_decision.code), now)
        return label, {"action_id": action_id, "status": "refused", "code": PRE_MOVE_RECHECK_DENIED,
                       "pre_read": label}, None
    try:
        result = send_recorded(receipt, gateway, now, method="GET", path=recheck_path, decision=pre_decision,
                               purpose="recheck_pre_move:%s" % action_id, action_id=action_id)
    except GatewayNetworkError as exc:
        label = "unavailable"
        _refuse_pre_move(
            receipt, action_id, digest, token_id, pre_decision.rule_id, PRE_MOVE_RECHECK_FAILED, label,
            "the pre-move re-read GET %s could not reach the gateway (%s); the move was not sent "
            "(fail closed). Re-run apply when the re-read can be completed." % (recheck_path, str(exc)[:200]),
            now)
        return label, {"action_id": action_id, "status": "refused", "code": PRE_MOVE_RECHECK_FAILED,
                       "pre_read": label}, None
    if not is_ok(result):
        status = getattr(result, "status", "?")
        label = "failed_http_%s" % status
        _refuse_pre_move(
            receipt, action_id, digest, token_id, pre_decision.rule_id, PRE_MOVE_RECHECK_FAILED, label,
            "the pre-move re-read GET %s failed (HTTP %s %s); the move was not sent (fail closed). "
            "Re-run apply when the re-read can be completed."
            % (recheck_path, status, getattr(result, "code", "error")), now)
        return label, {"action_id": action_id, "status": "refused", "code": PRE_MOVE_RECHECK_FAILED,
                       "pre_read": label}, None
    try:
        payload = result.json()
        if not isinstance(payload, dict):
            raise ValueError("the file answer is not a JSON object")
        state = _file_state(payload)
    except (ValueError, json.JSONDecodeError):
        label = "malformed"
        _refuse_pre_move(
            receipt, action_id, digest, token_id, pre_decision.rule_id, PRE_MOVE_RECHECK_FAILED, label,
            "the pre-move re-read GET %s returned a malformed file object; the move was not sent "
            "(fail closed). Re-run apply when the re-read can be completed." % recheck_path, now)
        return label, {"action_id": action_id, "status": "refused", "code": PRE_MOVE_RECHECK_FAILED,
                       "pre_read": label}, None
    if _matches_desired(state, action):
        # Box already shows the approved change: the caller closes the action from this
        # re-read (resolved_by_recheck) and sends no PUT.
        return "already_in_state", None, {"revision": state.get("etag"), "http_status": result.status}
    if str(state.get("etag")) != revision:
        _refuse(receipt, action_id, digest, token_id, decision.rule_id, "STALE_SOURCE_REVISION",
                "the pre-move re-read found etag %s in Box, not the expected %s; the move was not sent. %s"
                % (state.get("etag"), revision, STALE_NOTE), now)
        return "changed", {"action_id": action_id, "status": "refused", "code": "STALE_SOURCE_REVISION"}, None
    return "unchanged", None, None


def apply_approved(receipt: Receipt, gateway, clause, *, now: str, retry_unknown: bool = False) -> list[dict]:
    """Send each approved action once, recording every attempt.

    The state-directory lock that serialises concurrent callers is host-local
    (same state directory, same host).  A lost response leaves ``OUTCOME_UNKNOWN``
    in the receipt; the action is not re-sent until the caller passes
    ``retry_unknown=True``.  Before a retry is sent the file is re-read from Box and
    compared with the approved change and the revision captured at proposal time
    (see the module docstring).  The stale guard follows the action's body: a
    rename sends ``If-Match`` (``conditional_if_match``); a move sends no
    conditional header and re-reads the file right before the write
    (``none_provider_limit``) — the move is refused without a PUT if that re-read
    cannot be completed (``PRE_MOVE_RECHECK_DENIED`` / ``PRE_MOVE_RECHECK_FAILED``)
    or the etag changed.  An approved action without an
    ``expected_source_revision`` is refused (``SOURCE_REVISION_UNKNOWN``) with no
    write sent and no ``APPLY_STARTED``.
    """
    results: list[dict] = []
    held = held_actions(receipt)
    approved, declined, executed = _closed(receipt)
    for action_id in sorted(a for a in held if a in approved and a not in declined and a not in executed):
        action = held[action_id]
        approval = _approval_for(receipt, action_id) or {}
        digest = str(action.get("digest"))
        token_id = str(approval.get("token_id") or "")
        if approval.get("digest") != digest:
            receipt.append("ACTION_FAILED", {"action_id": action_id, "digest": digest, "token_id": token_id,
                                             "status": None, "code": "APPROVAL_DIGEST_MISMATCH"}, ts=now)
            results.append({"action_id": action_id, "status": "failed", "code": "APPROVAL_DIGEST_MISMATCH"})
            continue
        if is_approval_expired(approval, now):
            _refuse(receipt, action_id, digest, token_id, None, "APPROVAL_EXPIRED",
                    "the one-time yes expired at %s; approve the action again" % approval.get("expires_at"), now)
            results.append({"action_id": action_id, "status": "refused", "code": "APPROVAL_EXPIRED"})
            continue
        latest = _latest_action_entry(receipt, action_id)
        if (latest is not None and latest.get("kind") == "ACTION_EXECUTION_REFUSED"
                and (latest.get("data") or {}).get("code") in STALE_REFUSAL_CODES):
            code = str(latest["data"]["code"])
            results.append({"action_id": action_id, "status": "refused", "code": code, "note": STALE_NOTE})
            continue
        decision = clause.decide(action.get("method", ""), action.get("path", ""), action.get("context") or {})
        if decision.effect == "deny":
            _refuse(receipt, action_id, digest, token_id, decision.rule_id, decision.code, decision.reason, now)
            results.append({"action_id": action_id, "status": "refused", "code": decision.code})
            continue
        unresolved = _unresolved_attempt(receipt, action_id)
        if unresolved and not retry_unknown:
            # An earlier attempt may already have changed Box.  Do not re-send on our
            # own: the operator checks the target and reruns with --retry-unknown.
            results.append({"action_id": action_id, "status": "outcome_unknown", "code": "OUTCOME_UNKNOWN",
                            "note": "an earlier attempt has no recorded outcome; check the target in Box and "
                                    "rerun with --retry-unknown to recheck Box and re-send if the source is unchanged"})
            continue
        body = action.get("body") or None
        method = str(action.get("method"))
        path = str(action.get("path"))
        context = action.get("context") or {}
        revision = _revision_of(action)
        stale_guard = action_stale_guard(action)
        retry_rechecked = False
        if unresolved and retry_unknown:
            # Re-read the file before any retry: never resend over a newer Box state.
            file_id = str(context.get("file_id") or path.rsplit("/", 1)[-1])
            recheck_path = file_path(file_id)
            recheck_decision = clause.decide("GET", recheck_path, {
                "folder_id": context.get("folder_id"), "file_id": file_id, "origin": "agent"})
            if recheck_decision.effect != "allow":
                _refuse(receipt, action_id, digest, token_id, recheck_decision.rule_id, "RECHECK_DENIED",
                        "the clause does not allow GET %s to recheck the source before a retry (%s)"
                        % (recheck_path, recheck_decision.code), now)
                results.append({"action_id": action_id, "status": "refused", "code": "RECHECK_DENIED"})
                continue
            try:
                recheck = send_recorded(receipt, gateway, now, method="GET", path=recheck_path,
                                        decision=recheck_decision, purpose="recheck_revision:%s" % action_id,
                                        action_id=action_id)
            except GatewayNetworkError as exc:
                receipt.append("OUTCOME_UNKNOWN", {"action_id": action_id, "digest": digest, "token_id": token_id,
                                                   "method": method, "path": path, "code": "OUTCOME_UNKNOWN",
                                                   "reason": ("recheck failed: %s" % exc)[:200]}, ts=now)
                results.append({"action_id": action_id, "status": "outcome_unknown", "code": "OUTCOME_UNKNOWN",
                                "note": "the recheck could not reach the gateway; nothing was re-sent"})
                continue
            if not is_ok(recheck):
                code = "STALE_SOURCE_REVISION" if getattr(recheck, "status", None) == 404 else "RECHECK_FAILED"
                reason = ("the file is no longer in Box (GET %s -> %s)" % (recheck_path, getattr(recheck, "status", None))
                          if code == "STALE_SOURCE_REVISION"
                          else "the recheck GET %s failed (%s); nothing was re-sent"
                               % (recheck_path, getattr(recheck, "code", "error")))
                _refuse(receipt, action_id, digest, token_id, recheck_decision.rule_id, code, reason, now)
                results.append({"action_id": action_id, "status": "refused", "code": code})
                continue
            try:
                state = _file_state(recheck.json())
            except (ValueError, json.JSONDecodeError):
                state = {}
            if _matches_desired(state, action):
                # The earlier attempt did land: close the action from Box's current state.
                receipt.append("ACTION_EXECUTED", {"action_id": action_id, "digest": digest, "token_id": token_id,
                                                   "http_status": recheck.status, "auto": False,
                                                   "resolved_by_recheck": True,
                                                   "observed_revision": state.get("etag"),
                                                   "stale_guard": stale_guard}, ts=now)
                results.append({"action_id": action_id, "status": "executed", "http_status": recheck.status,
                                "resolved_by_recheck": True, "stale_guard": stale_guard})
                continue
            if revision is None:
                _refuse(receipt, action_id, digest, token_id, recheck_decision.rule_id, "SOURCE_REVISION_UNKNOWN",
                        "the proposal recorded no expected_source_revision (the listing had no etag), so the "
                        "current Box state cannot be compared; nothing was re-sent. " + STALE_NOTE, now)
                results.append({"action_id": action_id, "status": "refused", "code": "SOURCE_REVISION_UNKNOWN"})
                continue
            if str(state.get("etag")) != revision:
                _refuse(receipt, action_id, digest, token_id, recheck_decision.rule_id, "STALE_SOURCE_REVISION",
                        "the file's etag in Box is %s, not the expected %s; nothing was re-sent. %s"
                        % (state.get("etag"), revision, STALE_NOTE), now)
                results.append({"action_id": action_id, "status": "refused", "code": "STALE_SOURCE_REVISION"})
                continue
            retry_rechecked = True
        if revision is None:
            # Fail closed on the first send too: without a revision the current state
            # cannot be compared and a conditional rename cannot be sent.  No
            # APPLY_STARTED, no gateway call.
            _refuse(receipt, action_id, digest, token_id, decision.rule_id, "SOURCE_REVISION_UNKNOWN",
                    "the proposal recorded no expected_source_revision (the listing had no etag), so the "
                    "source cannot be compared with Box; nothing was written. " + STALE_NOTE, now)
            results.append({"action_id": action_id, "status": "refused", "code": "SOURCE_REVISION_UNKNOWN"})
            continue
        extra_headers: dict = {}
        pre_read: str | None = None
        observed: dict | None = None
        if stale_guard == STALE_GUARD_CONDITIONAL_IF_MATCH:
            # Rename (no parent change): Box honours If-Match for this metadata update.
            extra_headers = {"If-Match": revision}
        elif retry_rechecked:
            # The retry recheck (GET /files/<id>) just read the file; reuse it.
            pre_read = "recheck_revision"
        else:
            # Move (parent change): Box does not apply If-Match to moves.  The file is
            # re-read right before the write and the move is refused (no PUT sent) if
            # that check cannot be completed or the etag changed (TOCTOU remains).
            pre_read, refusal, observed = _pre_move_recheck(
                receipt, gateway, clause, now, action=action, action_id=action_id, digest=digest,
                token_id=token_id, decision=decision, revision=revision, path=path)
            if refusal is not None:
                results.append(refusal)
                continue
        apply_started_data = {"action_id": action_id, "digest": digest, "token_id": token_id,
                              "method": method, "path": path,
                              "expected_source_revision": revision,
                              "stale_guard": stale_guard,
                              "request_sha256": digest_of(body) if body is not None else None}
        if pre_read is not None:
            apply_started_data["pre_read"] = pre_read
        receipt.append("APPLY_STARTED", apply_started_data, ts=now)
        if pre_read == "already_in_state":
            # The pre-move re-read found Box already in the approved state: close the
            # approved action from that re-read (resolved_by_recheck) and do not send
            # the PUT again — no duplicate mutation for the one-time yes.
            observed = observed or {}
            receipt.append("ACTION_EXECUTED", {"action_id": action_id, "digest": digest, "token_id": token_id,
                                               "http_status": observed.get("http_status"), "auto": False,
                                               "resolved_by_recheck": True,
                                               "observed_revision": observed.get("revision"),
                                               "stale_guard": stale_guard}, ts=now)
            results.append({"action_id": action_id, "status": "executed",
                            "http_status": observed.get("http_status"),
                            "resolved_by_recheck": True, "stale_guard": stale_guard})
            continue
        try:
            recorded = send_recorded(
                receipt, gateway, now, method=method, path=path,
                json_body=body, decision=decision, purpose="approved:%s" % action_id,
                action_id=action_id, approval_token_id=token_id,
                extra_headers=extra_headers or None, stale_guard=stale_guard,
            )
        except GatewayNetworkError as exc:
            receipt.append("OUTCOME_UNKNOWN", {"action_id": action_id, "digest": digest, "token_id": token_id,
                                               "method": method, "path": path, "code": "OUTCOME_UNKNOWN",
                                               "reason": str(exc)[:200]}, ts=now)
            results.append({"action_id": action_id, "status": "outcome_unknown", "code": "OUTCOME_UNKNOWN"})
            continue
        if not is_ok(recorded):
            code = getattr(recorded, "code", "GATEWAY_ERROR")
            if stale_guard == STALE_GUARD_CONDITIONAL_IF_MATCH and (
                    getattr(recorded, "status", None) == 412 or code == "precondition_failed"):
                _refuse(receipt, action_id, digest, token_id, decision.rule_id, "STALE_SOURCE_REVISION",
                        "Box refused the conditional rename (If-Match %s did not match the current etag): %s"
                        % (revision, STALE_NOTE), now)
                results.append({"action_id": action_id, "status": "refused", "code": "STALE_SOURCE_REVISION"})
                continue
            receipt.append("ACTION_FAILED", {"action_id": action_id, "digest": digest, "token_id": token_id,
                                             "status": getattr(recorded, "status", None), "code": code}, ts=now)
            results.append({"action_id": action_id, "status": "failed", "code": code})
            continue
        receipt.append("ACTION_EXECUTED", {"action_id": action_id, "digest": digest, "token_id": token_id,
                                           "http_status": recorded.status, "auto": False,
                                           "stale_guard": stale_guard}, ts=now)
        results.append({"action_id": action_id, "status": "executed", "http_status": recorded.status,
                        "stale_guard": stale_guard})
    return results


def request_digest(action: dict) -> str:
    return digest_of({"kind": action.get("kind"), "method": action.get("method"), "path": action.get("path"),
                      "body": action.get("body"), "context": action.get("context"),
                      "expected_source_revision": action.get("expected_source_revision")})


def last_verified(receipt: Receipt, clause_sha256: str | None = None, seal_key: str | None = None) -> bool:
    result = verify_document(receipt.to_dict(), clause_sha256=clause_sha256 or receipt.clause_sha256,
                             seal_key=seal_key)
    return result.ok


def parse_now(value: str | None, default: str) -> str:
    if not value:
        return default
    parse_iso(value)
    return value
