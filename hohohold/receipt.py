"""The Nice List receipt: a hash-chained, optionally sealed evidence ledger.

Every decision the agent makes — a clause check, a gateway call, a flagged
file, a held change, a person's yes or no, an executed write — is appended as
one entry.  Each entry's hash covers ``seq``, ``ts``, ``kind``, ``data`` and
the previous entry's hash, so changing, reordering or dropping an entry breaks
the chain.

The optional HMAC-SHA256 seal is a *shared-key* tag over the head hash and the
clause digest: the signer and the verifier hold the same secret, and it is not a
public-key signature.  The signer is whichever process computes it: the Sprite
CLI re-seals after each state change when ``HOHOHOLD_SEAL_KEY`` is exported for
that command, or the offline ``seal`` command seals a copy on the verifier's
machine.  Its ``key_id`` is the fingerprint ``k_ + sha256(key)[:8]``.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
from dataclasses import dataclass, field
from pathlib import Path

from .box import action_stale_guard
from .util import canonical_json, digest_of, now_iso, parse_iso, sha256_hex

SCHEMA = "hohohold.nice-list/1"
GENESIS = "0" * 64
DEFAULT_DEMO_SEAL_KEY = "hohohold-demo-seal-key-not-a-secret"

KINDS = frozenset({
    "RUN_STARTED",
    "CLAUSE_LOADED",
    "CONNECTOR_LOADED",
    "GATEWAY_CALL",
    "CONTENT_READ_FAILED",
    "INJECTION_FLAGGED",
    "ACTION_PROPOSED",
    "ACTION_HELD",
    "ACTION_DENIED",
    "ACTION_APPROVED",
    "ACTION_DECLINED",
    "ACTION_EXECUTED",
    "ACTION_FAILED",
    "ACTION_EXECUTION_REFUSED",
    "APPLY_STARTED",
    "OUTCOME_UNKNOWN",
    "RUN_SUMMARY",
})


class ReceiptError(ValueError):
    pass


def entry_hash(seq: int, ts: str, kind: str, data: dict, prev: str) -> str:
    return sha256_hex(canonical_json({"seq": seq, "ts": ts, "kind": kind, "data": data, "prev": prev}))


class Receipt:
    def __init__(self, clause_sha256: str, created_at: str, entries: list | None = None,
                 seal: dict | None = None, receipt_id: str | None = None):
        if not isinstance(clause_sha256, str) or len(clause_sha256) != 64:
            raise ReceiptError("clause_sha256 must be a sha256 hex digest")
        self.clause_sha256 = clause_sha256
        self.created_at = created_at
        self.entries: list[dict] = list(entries or [])
        self.seal = seal
        self.receipt_id = receipt_id or ("nl_" + sha256_hex(clause_sha256 + "|" + created_at)[:12])

    # ------------------------------------------------------------- mutation
    def append(self, kind: str, data: dict, ts: str | None = None) -> dict:
        if kind not in KINDS:
            raise ReceiptError("unknown receipt entry kind: %s" % kind)
        if not isinstance(data, dict):
            raise ReceiptError("entry data must be a dict")
        seq = len(self.entries) + 1
        ts_value = ts or now_iso()
        prev = self.head_hash
        digest = entry_hash(seq, ts_value, kind, data, prev)
        entry = {"seq": seq, "ts": ts_value, "kind": kind, "data": copy.deepcopy(data), "prev": prev, "hash": digest}
        self.entries.append(entry)
        return entry

    @property
    def head_hash(self) -> str:
        return self.entries[-1]["hash"] if self.entries else GENESIS

    def to_dict(self) -> dict:
        return {
            "schema": SCHEMA,
            "receipt_id": self.receipt_id,
            "created_at": self.created_at,
            "clause_sha256": self.clause_sha256,
            "entries": copy.deepcopy(self.entries),
            "summary": derive_summary(self.entries),
            "seal": copy.deepcopy(self.seal) if self.seal else None,
        }

    @classmethod
    def from_dict(cls, doc: dict) -> "Receipt":
        if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
            raise ReceiptError("not a Ho-Ho-Hold Nice List receipt")
        receipt = cls(
            clause_sha256=doc.get("clause_sha256") or "",
            created_at=doc.get("created_at") or "",
            entries=doc.get("entries") or [],
            seal=doc.get("seal"),
            receipt_id=doc.get("receipt_id"),
        )
        if doc.get("summary") is not None and doc["summary"] != derive_summary(receipt.entries):
            raise ReceiptError("receipt summary does not match its entries")
        head = GENESIS
        for index, entry in enumerate(receipt.entries, start=1):
            if not isinstance(entry, dict) or entry.get("seq") != index or entry.get("prev") != head:
                raise ReceiptError("receipt chain is broken at seq %d" % index)
            recomputed = entry_hash(index, entry.get("ts", ""), str(entry.get("kind")), entry.get("data"),
                                    str(entry.get("prev")))
            if entry.get("hash") != recomputed:
                raise ReceiptError("receipt entry %d does not match its hash" % index)
            head = str(entry["hash"])
        return receipt

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "Receipt":
        raw = Path(path).read_text(encoding="utf-8")
        try:
            doc = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ReceiptError("receipt is not valid JSON: %s" % exc) from None
        return cls.from_dict(doc)

    def seal_with(self, key: str, key_id: str | None = None) -> dict:
        if not isinstance(key, str) or not key:
            raise ReceiptError("seal key is empty")
        kid = key_id or ("k_" + sha256_hex(key)[:8])
        value = hmac.new(key.encode("utf-8"),
                         (self.head_hash + "|" + self.clause_sha256).encode("utf-8"),
                         hashlib.sha256).hexdigest()
        self.seal = {"alg": "HMAC-SHA256", "key_id": kid, "value": value}
        return self.seal


def derive_summary(entries: list[dict]) -> dict:
    summary = {
        "files_read": 0, "folder_listings": 0, "gateway_calls": 0, "writes_executed": 0,
        "injections_flagged": 0, "actions_proposed": 0, "actions_held": 0, "actions_denied": 0,
        "actions_approved": 0, "actions_declined": 0, "actions_executed": 0,
        "pending_approval": 0, "awaiting_apply": 0,
    }
    held: set[str] = set()
    approved: set[str] = set()
    declined: set[str] = set()
    executed: set[str] = set()
    expired: set[str] = set()
    stale: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        kind = entry.get("kind")
        data = entry.get("data") or {}
        if not isinstance(data, dict):
            continue
        if kind == "GATEWAY_CALL":
            summary["gateway_calls"] += 1
            method = str(data.get("method", "")).upper()
            try:
                status = int(data.get("status", 0))
            except (TypeError, ValueError):
                status = 0
            if method == "GET" and 200 <= status < 300:
                if data.get("purpose") == "list_folder":
                    summary["folder_listings"] += 1
                elif data.get("purpose") == "read_file":
                    summary["files_read"] += 1
            if method != "GET" and 200 <= status < 300:
                summary["writes_executed"] += 1
        elif kind == "INJECTION_FLAGGED":
            summary["injections_flagged"] += 1
        elif kind == "ACTION_PROPOSED":
            summary["actions_proposed"] += 1
        elif kind == "ACTION_HELD":
            summary["actions_held"] += 1
            held.add(str(data.get("action_id")))
        elif kind == "ACTION_DENIED":
            summary["actions_denied"] += 1
        elif kind == "ACTION_APPROVED":
            summary["actions_approved"] += 1
            aid = str(data.get("action_id"))
            approved.add(aid)
            expired.discard(aid)
            stale.discard(aid)
        elif kind == "ACTION_DECLINED":
            summary["actions_declined"] += 1
            declined.add(str(data.get("action_id")))
        elif kind == "ACTION_EXECUTED":
            summary["actions_executed"] += 1
            executed.add(str(data.get("action_id")))
        elif kind == "ACTION_EXECUTION_REFUSED" and data.get("code") == "APPROVAL_EXPIRED":
            # An expired yes no longer counts as an approval: the action is waiting again.
            expired.add(str(data.get("action_id")))
        elif kind == "ACTION_EXECUTION_REFUSED" and data.get("code") in ("STALE_SOURCE_REVISION",
                                                                         "SOURCE_REVISION_UNKNOWN"):
            # The source changed (or its revision is unknown): the action is closed and
            # a fresh Morning Delivery must propose it again.  It is not awaiting apply.
            stale.add(str(data.get("action_id")))
    effective_approved = approved - expired
    summary["pending_approval"] = len(held - effective_approved - declined)
    summary["awaiting_apply"] = len((effective_approved - declined - stale) - executed)
    return summary


@dataclass
class VerifyResult:
    ok: bool
    problems: list[dict] = field(default_factory=list)
    entry_count: int = 0
    head_hash: str = GENESIS
    seal_checked: bool = False
    summary: dict = field(default_factory=dict)

    def codes(self) -> list[str]:
        out: list[str] = []
        for problem in self.problems:
            if problem["code"] not in out:
                out.append(problem["code"])
        return sorted(out)


def _problem(problems: list[dict], code: str, seq=None, detail: str = "") -> None:
    problems.append({"code": code, "seq": seq, "detail": detail})


def _after(ts_value, boundary) -> bool:
    """True when ISO timestamp ``ts_value`` is strictly after ``boundary``."""
    try:
        return parse_iso(str(ts_value)) > parse_iso(str(boundary))
    except (TypeError, ValueError):
        return False


def action_digest_of(data: dict) -> str | None:
    """Recompute the digest a proposal must carry, or None if the payload is partial."""
    fields = ("kind", "method", "path", "body", "context")
    if not isinstance(data, dict) or any(key not in data for key in fields):
        return None
    return digest_of({"kind": data["kind"], "method": data["method"], "path": data["path"],
                      "body": data["body"], "context": data["context"],
                      "expected_source_revision": data.get("expected_source_revision")})


def verify_document(doc: dict, *, clause_sha256: str | None = None, seal_key: str | None = None,
                    require_seal: bool = False) -> VerifyResult:
    problems: list[dict] = []
    if not isinstance(doc, dict):
        _problem(problems, "SCHEMA_INVALID", detail="receipt is not a JSON object")
        return VerifyResult(ok=False, problems=problems)
    if doc.get("schema") != SCHEMA:
        _problem(problems, "SCHEMA_INVALID", detail="unexpected schema: %r" % (doc.get("schema"),))
        return VerifyResult(ok=False, problems=problems)
    entries = doc.get("entries")
    if not isinstance(entries, list) or not entries:
        _problem(problems, "EMPTY_RECEIPT", detail="receipt has no entries")
        return VerifyResult(ok=False, problems=problems)

    head = GENESIS
    for index, entry in enumerate(entries):
        seq = index + 1
        if not isinstance(entry, dict):
            _problem(problems, "ENTRY_INVALID", seq=seq, detail="entry is not an object")
            continue
        if entry.get("seq") != seq:
            _problem(problems, "SEQ_GAP", seq=seq, detail="expected seq %d, found %r" % (seq, entry.get("seq")))
        kind = entry.get("kind")
        if kind not in KINDS:
            _problem(problems, "UNKNOWN_KIND", seq=seq, detail=str(kind))
        try:
            parse_iso(entry.get("ts"))
        except ValueError:
            _problem(problems, "BAD_TIMESTAMP", seq=seq, detail=str(entry.get("ts")))
        if entry.get("prev") != head:
            _problem(problems, "PREV_LINK_BROKEN", seq=seq, detail="prev hash does not match the previous entry")
        if not isinstance(entry.get("data"), dict):
            _problem(problems, "ENTRY_INVALID", seq=seq, detail="data is not an object")
            recomputed = None
        else:
            recomputed = entry_hash(seq, entry.get("ts", ""), str(kind), entry["data"], str(entry.get("prev")))
        if recomputed is not None and entry.get("hash") != recomputed:
            _problem(problems, "ENTRY_HASH_MISMATCH", seq=seq, detail="entry content changed after it was written")
        head = str(entry.get("hash")) if isinstance(entry.get("hash"), str) else head

    if clause_sha256 is not None and doc.get("clause_sha256") != clause_sha256:
        _problem(problems, "CLAUSE_DIGEST_MISMATCH", detail="receipt was produced under a different clause manifest")

    derived = derive_summary(entries)
    if doc.get("summary") != derived:
        _problem(problems, "SUMMARY_MISMATCH", detail="summary does not match the entries")

    # Event-order and authority rules.
    proposed: dict[str, str] = {}
    proposed_effect: dict[str, str] = {}
    held: dict[str, str] = {}
    approved: dict[str, dict] = {}
    approval_counts: dict[str, int] = {}
    tokens: dict[str, str] = {}
    declined: set[str] = set()
    executed: set[str] = set()
    used_tokens: set[str] = set()
    apply_started: set[str] = set()
    open_attempt: set[str] = set()
    writes_by_token: dict[str, int] = {}
    auto_writes = 0
    allow_writes_by_action: dict[str, int] = {}
    auto_executed: dict[str, int] = {}
    executed_by_token: dict[str, int] = {}
    recheck_resolved: dict[str, int] = {}
    receipt_id = doc.get("receipt_id")

    def _digest(value) -> str:
        return value if isinstance(value, str) else ""

    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("data"), dict):
            continue
        seq = entry.get("seq")
        kind = entry.get("kind")
        data = entry["data"]
        if kind == "ACTION_PROPOSED":
            proposed[str(data.get("action_id"))] = _digest(data.get("digest"))
            proposed_effect[str(data.get("action_id"))] = str(data.get("clause_effect") or "")
            recomputed_digest = action_digest_of(data)
            if recomputed_digest is not None and recomputed_digest != _digest(data.get("digest")):
                _problem(problems, "ACTION_DIGEST_MISMATCH", seq=seq,
                         detail="the proposal's digest does not match its method, path, body and context")
            if "stale_guard" in data and data.get("stale_guard") != action_stale_guard(data):
                _problem(problems, "STALE_GUARD_MISMATCH", seq=seq,
                         detail="the proposal's stale_guard does not match its body (parent change = move)")
        elif kind == "ACTION_HELD":
            aid = str(data.get("action_id"))
            held[aid] = _digest(data.get("digest"))
            if aid not in proposed:
                _problem(problems, "HELD_WITHOUT_PROPOSAL", seq=seq, detail=aid)
            elif proposed[aid] != held[aid]:
                _problem(problems, "HELD_DIGEST_MISMATCH", seq=seq, detail=aid)
            recomputed_digest = action_digest_of(data)
            if recomputed_digest is not None and recomputed_digest != _digest(data.get("digest")):
                _problem(problems, "ACTION_DIGEST_MISMATCH", seq=seq,
                         detail="the held action's digest does not match its method, path, body and context")
            if "stale_guard" in data and data.get("stale_guard") != action_stale_guard(data):
                _problem(problems, "STALE_GUARD_MISMATCH", seq=seq,
                         detail="the held action's stale_guard does not match its body (parent change = move)")
        elif kind == "ACTION_APPROVED":
            aid = str(data.get("action_id"))
            digest = _digest(data.get("digest"))
            token = str(data.get("token_id") or "")
            if aid not in held:
                _problem(problems, "APPROVAL_WITHOUT_HOLD", seq=seq, detail=aid)
            elif held[aid] != digest:
                _problem(problems, "APPROVAL_DIGEST_MISMATCH", seq=seq, detail=aid)
            if aid in approved:
                previous = approved[aid]
                supersedes = bool(previous.get("expires_at")) and _after(entry.get("ts"), previous.get("expires_at"))
                if not supersedes:
                    _problem(problems, "DUPLICATE_APPROVAL", seq=seq, detail=aid)
            apply_started.discard(aid)
            open_attempt.discard(aid)
            if aid in declined:
                _problem(problems, "APPROVAL_AFTER_DECLINE", seq=seq, detail=aid)
            approver = data.get("approver")
            if not isinstance(approver, str) or not approver.strip():
                _problem(problems, "APPROVAL_APPROVER_MISSING", seq=seq,
                         detail="the yes for %s records no approver" % aid)
            if data.get("result") != "approved":
                _problem(problems, "APPROVAL_RESULT_INVALID", seq=seq,
                         detail="the yes for %s does not record result=approved" % aid)
            try:
                expiry_ok = parse_iso(data.get("expires_at")) > parse_iso(entry.get("ts"))
            except (TypeError, ValueError):
                expiry_ok = False
            if not expiry_ok:
                _problem(problems, "APPROVAL_EXPIRY_INVALID", seq=seq,
                         detail="expires_at for %s must be a timestamp after the approval" % aid)
            if not token:
                _problem(problems, "APPROVAL_TOKEN_MISSING", seq=seq, detail=aid)
            elif token in tokens:
                _problem(problems, "DUPLICATE_TOKEN", seq=seq, detail=token)
            index = approval_counts.get(aid, 0)
            if token:
                if not isinstance(receipt_id, str) or not receipt_id:
                    _problem(problems, "TOKEN_DERIVATION_MISMATCH", seq=seq,
                             detail="the receipt has no receipt_id to derive the token from")
                else:
                    expected_token = "tok_" + digest_of({"receipt": receipt_id, "action_id": aid,
                                                          "digest": digest, "approval_index": index})[:10]
                    if token != expected_token:
                        _problem(problems, "TOKEN_DERIVATION_MISMATCH", seq=seq,
                                 detail="the approval token is not bound to this receipt, action, digest and approval index")
            approval_counts[aid] = index + 1
            approved[aid] = {"digest": digest, "token_id": token, "expires_at": data.get("expires_at")}
            tokens[token] = aid
        elif kind == "ACTION_DECLINED":
            aid = str(data.get("action_id"))
            digest = _digest(data.get("digest"))
            if aid not in held:
                _problem(problems, "DECLINE_WITHOUT_HOLD", seq=seq, detail=aid)
            elif held[aid] != digest:
                _problem(problems, "DECLINE_DIGEST_MISMATCH", seq=seq, detail=aid)
            if aid in executed:
                _problem(problems, "DECLINE_AFTER_EXECUTION", seq=seq, detail=aid)
            approver = data.get("approver")
            if not isinstance(approver, str) or not approver.strip():
                _problem(problems, "DECLINE_APPROVER_MISSING", seq=seq,
                         detail="the no for %s records no approver" % aid)
            if data.get("result") != "declined":
                _problem(problems, "DECLINE_RESULT_INVALID", seq=seq,
                         detail="the no for %s does not record result=declined" % aid)
            declined.add(aid)
        elif kind == "ACTION_EXECUTED":
            aid = str(data.get("action_id"))
            digest = _digest(data.get("digest"))
            token = str(data.get("token_id") or "")
            auto = data.get("auto") is True and not token
            if auto:
                # A write the clause allowed the agent to make on its own: no one-time yes,
                # so the authority is the allow proposal and the one allow gateway call.
                if aid not in proposed or proposed_effect.get(aid) != "allow":
                    _problem(problems, "AUTO_EXECUTION_INVALID", seq=seq,
                             detail="%s has no proposal allowed by the clause" % aid)
                elif proposed[aid] != digest:
                    _problem(problems, "EXECUTION_DIGEST_MISMATCH", seq=seq, detail=aid)
                if aid in declined:
                    _problem(problems, "EXECUTION_AFTER_DECLINE", seq=seq, detail=aid)
                if aid in approved or aid in executed:
                    _problem(problems, "AUTO_EXECUTION_INVALID", seq=seq,
                             detail="%s was auto-executed twice or also carries a one-time yes" % aid)
                auto_executed[aid] = auto_executed.get(aid, 0) + 1
                executed.add(aid)
                continue
            if aid not in held:
                _problem(problems, "EXECUTION_WITHOUT_HOLD", seq=seq, detail=aid)
            elif held[aid] != digest:
                _problem(problems, "EXECUTION_DIGEST_MISMATCH", seq=seq, detail=aid)
            if aid in declined:
                _problem(problems, "EXECUTION_AFTER_DECLINE", seq=seq, detail=aid)
            if aid not in approved:
                _problem(problems, "EXECUTION_WITHOUT_APPROVAL", seq=seq, detail=aid)
            else:
                if approved[aid]["token_id"] != token:
                    _problem(problems, "TOKEN_MISMATCH", seq=seq, detail=aid)
                expires_at = approved[aid].get("expires_at")
                if expires_at and _after(entry.get("ts"), expires_at):
                    _problem(problems, "APPROVAL_EXPIRED", seq=seq,
                             detail="%s was executed after its one-time yes expired" % aid)
            resolved = data.get("resolved_by_recheck") is True
            resolved_from_open_attempt = aid in open_attempt
            if token in used_tokens:
                _problem(problems, "TOKEN_ALREADY_USED", seq=seq, detail=token)
            used_tokens.add(token)
            executed.add(aid)
            open_attempt.discard(aid)
            if resolved:
                # Closed from a Box re-read after OUTCOME_UNKNOWN: no write was re-sent,
                # so the authority is the open attempt plus the one-time yes, not a write.
                if not resolved_from_open_attempt:
                    _problem(problems, "RESOLVED_EXECUTION_INVALID", seq=seq,
                             detail="%s was resolved from a recheck without an open apply attempt" % aid)
                recheck_resolved[token] = recheck_resolved.get(token, 0) + 1
            executed_by_token[token] = executed_by_token.get(token, 0) + 1
        elif kind == "APPLY_STARTED":
            # A write attempt was about to be sent.  It must follow a valid approval
            # for this exact held action, and it cannot come after execution.
            aid = str(data.get("action_id"))
            digest = _digest(data.get("digest"))
            token = str(data.get("token_id") or "")
            if aid not in held:
                _problem(problems, "APPLY_STARTED_INVALID", seq=seq, detail="%s was never held" % aid)
            elif held[aid] != digest:
                _problem(problems, "APPLY_STARTED_INVALID", seq=seq,
                         detail="the digest does not match the held action %s" % aid)
            if aid not in approved:
                _problem(problems, "APPLY_STARTED_INVALID", seq=seq, detail="%s has no approval" % aid)
            elif approved[aid]["token_id"] != token or approved[aid]["digest"] != digest:
                _problem(problems, "APPLY_STARTED_INVALID", seq=seq,
                         detail="the token does not match the approval for %s" % aid)
            if aid in declined:
                _problem(problems, "APPLY_STARTED_INVALID", seq=seq, detail="%s was declined" % aid)
            if aid in executed:
                _problem(problems, "APPLY_STARTED_INVALID", seq=seq, detail="%s had already executed" % aid)
            apply_started.add(aid)
            open_attempt.add(aid)
        elif kind == "ACTION_FAILED":
            open_attempt.discard(str(data.get("action_id")))
        elif kind == "ACTION_EXECUTION_REFUSED":
            open_attempt.discard(str(data.get("action_id")))
        elif kind == "OUTCOME_UNKNOWN":
            # The response was lost (or the process died after APPLY_STARTED).  This is
            # recorded, not hidden: the receipt says an attempt exists with no result.
            aid = str(data.get("action_id"))
            digest = _digest(data.get("digest"))
            if aid not in apply_started:
                _problem(problems, "OUTCOME_UNKNOWN_INVALID", seq=seq,
                         detail="%s has an unknown outcome without a prior APPLY_STARTED" % aid)
            elif aid in held and held[aid] != digest:
                _problem(problems, "OUTCOME_UNKNOWN_INVALID", seq=seq,
                         detail="the digest does not match the held action %s" % aid)
            if aid in executed:
                _problem(problems, "OUTCOME_UNKNOWN_INVALID", seq=seq,
                         detail="%s was already executed" % aid)
        elif kind == "GATEWAY_CALL":
            method = str(data.get("method", "")).upper()
            if method == "GET":
                continue
            try:
                status = int(data.get("status", 0))
            except (TypeError, ValueError):
                status = 0
            effect = data.get("clause_effect")
            if effect == "allow":
                if not data.get("clause_rule_id"):
                    _problem(problems, "WRITE_WITHOUT_AUTHORITY", seq=seq,
                             detail="an allowed write must name the clause rule: %s %s" % (method, data.get("path")))
                    continue
                auto_writes += 1
                if 200 <= status < 300:
                    allow_action = str(data.get("action_id") or "")
                    if allow_action:
                        allow_writes_by_action[allow_action] = allow_writes_by_action.get(allow_action, 0) + 1
                continue
            token = str(data.get("approval_token_id") or "")
            action_id = str(data.get("action_id") or "")
            if not token or token not in tokens or tokens[token] != action_id:
                _problem(problems, "WRITE_WITHOUT_AUTHORITY", seq=seq, detail="%s %s" % (method, data.get("path")))
                continue
            if action_id in declined:
                _problem(problems, "WRITE_AFTER_DECLINE", seq=seq, detail=action_id)
            if 200 <= status < 300:
                writes_by_token[token] = writes_by_token.get(token, 0) + 1

    all_tokens = set(writes_by_token) | set(executed_by_token) | set(recheck_resolved)
    for token in all_tokens:
        writes = writes_by_token.get(token, 0)
        resolved = recheck_resolved.get(token, 0)
        executions = executed_by_token.get(token, 0)
        if writes + resolved != executions:
            _problem(problems, "WRITE_COUNT_MISMATCH",
                     detail="token %s: %d writes, %d recheck-resolved, %d executions"
                            % (token, writes, resolved, executions))
    for aid, count in auto_executed.items():
        writes = allow_writes_by_action.get(aid, 0)
        if writes != count:
            _problem(problems, "WRITE_COUNT_MISMATCH",
                     detail="auto action %s: %d allowed writes, %d executions" % (aid, writes, count))

    # Seal.
    seal = doc.get("seal")
    seal_checked = False
    if isinstance(seal, dict) and seal.get("value"):
        if seal_key is None:
            _problem(problems, "SEAL_KEY_MISSING", detail="receipt is sealed; provide --seal-key, --demo-key or HOHOHOLD_SEAL_KEY")
        else:
            expected_kid = "k_" + sha256_hex(seal_key)[:8]
            expected = hmac.new(seal_key.encode("utf-8"),
                                (head + "|" + str(doc.get("clause_sha256", ""))).encode("utf-8"),
                                hashlib.sha256).hexdigest()
            seal_checked = True
            if not hmac.compare_digest(expected, str(seal.get("value", ""))):
                _problem(problems, "SEAL_INVALID", detail="the seal does not match the receipt head hash")
            elif seal.get("key_id") != expected_kid:
                _problem(problems, "SEAL_INVALID", detail="seal key_id does not match the key")
    elif require_seal:
        _problem(problems, "SEAL_MISSING", detail="a seal was required but the receipt has none")

    return VerifyResult(ok=not problems, problems=problems, entry_count=len(entries), head_hash=head,
                        seal_checked=seal_checked, summary=derived)


def seal_key_id(key: str) -> str:
    return "k_" + sha256_hex(key)[:8]


def make_token_id(receipt: Receipt, action_id: str, digest: str, approval_index: int = 0) -> str:
    """Deterministic approval token ID bound to one action digest.

    This is an identifier for the approval record, not a secret bearer token:
    it is derived from public receipt fields (receipt id, action id, digest,
    approval index), so knowing the string grants no authority.  The control is
    the recorded ACTION_APPROVED entry, the single-use and one-action checks,
    the clause re-check at apply, and access to the state directory / Sprite shell.
    """
    return "tok_" + digest_of({"receipt": receipt.receipt_id, "action_id": action_id,
                                "digest": digest, "approval_index": approval_index})[:10]
