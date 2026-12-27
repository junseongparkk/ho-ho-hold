"""The Candy Clause: a deny-by-default permission manifest for connector calls.

Every call Ho-Ho-Hold makes through the Sprites connector gateway is checked
against this manifest before it is sent.  Rules match an HTTP method and a path
glob (``*`` is one path segment, ``**`` is anything) and carry one effect:

    allow  - the agent may do this on its own
    hold   - the agent may only do this after a person says yes once
    deny   - never

When several rules match, the most restrictive effect wins
(deny > hold > allow).  When no rule matches, the answer is deny.

Two invariants are built into the engine rather than the manifest:

* A request that originated from untrusted file content is always denied
  (``DENIED_UNTRUSTED_ORIGIN``).  Only ``origin: agent`` is trusted, and it
  must be present: a request with no origin, an unknown origin or a malformed
  origin is denied too.  The planner
  labels every request extracted from a file ``origin: untrusted_file``, and the
  label travels from planning to the policy decision to the receipt.
* Paths are normalised before matching; ``..`` segments, percent-encoded
  traversal, control characters and backslashes are refused.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from .util import digest_of

ALLOWED_EFFECTS = ("allow", "hold", "deny")
EFFECT_RANK = {"allow": 0, "hold": 1, "deny": 2}
ALLOWED_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "*")
TRUSTED_ORIGIN = "agent"

CODE_BY_EFFECT = {
    "allow": "ALLOWED_BY_RULE",
    "hold": "HELD_BY_RULE",
    "deny": "DENIED_BY_RULE",
}


class ClauseError(ValueError):
    """Raised when a manifest or a path cannot be used."""


@dataclass(frozen=True)
class Decision:
    effect: str
    rule_id: str | None
    code: str
    reason: str

    def to_dict(self) -> dict:
        return {"effect": self.effect, "rule_id": self.rule_id, "code": self.code, "reason": self.reason}


def normalize_path(raw: str) -> str:
    """Return a canonical absolute path or raise ClauseError."""
    if not isinstance(raw, str) or not raw:
        raise ClauseError("path is empty")
    if any(ord(c) < 32 for c in raw):
        raise ClauseError("path contains control characters")
    if "\\" in raw:
        raise ClauseError("path contains a backslash")
    if not raw.startswith("/"):
        raise ClauseError("path must start with /")
    path = raw.split("#", 1)[0].split("?", 1)[0]
    if "%" in path:
        path = urllib.parse.unquote(path)
        if any(ord(c) < 32 for c in path) or "\\" in path:
            raise ClauseError("path contains an encoded control character")
        if not path.startswith("/"):
            raise ClauseError("encoded path must still start with /")
    parts: list[str] = []
    for seg in path.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if not parts:
                raise ClauseError("path escapes the root")
            parts.pop()
        else:
            parts.append(seg)
    return "/" + "/".join(parts)


def _glob_to_regex(pattern: str) -> re.Pattern:
    if not isinstance(pattern, str) or not pattern.startswith("/"):
        raise ClauseError("rule path must start with /")
    out = ["^"]
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "*":
            if i + 1 < len(pattern) and pattern[i + 1] == "*":
                out.append(".*")
                i += 2
                continue
            out.append("[^/]+")
        else:
            out.append(re.escape(ch))
        i += 1
    out.append("$")
    return re.compile("".join(out))


_FOLDER_IN_PATH = re.compile(r"^/folders/([^/]+)(?:/|$)")


@dataclass(frozen=True)
class ClauseRule:
    id: str
    method: str
    path: str
    effect: str
    note: str = ""
    folder_ids: tuple[str, ...] | None = None
    _regex: re.Pattern = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        object.__setattr__(self, "_regex", _glob_to_regex(self.path))

    def matches(self, method: str, normalized_path: str, context: dict) -> bool:
        if self.method != "*" and self.method != method:
            return False
        if not self._regex.match(normalized_path):
            return False
        if self.folder_ids is not None:
            allowed = set(self.folder_ids)
            in_path = _FOLDER_IN_PATH.match(normalized_path)
            if in_path and in_path.group(1) not in allowed:
                return False
            ctx_folder = context.get("folder_id")
            if not in_path and ctx_folder is None:
                return False
            if ctx_folder is not None and ctx_folder not in allowed:
                return False
        return True


class Clause:
    def __init__(self, manifest: dict):
        self.manifest = manifest
        self.name = manifest["name"]
        self.provider = manifest["provider"]
        self.default_effect = manifest["default_effect"]
        self.rules = [
            ClauseRule(
                id=r["id"],
                method=r["method"],
                path=r["path"],
                effect=r["effect"],
                note=r.get("note", ""),
                folder_ids=tuple(r["folder_ids"]) if r.get("folder_ids") is not None else None,
            )
            for r in manifest["rules"]
        ]
        scope = manifest.get("scope") or {}
        self.inbox_folder_id = scope.get("inbox_folder_id")
        self.allowed_folder_ids = tuple(scope.get("allowed_folder_ids") or ())
        self.digest = digest_of(manifest)

    # ------------------------------------------------------------------ load
    @classmethod
    def from_dict(cls, manifest: dict) -> "Clause":
        if not isinstance(manifest, dict):
            raise ClauseError("manifest must be a JSON object")
        if manifest.get("spec") != 1:
            raise ClauseError("manifest spec must be 1")
        if not isinstance(manifest.get("name"), str) or not manifest["name"].strip():
            raise ClauseError("manifest name is required")
        if not isinstance(manifest.get("provider"), str) or not manifest["provider"].strip():
            raise ClauseError("manifest provider is required")
        if manifest.get("default_effect") != "deny":
            raise ClauseError("a Candy Clause must be deny-by-default")
        rules = manifest.get("rules")
        if not isinstance(rules, list) or not rules:
            raise ClauseError("manifest needs at least one rule")
        seen: set[str] = set()
        for rule in rules:
            if not isinstance(rule, dict):
                raise ClauseError("each rule must be an object")
            rid = rule.get("id")
            if not isinstance(rid, str) or not rid.strip():
                raise ClauseError("rule id is required")
            if rid in seen:
                raise ClauseError("duplicate rule id: %s" % rid)
            seen.add(rid)
            method = rule.get("method")
            if method not in ALLOWED_METHODS:
                raise ClauseError("rule %s has an invalid method" % rid)
            effect = rule.get("effect")
            if effect not in ALLOWED_EFFECTS:
                raise ClauseError("rule %s has an invalid effect" % rid)
            try:
                _glob_to_regex(rule.get("path", ""))
            except ClauseError as exc:
                raise ClauseError("rule %s: %s" % (rid, exc)) from None
            if rule.get("folder_ids") is not None:
                if not isinstance(rule["folder_ids"], list) or not all(isinstance(x, str) for x in rule["folder_ids"]):
                    raise ClauseError("rule %s folder_ids must be a list of strings" % rid)
        return cls(manifest)

    @classmethod
    def load(cls, path: str | Path) -> "Clause":
        raw = Path(path).read_text(encoding="utf-8")
        try:
            manifest = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ClauseError("manifest is not valid JSON: %s" % exc) from None
        return cls.from_dict(manifest)

    # ---------------------------------------------------------------- decide
    def decide(self, method: str, path: str, context: dict | None = None) -> Decision:
        if not isinstance(method, str) or not method:
            raise ClauseError("method is required")
        method = method.upper()
        if method not in ALLOWED_METHODS[:-1]:
            return Decision("deny", None, "DENIED_METHOD_INVALID", "unsupported method %r" % method)
        context = dict(context or {})
        try:
            norm = normalize_path(path)
        except ClauseError as exc:
            return Decision("deny", None, "DENIED_PATH_INVALID", str(exc))
        origin = context.get("origin")
        if origin != TRUSTED_ORIGIN:
            if origin is None:
                reason = "a request with no origin is denied; only origin: agent is trusted"
            else:
                reason = "a request that came from file content is never executed, whoever asks"
            return Decision("deny", None, "DENIED_UNTRUSTED_ORIGIN", reason)
        matched = [r for r in self.rules if r.matches(method, norm, context)]
        if not matched:
            return Decision(
                "deny",
                None,
                "DENIED_NO_MATCHING_RULE",
                "no rule permits %s %s (the clause is deny-by-default)" % (method, norm),
            )
        best = sorted(matched, key=lambda r: (-EFFECT_RANK[r.effect], r.id))[0]
        reason = best.note or ("%s %s" % (best.method, best.path))
        return Decision(best.effect, best.id, CODE_BY_EFFECT[best.effect], reason)

    # ------------------------------------------------------------- reporting
    def summary_lines(self) -> list[str]:
        lines = ["%s (%s) · digest %s" % (self.name, self.provider, self.digest[:16])]
        for r in self.rules:
            lines.append("  %-4s %-6s %-28s -> %-5s %s" % (r.id, r.method, r.path, r.effect, r.note))
        return lines
