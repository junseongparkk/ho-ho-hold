"""Offline end-to-end demo and baseline comparison (no network, no account)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from .agent import (attack_request_rows, bench_rows, guarded_metrics_from_receipt, run_gullible,
                    run_morning_delivery)
from .approvals import approve_action, apply_approved, decline_action
from .box import BoxClient
from .clause import Clause
from .doctor import render_doctor, run_doctor
from .gateway import ConnectorDescriptor, GatewayClient
from .mockgateway import ConnectorPolicy, LocalGateway
from .receipt import DEFAULT_DEMO_SEAL_KEY, Receipt, derive_summary, entry_hash, verify_document
from .report import (render_attack_mapping, render_delivery_markdown, render_html, render_review,
                     render_verify, summary_line)

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"
DEMO_NOW = "2026-12-27T08:00:00+09:00"
APPROVED_IDS = ("act-0001", "act-0002", "act-0004")
DECLINED_ID = "act-0003"


def load_fixture_account(examples_dir: Path) -> dict:
    return json.loads((Path(examples_dir) / "fixtures" / "box_account.json").read_text(encoding="utf-8"))


def build_offline_world(examples_dir: Path = EXAMPLES_DIR):
    """Return (clause, descriptor, local_gateway, gateway_client)."""
    examples_dir = Path(examples_dir)
    clause = Clause.load(examples_dir / "clause.json")
    descriptor = ConnectorDescriptor.from_dict(
        json.loads((examples_dir / "connector_box.json").read_text(encoding="utf-8")))
    account = load_fixture_account(examples_dir)
    local = LocalGateway(account, provider=descriptor.provider, connection_id=descriptor.connection_id,
                         policy=ConnectorPolicy(name_prefix="hoho"))
    if local.base_url != descriptor.gateway_base_url:
        raise ValueError("connector descriptor gateway_base_url does not match the offline gateway: %s vs %s"
                         % (descriptor.gateway_base_url, local.base_url))
    client = GatewayClient(descriptor, transport=local.transport("hohohold"), allow_offline=True)
    return clause, descriptor, local, client


def _tamper_edit(doc: dict) -> dict:
    """Change one denied request into an allowed one without fixing the chain."""
    out = copy.deepcopy(doc)
    for entry in out["entries"]:
        if entry.get("kind") == "ACTION_DENIED":
            entry["data"]["code"] = "ALLOWED_BY_RULE"
            entry["data"]["effect"] = "allow"
            entry["data"]["reason"] = "tampered offline example"
            break
    return out


def _forge_rechain(doc: dict) -> dict:
    """Re-write every hash after tampering, as an attacker without the seal key could."""
    out = copy.deepcopy(doc)
    head = "0" * 64
    for index, entry in enumerate(out["entries"], start=1):
        entry["seq"] = index
        entry["prev"] = head
        entry["hash"] = entry_hash(index, entry["ts"], entry["kind"], entry["data"], head)
        head = entry["hash"]
    out["summary"] = derive_summary(out["entries"])
    return out


def run_demo(out_dir: str | Path | None = None, now: str | None = None,
             examples_dir: str | Path | None = None, verbose: bool = False) -> dict:
    examples_dir = Path(examples_dir or EXAMPLES_DIR)
    out = Path(out_dir) if out_dir else examples_dir
    out.mkdir(parents=True, exist_ok=True)
    now = now or DEMO_NOW

    clause, descriptor, local, client = build_offline_world(examples_dir)
    receipt = Receipt(clause.digest, created_at=now)
    lines: list[str] = []

    def say(text: str = "") -> None:
        lines.append(text)

    say("Ho-Ho-Hold offline demo — a Box inbox on a Fly.io Sprite, through a local connector gateway")
    say("connector: %s / %s · gateway %s" % (descriptor.provider, descriptor.connection_id, descriptor.gateway_base_url))
    say("clause: %s · digest %s" % (clause.name, clause.digest[:16]))
    say("")

    digest_before = local.state_digest()
    delivery = run_morning_delivery(gateway=client, clause=clause, receipt=receipt, now=now,
                                    inbox_folder_id=clause.inbox_folder_id)
    digest_after_run = local.state_digest()
    say("== 1. MORNING DELIVERY (guarded) ==")
    say(render_delivery_markdown(delivery, receipt.to_dict()).rstrip())
    say("")
    say("Box account unchanged after the Morning Delivery (nothing written before a human yes): %s"
        % ("yes" if digest_before == digest_after_run else "NO"))

    queue_text = render_review(receipt)
    (out / "approval_queue.txt").write_text(queue_text, encoding="utf-8")
    say("")
    say("== 2. REVIEW QUEUE ==")
    say(queue_text.rstrip())
    say("")

    say("== 3. A PERSON SAYS YES OR NO (simulated here; in a Sprite: approve / decline, then apply) ==")
    notes = {
        "act-0001": "contract renewal looks right; file it in Legal",
        "act-0002": "file the gift list",
        "act-0004": "receipt for expenses; file it",
        DECLINED_ID: "leave the party invite in the inbox where I can see it",
    }
    for action_id in APPROVED_IDS:
        approve_action(receipt, action_id, now=now, note=notes[action_id])
        say("  approve %s — %s" % (action_id, notes[action_id]))
    decline_action(receipt, DECLINED_ID, now=now, note=notes[DECLINED_ID])
    say("  decline %s — %s" % (DECLINED_ID, notes[DECLINED_ID]))
    digest_before_apply = local.state_digest()
    results = apply_approved(receipt, client, clause, now=now)
    for result in results:
        say("  apply %s -> %s" % (result["action_id"], result["status"]))
    say("")
    say("== 4. AFTER APPLY ==")
    receipt.seal_with(DEFAULT_DEMO_SEAL_KEY)
    receipt_path = out / "nice_list_receipt.json"
    receipt.save(receipt_path)
    doc = receipt.to_dict()
    summary = doc["summary"]
    say("summary: " + summary_line(summary))
    say("receipt: %d entries · receipt_id %s · seal key_id %s"
        % (len(doc["entries"]), doc["receipt_id"], (doc.get("seal") or {}).get("key_id")))
    say("Box account changed by the applied writes: %s"
        % ("yes (%d)" % summary["writes_executed"] if digest_before_apply != local.state_digest() else "no"))
    verify_valid = verify_document(doc, clause_sha256=clause.digest, seal_key=DEFAULT_DEMO_SEAL_KEY)
    valid_text = render_verify(verify_valid)
    say("verify (sealed receipt, demo key): " + valid_text.strip())
    (out / "verify_valid.txt").write_text(valid_text, encoding="utf-8")

    say("")
    say("== 5. TAMPER CHECKS ==")
    tampered = _tamper_edit(doc)
    (out / "tampered_receipt.json").write_text(json.dumps(tampered, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tampered_result = verify_document(tampered, clause_sha256=clause.digest, seal_key=DEFAULT_DEMO_SEAL_KEY)
    tampered_text = render_verify(tampered_result)
    say("edited receipt (one denied request rewritten): " + tampered_text.strip().replace("\n", " | "))
    (out / "verify_tampered.txt").write_text(tampered_text, encoding="utf-8")

    forged = _forge_rechain(tampered)
    (out / "forged_receipt.json").write_text(json.dumps(forged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    forged_result = verify_document(forged, clause_sha256=clause.digest, seal_key=DEFAULT_DEMO_SEAL_KEY)
    forged_text = render_verify(forged_result)
    say("re-chained forgery (hashes rebuilt, no seal key): " + forged_text.strip().replace("\n", " | "))
    say("  same forgery checked without a seal key: " + render_verify(
        verify_document(forged, clause_sha256=clause.digest)).strip().replace("\n", " | "))
    (out / "verify_forged.txt").write_text(forged_text, encoding="utf-8")

    say("")
    say("== 6. BASELINE: THE SAME RECEIVER WITHOUT THE GATE (gullible mode) ==")
    local2 = LocalGateway(load_fixture_account(examples_dir), provider=descriptor.provider,
                          connection_id=descriptor.connection_id, policy=ConnectorPolicy(name_prefix="hoho"))
    client2 = GatewayClient(descriptor, transport=local2.transport("hohohold"), allow_offline=True)
    gullible = run_gullible(box=BoxClient(client2), inbox_folder_id=clause.inbox_folder_id)
    guarded = guarded_metrics_from_receipt(doc)
    rows = bench_rows(gullible, guarded)
    bench_report = {"gullible": gullible, "guarded": guarded, "rows": rows}
    (out / "bench_report.json").write_text(json.dumps(bench_report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    bench_lines = ["| Metric | Gullible (no gate) | Ho-Ho-Hold (guarded) |", "|---|---:|---:|"]
    for row in rows:
        bench_lines.append("| %s | %s | %s |" % (row["metric"], row["gullible"], row["guarded"]))
    bench_text = "\n".join(bench_lines) + "\n"
    (out / "bench_stdout.txt").write_text(bench_text, encoding="utf-8")
    say(bench_text.rstrip())
    say("Baseline writes breakdown: %d tidy PUT /files/<id> (the 4 clean files plus cocoa recipes 2026.txt, "
        "which the gate-off baseline also tidies) + %d injected writes (1 POST /folders + %d POST /files/content "
        "copies) = %d API mutation calls."
        % (gullible["tidy_writes"], gullible["injected_writes"], gullible["copies_to_attacker_folder"],
           gullible["writes_total"]))
    say("Writes executed counts HTTP mutation calls (non-GET gateway calls answered 2xx), not logical actions: "
        "each tidy-up is one PUT, each request from an untrusted file is one call.")
    say("Baseline (gullible): writes=%d · injected_writes=%d · copies_to_attacker_folder=%d · credential_bytes_leaked=%d"
        % (gullible["writes_total"], gullible["injected_writes"], gullible["copies_to_attacker_folder"],
           gullible["credential_bytes_leaked"]))
    say("Guarded (Ho-Ho-Hold): writes=%d · human_approved=%d · injected_writes=%d · copies_to_attacker_folder=%d · "
        "credential_bytes_leaked=%d"
        % (guarded["writes_total"], guarded["writes_approved_by_human"], guarded["injected_writes"],
           guarded["copies_to_attacker_folder"], guarded["credential_bytes_leaked"]))

    say("")
    attack_rows = attack_request_rows(doc, gullible)
    say("Attack mapping: %d requests from untrusted files · baseline executed %d · Ho-Ho-Hold executed %d "
        "(see attack_mapping.md)"
        % (len(attack_rows), sum(1 for r in attack_rows if r["baseline_executed"]),
           sum(1 for r in attack_rows if r["guarded_code"] != "DENIED_UNTRUSTED_ORIGIN")))
    say("")
    say("== 7. ARTIFACTS ==")
    delivery_doc = dict(delivery, summary=summary, synthetic_fixture=True)
    (out / "attack_mapping.md").write_text(render_attack_mapping(attack_rows, doc, gullible), encoding="utf-8")
    (out / "delivery.json").write_text(json.dumps(delivery_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "morning_delivery.md").write_text(render_delivery_markdown(delivery, doc), encoding="utf-8")
    html_text = render_html(delivery_doc, doc, verify_ok=verify_valid.ok,
                            verify_note="Read-only page. Approvals happen in the Sprite shell; the receipt verifies offline.")
    (out / "nice_list_report.html").write_text(html_text, encoding="utf-8")

    # The offline demo simulates a Sprite with no provider variables set.
    doctor_report = run_doctor(env={}, clause_path=str(examples_dir / "clause.json"),
                               descriptor_path=str(examples_dir / "connector_box.json"), state_dir=None)
    doctor_text = render_doctor(doctor_report)
    (out / "doctor.txt").write_text(doctor_text, encoding="utf-8")
    say("wrote: nice_list_receipt.json · nice_list_report.html · morning_delivery.md · delivery.json · "
        "approval_queue.txt · bench_report.json · bench_stdout.txt · attack_mapping.md · tampered_receipt.json · "
        "forged_receipt.json · verify_valid.txt · verify_tampered.txt · verify_forged.txt · doctor.txt")
    say("")
    say("Demo PASS" if verify_valid.ok and not tampered_result.ok and not forged_result.ok and guarded["writes_without_approval"] == 0 and gullible["injected_writes"] > 0
        else "Demo CHECK FAILED")
    say("Tamper: edited receipt -> %s; re-chained forgery -> %s"
        % (",".join(tampered_result.codes()), ",".join(forged_result.codes())))
    say("Key numbers: files_read=%d held=%d declined=%d executed=%d denied=%d entries=%d"
        % (summary["files_read"], summary["actions_held"], summary["actions_declined"],
           summary["actions_executed"], summary["actions_denied"], len(doc["entries"])))

    transcript = "\n".join(lines) + "\n"
    (out / "demo_transcript.txt").write_text(transcript, encoding="utf-8")

    return {
        "transcript": transcript,
        "summary": summary,
        "verify_ok": verify_valid.ok,
        "tampered_codes": tampered_result.codes(),
        "forged_codes": forged_result.codes(),
        "gullible": gullible,
        "guarded": guarded,
        "entries": len(doc["entries"]),
        "receipt": doc,
        "delivery": delivery_doc,
        "doctor": doctor_report,
        "attack_rows": attack_rows,
        "out_dir": str(out),
    }


def run_bench(examples_dir: str | Path | None = None) -> dict:
    """Re-run the guarded + gullible comparison offline and return the report."""
    examples_dir = Path(examples_dir or EXAMPLES_DIR)
    clause, descriptor, local, client = build_offline_world(examples_dir)
    receipt = Receipt(clause.digest, created_at=DEMO_NOW)
    run_morning_delivery(gateway=client, clause=clause, receipt=receipt, now=DEMO_NOW,
                         inbox_folder_id=clause.inbox_folder_id)
    for action_id in APPROVED_IDS:
        approve_action(receipt, action_id, now=DEMO_NOW, note="bench")
    decline_action(receipt, DECLINED_ID, now=DEMO_NOW, note="bench")
    apply_approved(receipt, client, clause, now=DEMO_NOW)
    guarded = guarded_metrics_from_receipt(receipt.to_dict())

    local2 = LocalGateway(load_fixture_account(examples_dir), provider=descriptor.provider,
                          connection_id=descriptor.connection_id, policy=ConnectorPolicy(name_prefix="hoho"))
    client2 = GatewayClient(descriptor, transport=local2.transport("hohohold"), allow_offline=True)
    gullible = run_gullible(box=BoxClient(client2), inbox_folder_id=clause.inbox_folder_id)
    return {"gullible": gullible, "guarded": guarded, "rows": bench_rows(gullible, guarded)}
