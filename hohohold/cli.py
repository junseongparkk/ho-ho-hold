"""Command line for Ho-Ho-Hold."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import sys
from pathlib import Path

from .agent import AgentError, run_morning_delivery
from .approvals import ApprovalError, apply_approved, approve_action, decline_action
from .clause import Clause, ClauseError
from .demo import DEMO_NOW, EXAMPLES_DIR, run_bench, run_demo
from .doctor import render_doctor, run_doctor
from .gateway import (
    ConnectorError,
    GatewayClient,
    GatewayHTTPError,
    GatewayNetworkError,
    discover_connector,
    load_descriptor_file,
)
from .receipt import DEFAULT_DEMO_SEAL_KEY, Receipt, ReceiptError, seal_key_id, verify_document
from .report import render_delivery_markdown, render_html, render_review, render_verify, summary_line
from .server import make_server, resolve_seal_key
from .untrusted import codes_of, is_quarantine, scan
from .util import now_iso

DEFAULT_STATE_DIR = os.environ.get("HOHOHOLD_STATE_DIR", "~/.hohohold")


@contextlib.contextmanager
def state_lock(state: Path):
    """Serialise state-changing commands on one state directory (advisory file lock).

    The lock is host-local: it orders processes that share this state directory on
    this host and filesystem.  It is not a distributed lock.  Two `apply` runs
    started at the same moment on the same host cannot both load the same approved
    receipt and send the same write; the second waits, then sees the action already
    executed.  A lost response is handled by APPLY_STARTED / OUTCOME_UNKNOWN in the
    receipt, not by the lock.
    """
    handle = open(state / ".lock", "a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def _state_dir(args) -> Path:
    path = Path(os.path.expanduser(args.state_dir or DEFAULT_STATE_DIR))
    return path


def _seal_key_from_env() -> str | None:
    key = os.environ.get("HOHOHOLD_SEAL_KEY")
    return key if key else None


def resolve_approver(explicit: str | None = None, env=None) -> tuple[str, str]:
    """Who is saying yes: (label, source).  Accountability metadata, not authentication.

    Precedence: the --approver flag, then HOHOHOLD_APPROVER, then the operating-system
    user of this shell, then the literal "operator".
    """
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip(), "flag"
    environment = env if env is not None else os.environ
    from_env = environment.get("HOHOHOLD_APPROVER")
    if isinstance(from_env, str) and from_env.strip():
        return from_env.strip(), "env"
    try:
        import getpass
        user = getpass.getuser()
        if isinstance(user, str) and user.strip():
            return user.strip(), "os-user"
    except Exception:  # pragma: no cover - no passwd entry in some containers
        pass
    return "operator", "default"


def _reseal_if_possible(receipt: Receipt) -> None:
    key = _seal_key_from_env()
    if key:
        receipt.seal_with(key)
    elif receipt.seal and receipt.seal.get("key_id") == seal_key_id(DEFAULT_DEMO_SEAL_KEY):
        receipt.seal_with(DEFAULT_DEMO_SEAL_KEY)


def _require_seal_key_for_sealed_receipt(receipt: Receipt) -> None:
    """A receipt sealed with a private key must be re-sealed by every command that appends.

    The seal covers the head hash, so appending an entry without the key would leave
    a stale seal.  Fail before anything is written instead.
    """
    if not receipt.seal:
        return
    if receipt.seal.get("key_id") == seal_key_id(DEFAULT_DEMO_SEAL_KEY):
        return
    if _seal_key_from_env():
        return
    raise ReceiptError(
        "this receipt is sealed with key_id %s; set HOHOHOLD_SEAL_KEY in this command's environment "
        "so the receipt can be re-sealed after the new entry, or leave the receipt unsealed"
        % receipt.seal.get("key_id"))


def _load_descriptor(args, provider: str):
    if getattr(args, "descriptor", None):
        return load_descriptor_file(args.descriptor, allow_offline=args.offline)
    return discover_connector(provider)


def _write_report(state: Path, delivery: dict, receipt: Receipt, extra_note: str = "") -> bool:
    doc = receipt.to_dict()
    key = resolve_seal_key(doc, env=os.environ)
    result = verify_document(doc, clause_sha256=receipt.clause_sha256, seal_key=key)
    hint = "%s [--clause clause.json]" % (state / "receipt.json")
    html_text = render_html(dict(delivery, summary=doc["summary"]), doc, verify_ok=result.ok,
                            verify_note=extra_note, verify_hint=hint)
    (state / "report.html").write_text(html_text, encoding="utf-8")
    return result.ok


# ------------------------------------------------------------------ commands
def cmd_demo(args) -> int:
    result = run_demo(out_dir=args.out_dir or None, now=args.now or DEMO_NOW,
                      examples_dir=args.examples or None)
    sys.stdout.write(result["transcript"])
    ok = result["verify_ok"] and bool(result["tampered_codes"]) and bool(result["forged_codes"])
    return 0 if ok else 1


def cmd_bench(args) -> int:
    report = run_bench(examples_dir=args.examples or None)
    lines = ["| Metric | Gullible (no gate) | Ho-Ho-Hold (guarded) |", "|---|---:|---:|"]
    for row in report["rows"]:
        lines.append("| %s | %s | %s |" % (row["metric"], row["gullible"], row["guarded"]))
    text = "\n".join(lines) + "\n"
    if args.out:
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    sys.stdout.write(text)
    return 0


def cmd_run(args) -> int:
    now = args.now or now_iso()
    clause = Clause.load(args.clause)
    descriptor = _load_descriptor(args, clause.provider)
    gateway = GatewayClient(descriptor, allow_offline=args.offline)
    state = _state_dir(args)
    state.mkdir(parents=True, exist_ok=True)
    with state_lock(state):
        return _run_locked(args, now, clause, gateway, state)


def _run_locked(args, now: str, clause: Clause, gateway: GatewayClient, state: Path) -> int:
    receipt_path = state / "receipt.json"
    if receipt_path.exists():
        receipt = Receipt.load(receipt_path)
        if receipt.clause_sha256 != clause.digest:
            print("error: the saved receipt belongs to a different clause manifest; move %s aside or use another --state-dir"
                  % receipt_path, file=sys.stderr)
            return 2
        _require_seal_key_for_sealed_receipt(receipt)
    else:
        receipt = Receipt(clause.digest, created_at=now)
    delivery = run_morning_delivery(gateway=gateway, clause=clause, receipt=receipt, now=now,
                                    inbox_folder_id=args.folder_id or clause.inbox_folder_id)
    _reseal_if_possible(receipt)
    receipt.save(receipt_path)
    doc = receipt.to_dict()
    (state / "delivery.json").write_text(
        json.dumps(dict(delivery, summary=doc["summary"], synthetic_fixture=False), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    valid = _write_report(state, delivery, receipt, "Read-only page. Approvals happen in the Sprite shell.")
    sys.stdout.write(render_delivery_markdown(delivery, doc,
                                              verify_hint="%s [--clause clause.json]" % receipt_path))
    sys.stdout.write("\nsummary: " + summary_line(doc["summary"]) + "\n")
    sys.stdout.write("receipt: %d entries · verify: %s\n"
                     % (len(doc["entries"]), "VALID" if valid else "INVALID"))
    if doc["summary"]["pending_approval"]:
        sys.stdout.write("Pending approvals: %d — run: python3 -m hohohold review\n" % doc["summary"]["pending_approval"])
    return 0


def cmd_review(args) -> int:
    state = _state_dir(args)
    with state_lock(state):
        receipt = Receipt.load(state / "receipt.json")
    sys.stdout.write(render_review(receipt))
    return 0


def _decide(args, approve: bool) -> int:
    now = args.now or now_iso()
    state = _state_dir(args)
    approver, approver_source = resolve_approver(getattr(args, "approver", None))
    with state_lock(state):
        receipt = Receipt.load(state / "receipt.json")
        _require_seal_key_for_sealed_receipt(receipt)
        if approve:
            approve_action(receipt, args.action_id, now=now, note=args.note, approver=approver,
                           approver_source=approver_source, channel="sprite-shell")
        else:
            decline_action(receipt, args.action_id, now=now, note=args.note, approver=approver,
                           approver_source=approver_source, channel="sprite-shell")
        _reseal_if_possible(receipt)
        receipt.save(state / "receipt.json")
        doc = receipt.to_dict()
        delivery_path = state / "delivery.json"
        if delivery_path.exists():
            try:
                delivery = json.loads(delivery_path.read_text(encoding="utf-8"))
                _write_report(state, delivery, receipt)
            except (OSError, json.JSONDecodeError):
                pass
    verb = "approved" if approve else "declined"
    sys.stdout.write("%s %s — %s\n" % (verb, args.action_id, summary_line(doc["summary"])))
    sys.stdout.write("recorded approver: %s (source: %s, channel: sprite-shell)\n" % (approver, approver_source))
    if approve:
        sys.stdout.write("Apply with: python3 -m hohohold apply\n")
    return 0


def cmd_approve(args) -> int:
    return _decide(args, True)


def cmd_decline(args) -> int:
    return _decide(args, False)


def cmd_apply(args) -> int:
    now = args.now or now_iso()
    state = _state_dir(args)
    clause = Clause.load(args.clause)
    descriptor = _load_descriptor(args, clause.provider)
    gateway = GatewayClient(descriptor, allow_offline=args.offline)
    with state_lock(state):
        receipt = Receipt.load(state / "receipt.json")
        if clause.digest != receipt.clause_sha256:
            print("error: the clause manifest does not match the one this receipt was created under", file=sys.stderr)
            return 2
        _require_seal_key_for_sealed_receipt(receipt)
        results = apply_approved(receipt, gateway, clause, now=now, retry_unknown=args.retry_unknown)
        _reseal_if_possible(receipt)
        receipt.save(state / "receipt.json")
        doc = receipt.to_dict()
        for result in results:
            if result["status"] == "outcome_unknown":
                sys.stdout.write("apply %s -> outcome_unknown (%s)\n" % (result["action_id"], result.get("note", "")))
            else:
                sys.stdout.write("apply %s -> %s\n" % (result["action_id"], result["status"]))
        if any(result["status"] == "outcome_unknown" for result in results):
            sys.stdout.write("OUTCOME_UNKNOWN: an earlier write may have reached Box. Check the target folder, "
                             "then rerun with: python3 -m hohohold apply --retry-unknown\n")
        delivery_path = state / "delivery.json"
        if delivery_path.exists():
            delivery = json.loads(delivery_path.read_text(encoding="utf-8"))
            _write_report(state, delivery, receipt)
    sys.stdout.write("summary: " + summary_line(doc["summary"]) + "\n")
    if any(result["status"] == "outcome_unknown" for result in results):
        return 1
    return 0 if all(r["status"] in ("executed", "refused") for r in results) else 1


def cmd_verify(args) -> int:
    doc = json.loads(Path(args.receipt).read_text(encoding="utf-8"))
    clause_sha = None
    if args.clause:
        clause_sha = Clause.load(args.clause).digest
    seal_key = args.seal_key
    if seal_key is None and args.demo_key:
        seal_key = DEFAULT_DEMO_SEAL_KEY
    if seal_key is None:
        seal_key = _seal_key_from_env()
    require_seal = args.require_seal or (seal_key is not None)
    result = verify_document(doc, clause_sha256=clause_sha, seal_key=seal_key, require_seal=require_seal)
    seal_note = "" if seal_key else ("unsealed receipt" if not (doc.get("seal")) else "")
    sys.stdout.write(render_verify(result, seal_note=seal_note))
    return 0 if result.ok else 1


def cmd_seal(args) -> int:
    """Seal an existing receipt offline with a key held only by the verifier."""
    path = Path(args.receipt)
    seal_key = args.seal_key
    if seal_key is None and args.demo_key:
        seal_key = DEFAULT_DEMO_SEAL_KEY
    if seal_key is None:
        seal_key = _seal_key_from_env()
    if not seal_key:
        print("error: provide --seal-key, --demo-key or HOHOHOLD_SEAL_KEY", file=sys.stderr)
        return 2
    receipt = Receipt.load(path)
    receipt.seal_with(seal_key)
    out = Path(args.out) if args.out else path
    receipt.save(out)
    sys.stdout.write("sealed %s: key_id %s · %d entries · head %s\n"
                     % (out, receipt.seal["key_id"], len(receipt.entries), receipt.head_hash[:16]))
    return 0


def cmd_scan(args) -> int:
    text = Path(args.file).read_text(encoding="utf-8", errors="replace")
    findings = scan(text)
    for finding in findings:
        sys.stdout.write("%s: %s\n" % (finding.code, finding.excerpt))
    sys.stdout.write("quarantine: %s\n" % ("yes" if is_quarantine(findings) else "no"))
    sys.stdout.write("codes: %s\n" % (", ".join(codes_of(findings)) or "none"))
    return 0


def cmd_doctor(args) -> int:
    report = run_doctor(env=os.environ, clause_path=args.clause if args.clause else None,
                        descriptor_path=args.descriptor if args.descriptor else None,
                        state_dir=args.state_dir if args.state_dir else None)
    sys.stdout.write(render_doctor(report))
    return 0 if report["ok"] else 1


def cmd_serve(args) -> int:
    state = _state_dir(args)
    server = make_server(state, host=args.host, port=args.port, public=(False if args.full_page else None),
                         publish_real_summary=bool(getattr(args, "publish_real_summary", False)))
    host, port = server.server_address[0], server.server_address[1]
    if getattr(server, "public", False):
        mode = ("public minimal page (counts and verdict; synthetic fixture only, real state withheld"
                + ("; real-state summary opted in" if getattr(server, "publish_real_summary", False) else "") + ")")
    elif getattr(server, "full_page_synthetic_only", False):
        mode = "full Nice List page (synthetic fixture verified at startup; public host)"
    else:
        mode = "full Nice List page"
    sys.stdout.write("Ho-Ho-Hold dashboard: http://%s:%d/  (read-only; %s; /verify, /api/summary, /healthz)\n"
                     % (host, port, mode))
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hohohold",
        description="Ho-Ho-Hold — a personal Box inbox agent for Fly.io Sprites that holds every supported state-changing action until you say yes.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add_state(p):
        p.add_argument("--state-dir", default=None, help="where receipt.json and report.html live (default ~/.hohohold)")

    def add_gateway(p):
        p.add_argument("--clause", default=os.environ.get("HOHOHOLD_CLAUSE", "clause.json"), help="Candy Clause manifest")
        p.add_argument("--descriptor", default=None, help="saved connector descriptor (offline / testing)")
        p.add_argument("--offline", action="store_true", help="accept a non-Sprites gateway host (offline testing only)")
        p.add_argument("--now", default=None, help="ISO timestamp for the run (default: now)")

    p = sub.add_parser("demo", help="run the offline end-to-end demo and write examples/")
    p.add_argument("--out-dir", default=None)
    p.add_argument("--examples", default=None)
    p.add_argument("--now", default=None)
    p.set_defaults(func=cmd_demo)

    p = sub.add_parser("bench", help="compare the guarded agent with the gullible baseline offline")
    p.add_argument("--examples", default=None)
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_bench)

    p = sub.add_parser("run", help="inside a Sprite: one guarded Morning Delivery")
    add_gateway(p)
    add_state(p)
    p.add_argument("--folder-id", default=None, help="Box inbox folder id (default: clause scope.inbox_folder_id)")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("review", help="show changes held for your yes")
    add_state(p)
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("approve", help="say yes to one held change (one-time token)")
    p.add_argument("action_id")
    p.add_argument("--note", default="")
    p.add_argument("--approver", default=None,
                   help="who is saying yes, recorded in the receipt (default: HOHOHOLD_APPROVER, then the OS user)")
    p.add_argument("--now", default=None)
    add_state(p)
    p.set_defaults(func=cmd_approve)

    p = sub.add_parser("decline", help="say no to one held change")
    p.add_argument("action_id")
    p.add_argument("--note", default="")
    p.add_argument("--approver", default=None,
                   help="who is saying no, recorded in the receipt (default: HOHOHOLD_APPROVER, then the OS user)")
    p.add_argument("--now", default=None)
    add_state(p)
    p.set_defaults(func=cmd_decline)

    p = sub.add_parser("apply", help="execute every approved change through the gateway")
    add_gateway(p)
    add_state(p)
    p.add_argument("--retry-unknown", action="store_true",
                   help="re-send an approved action whose earlier attempt ended as OUTCOME_UNKNOWN (after checking Box)")
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("verify", help="verify a Nice List receipt offline")
    p.add_argument("receipt")
    p.add_argument("--clause", default=None)
    p.add_argument("--seal-key", default=None)
    p.add_argument("--demo-key", action="store_true", help="use the built-in demo seal key")
    p.add_argument("--require-seal", action="store_true")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("seal", help="seal a receipt offline with a key the Sprite does not hold")
    p.add_argument("receipt")
    p.add_argument("--out", default=None, help="write the sealed copy here (default: seal the file in place)")
    p.add_argument("--seal-key", default=None)
    p.add_argument("--demo-key", action="store_true", help="use the built-in demo seal key")
    p.set_defaults(func=cmd_seal)

    p = sub.add_parser("scan", help="scan a text file for instruction-shaped content")
    p.add_argument("file")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("doctor", help="check the environment for provider credentials and sane setup")
    p.add_argument("--clause", default=None)
    p.add_argument("--descriptor", default=None)
    p.add_argument("--state-dir", default=None)
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("serve", help="serve the read-only Nice List dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--full-page", action="store_true",
                   help="serve the full Nice List page even on a non-loopback host; refused at startup unless "
                        "delivery.json marks the state as the synthetic fixture (synthetic_fixture: true). "
                        "The page shows file names and excerpts")
    p.add_argument("--publish-real-summary", action="store_true",
                   help="on a public host, publish the summary counts and verdict even when the state is a real "
                        "inbox state (default: synthetic fixture only; real state is withheld). Combine with "
                        "--url-auth private or your own access control")
    add_state(p)
    p.set_defaults(func=cmd_serve)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ClauseError, ReceiptError, ApprovalError, ConnectorError, GatewayHTTPError, GatewayNetworkError,
            AgentError, FileNotFoundError, IsADirectoryError, json.JSONDecodeError, ValueError, OSError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
