"""Recorded gateway calls: every request that leaves the agent is written down."""

from __future__ import annotations

from .gateway import GatewayHTTPError, GatewayResponse
from .receipt import Receipt
from .util import digest_of, sha256_hex


def gateway_call_count(receipt: Receipt) -> int:
    return sum(1 for entry in receipt.entries if entry.get("kind") == "GATEWAY_CALL")


def send_recorded(receipt: Receipt, gateway, now: str, *, method: str, path: str, json_body=None,
                  decision, purpose: str, action_id: str | None = None,
                  approval_token_id: str | None = None, extra_headers: dict | None = None,
                  stale_guard: str | None = None):
    """Perform one gateway call and append a GATEWAY_CALL entry.

    Returns the GatewayResponse on success or the GatewayHTTPError object on a
    non-2xx answer; it never raises for HTTP errors so the caller can log a
    decision and move on.  ``stale_guard`` records which stale-revision guarantee
    the write carried (``conditional_if_match`` for a rename, ``none_provider_limit``
    for a move — Box documents that If-Match does not prevent moves).
    """
    call_seq = gateway_call_count(receipt) + 1
    request_digest = digest_of(json_body) if json_body is not None else None
    base = {
        "call": call_seq,
        "method": method.upper(),
        "path": path,
        "request_sha256": request_digest,
        "purpose": purpose,
        "clause_rule_id": decision.rule_id,
        "clause_effect": decision.effect,
        "clause_code": decision.code,
        "action_id": action_id,
        "approval_token_id": approval_token_id,
    }
    for key, value in (extra_headers or {}).items():
        if key.lower() == "if-match":
            base["if_match"] = value
    if stale_guard:
        base["stale_guard"] = stale_guard
    try:
        response = gateway.call(method, path, json_body=json_body, extra_headers=extra_headers)
    except GatewayHTTPError as exc:
        receipt.append("GATEWAY_CALL", dict(base, status=exc.status, error_code=exc.code,
                                            error_message=exc.message, response_sha256=None,
                                            response_bytes=0), ts=now)
        return exc
    receipt.append("GATEWAY_CALL", dict(base, status=response.status, error_code=None,
                                        response_sha256=sha256_hex(response.body),
                                        response_bytes=len(response.body)), ts=now)
    return response


def is_ok(result) -> bool:
    return isinstance(result, GatewayResponse) and result.ok
