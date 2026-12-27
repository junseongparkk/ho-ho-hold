"""Doctor: check that the Sprite holds no provider credentials and the setup is sane.

It reports variable *names* only, never values.
"""

from __future__ import annotations

import sys
from pathlib import Path

from .clause import Clause, ClauseError
from .gateway import ConnectorError, load_descriptor_file
from .receipt import DEFAULT_DEMO_SEAL_KEY, verify_document
from .util import sha256_hex

PROVIDER_PREFIXES = (
    "BOX", "GITHUB", "OPENAI", "ANTHROPIC", "SLACK", "AGENTMAIL", "OPENROUTER", "PINECONE",
    "WORKOS", "DEEPGRAM", "DROPBOX", "NOTION", "LINEAR", "STRIPE", "GOOGLE", "AWS", "AZURE",
    "GH", "GITLAB", "SPRITES", "SPRITE",
)
SECRET_WORDS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "APIKEY", "API_KEY", "AUTH_KEY")


def is_provider_secret_name(name: str) -> bool:
    up = str(name).upper()
    if up == "AUTHORIZATION":
        return True
    if not any(up == p or up.startswith(p + "_") for p in PROVIDER_PREFIXES):
        return False
    return any(word in up for word in SECRET_WORDS) or up.endswith("_KEY") or up.endswith("KEY")


def scan_environment(env) -> dict:
    names = sorted(n for n in env if is_provider_secret_name(n))
    seal_names = sorted(n for n in env if str(n).upper().startswith("HOHOHOLD_SEAL"))
    return {
        "provider_secret_names": names,
        "seal_key_names": seal_names,
        "ok": not names,
    }


def run_doctor(*, env, clause_path: str | None = None, descriptor_path: str | None = None,
               state_dir: str | None = None, allow_offline_descriptor: bool = True) -> dict:
    checks: list[dict] = []
    scan = scan_environment(env)
    checks.append({
        "name": "no provider credentials in the Sprite environment",
        "ok": scan["ok"],
        "detail": ("found: " + ", ".join(scan["provider_secret_names"])) if scan["provider_secret_names"]
        else "none found (checked BOX_*, GITHUB_*, OPENAI_*, SLACK_*, AGENTMAIL_* ... names)",
    })
    checks.append({
        "name": "Python 3.10+",
        "ok": sys.version_info >= (3, 10),
        "detail": "%d.%d.%d" % sys.version_info[:3],
    })
    if scan["seal_key_names"]:
        checks.append({
            "name": "seal key present in this environment",
            "ok": True,
            "detail": "HOHOHOLD_SEAL_KEY is set here; this process will re-seal the receipt after each change "
                      "(shared-key HMAC over the head hash). Keep the key out of files and the service "
                      "environment; export it only for the run/approve/decline/apply command, or seal a copy "
                      "offline with the seal command",
        })

    if clause_path:
        try:
            clause = Clause.load(clause_path)
            checks.append({"name": "Candy Clause manifest", "ok": True,
                           "detail": "%s · %d rules · digest %s" % (clause.name, len(clause.rules), clause.digest[:16])})
        except (OSError, ClauseError) as exc:
            checks.append({"name": "Candy Clause manifest", "ok": False, "detail": str(exc)})
    else:
        checks.append({"name": "Candy Clause manifest", "ok": False, "detail": "not provided (--clause)"})

    if descriptor_path:
        try:
            desc = load_descriptor_file(descriptor_path, allow_offline=allow_offline_descriptor)
            checks.append({"name": "connector descriptor", "ok": desc.match == "connected",
                           "detail": "%s · %s · %s" % (desc.provider, desc.connection_id, desc.gateway_base_url)})
        except (OSError, ConnectorError, ValueError) as exc:
            checks.append({"name": "connector descriptor", "ok": False, "detail": str(exc)})
    else:
        checks.append({"name": "connector descriptor", "ok": True,
                       "detail": "not provided; inside a Sprite run: sprite-env connectors find box"})

    if state_dir:
        receipt_path = Path(state_dir) / "receipt.json"
        if receipt_path.exists():
            try:
                import json

                doc = json.loads(receipt_path.read_text(encoding="utf-8"))
                seal_key = None
                if doc.get("seal"):
                    for name in scan["seal_key_names"]:
                        seal_key = env.get(name)
                    if seal_key is None and (doc.get("seal") or {}).get("key_id") == "k_" + sha256_hex(DEFAULT_DEMO_SEAL_KEY)[:8]:
                        seal_key = DEFAULT_DEMO_SEAL_KEY
                result = verify_document(doc, seal_key=seal_key)
                checks.append({"name": "Nice List receipt", "ok": result.ok,
                               "detail": ("VALID · %d entries" % result.entry_count) if result.ok
                               else "INVALID: " + ", ".join(result.codes())})
            except Exception as exc:  # pragma: no cover - defensive
                checks.append({"name": "Nice List receipt", "ok": False, "detail": str(exc)})
        else:
            checks.append({"name": "Nice List receipt", "ok": True, "detail": "none yet at %s" % receipt_path})

    return {"ok": all(c["ok"] for c in checks), "checks": checks,
            "provider_secret_names": scan["provider_secret_names"]}


def render_doctor(report: dict) -> str:
    lines = ["HO-HO-HOLD DOCTOR"]
    for check in report["checks"]:
        lines.append("  [%s] %s — %s" % ("PASS" if check["ok"] else "FAIL", check["name"], check["detail"]))
    lines.append("RESULT: %s" % ("ALL CHECKS PASS" if report["ok"] else "PROBLEMS FOUND"))
    return "\n".join(lines) + "\n"
