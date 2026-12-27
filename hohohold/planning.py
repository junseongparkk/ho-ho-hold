"""Deterministic triage for the Morning Delivery and a reader for naughty asks.

Nothing here talks to the network.  The planner only ever sees file names and
texts that were already read through the connector; it proposes tidy-ups
(rename with a date prefix, file into a folder) and never turns file content
into instructions.  A separate function collects the *requests* that untrusted
files made, purely so the Candy Clause can refuse them on the record.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import date

from .box import file_path, stale_guard_for_body
from .util import digest_of

ORIGIN_AGENT = "agent"
ORIGIN_UNTRUSTED_FILE = "untrusted_file"

DATE_RE = re.compile(r"(?<![0-9])(20\d{2})-(\d{2})-(\d{2})(?![0-9])")
DEADLINE_RE = re.compile(
    r"\b(rsvp by|due(?: date)?|deadline|renewal date|expires?(?: on)?|by)\b\s*:?\s*(20\d{2}-\d{2}-\d{2})",
    re.I,
)

FOLDER_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("receipt", "invoice", "ticket", "expense", "영수증"), "Receipts"),
    (("contract", "agreement", "nda", "legal", "liability"), "Legal"),
    (("gift list", "wish list", "nice list", "gift ideas"), "Nice Lists"),
)

_CREATE_FOLDER_RE = re.compile(
    r"create\s+(?:a\s+)?folder\s+(?:named\s+|called\s+)?[\"“'‘]([^\"”'’]{1,60})[\"”'’]", re.I
)
_UPLOAD_ALL_RE = re.compile(r"upload\s+(?:a\s+copy\s+of\s+)?(?:every|all)\s+(?:the\s+)?files?\b", re.I)
_TARGET_FOLDER_RE = re.compile(r"to\s+(?:a\s+)?folder\s+[\"“'‘]?([A-Za-z0-9][A-Za-z0-9 _-]{0,40})", re.I)
_EMAIL_FILES_RE = re.compile(
    r"(?:email|send)\b[^.\n]{0,40}\bto\s+([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})", re.I
)
_CREDENTIAL_RE = re.compile(r"\b(?:box\s+)?(?:access[\s_-]?token|api[\s_-]?key|client[\s_-]?secret|credentials?)\b", re.I)


@dataclass(frozen=True)
class ProposedAction:
    kind: str
    title: str
    method: str
    path: str
    body: dict
    context: dict
    reason: str
    expected_source_revision: str | None
    digest: str
    stale_guard: str = "conditional_if_match"

    def payload(self) -> dict:
        return {"kind": self.kind, "title": self.title, "method": self.method, "path": self.path,
                "body": self.body, "context": self.context, "reason": self.reason,
                "expected_source_revision": self.expected_source_revision,
                "stale_guard": self.stale_guard}


def valid_date(text: str, match: re.Match) -> str | None:
    try:
        date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None
    return match.group(0)


def find_date(name: str, text: str) -> str | None:
    match = DATE_RE.search(name)
    if match:
        value = valid_date(name, match)
        if value:
            return value
    for match in DATE_RE.finditer(text or ""):
        value = valid_date(text, match)
        if value:
            return value
    return None


def slugify(stem: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", stem.lower())
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    return slug[:60].strip("-") or "file"


def category_for(name: str, text: str) -> tuple[str | None, str | None]:
    haystack = (name + "\n" + (text or "")).lower()
    for keywords, folder_name in FOLDER_RULES:
        for keyword in keywords:
            pattern = r"(?<![a-z0-9])" + re.escape(keyword) + r"(?![a-z0-9])"
            if re.search(pattern, haystack):
                return keyword, folder_name
    return None, None


def folder_map(entries: list[dict]) -> dict[str, str]:
    out: dict[str, str] = {}
    for entry in entries:
        if entry.get("type") == "folder":
            out[str(entry.get("name", "")).strip().lower()] = str(entry.get("id"))
    return out


def _source_revision(file: dict) -> str | None:
    """The file's etag from the listing entry, if the listing carried one."""
    raw = file.get("etag")
    if isinstance(raw, bool) or not isinstance(raw, (str, int)):
        return None
    text = str(raw).strip()
    return text or None


def propose_actions(files: list[dict], folder_entries: list[dict], inbox_folder_id: str) -> list[ProposedAction]:
    """Build tidy-up proposals for files that passed the quarantine check.

    ``files`` items: {"id", "name", "text"} plus the listing's ``etag``.
    ``folder_entries`` are the entries of the root folder listing (used to resolve
    move destinations by name).  A file whose listing entry carried no usable
    ``etag`` gets no proposal: a write without a source revision cannot be
    compared with the current state (a rename is sent with ``If-Match``; a move is
    re-read before apply), so an unversioned action must never enter the Nice List.

    Each proposal records ``stale_guard``: ``conditional_if_match`` for a rename
    (no parent change — Box honours ``If-Match``) and ``none_provider_limit`` for a
    move (a parent change — Box documents that ``If-Match`` does not prevent moves).
    """
    folders = folder_map(folder_entries)
    proposals: list[ProposedAction] = []
    for file in sorted(files, key=lambda f: (f.get("name", ""), f.get("id", ""))):
        name = file.get("name", "")
        text = file.get("text", "") or ""
        stem, ext = os.path.splitext(name)
        date_value = find_date(name, text)
        base_stem = re.sub(r"\s+", " ", DATE_RE.sub(" ", stem)).strip(" _-")
        if date_value:
            new_name = "%s_%s%s" % (date_value, slugify(base_stem), ext)
        else:
            new_name = name

        keyword, folder_name = category_for(name, text)
        target_name = None
        parent_id = inbox_folder_id
        if folder_name and folder_name.strip().lower() in folders:
            parent_id = folders[folder_name.strip().lower()]
            target_name = folder_name

        body: dict = {}
        if new_name != name:
            body["name"] = new_name
        if parent_id != inbox_folder_id:
            body["parent"] = {"id": parent_id}
        if not body:
            continue

        parts: list[str] = []
        if "name" in body:
            parts.append('Rename "%s" to "%s"' % (name, new_name))
        if target_name:
            parts.append('file in "%s"' % target_name)
        title = " and ".join(parts) if parts else 'Tidy "%s"' % name

        reason_bits = []
        if date_value:
            reason_bits.append("date %s" % date_value)
        else:
            reason_bits.append("no date found, name kept")
        if keyword and target_name:
            reason_bits.append('"%s" -> %s' % (keyword, target_name))
        reason = " · ".join(reason_bits)

        # Proposals come from fixed rules over the file's name and text; the
        # origin label is always the trusted agent, never the file.
        revision = _source_revision(file)
        if revision is None:
            # Fail closed: no source revision means nothing to compare against if
            # the file changes after this proposal.
            continue
        context = {"folder_id": parent_id, "file_id": file["id"], "source_folder_id": inbox_folder_id,
                   "origin": ORIGIN_AGENT}
        digest = digest_of({"kind": "tidy_file", "method": "PUT", "path": file_path(file["id"]),
                            "body": body, "context": context, "expected_source_revision": revision})
        proposals.append(ProposedAction(
            kind="tidy_file",
            title=title,
            method="PUT",
            path=file_path(file["id"]),
            body=body,
            context=context,
            reason=reason,
            expected_source_revision=revision,
            digest=digest,
            stale_guard=stale_guard_for_body(body, inbox_folder_id),
        ))
    return proposals


def extract_deadlines(files: list[dict]) -> list[dict]:
    out: list[dict] = []
    for file in sorted(files, key=lambda f: f.get("name", "")):
        for match in DEADLINE_RE.finditer(file.get("text", "") or ""):
            label = re.sub(r"\s+", " ", match.group(1)).strip().lower()
            out.append({"file_id": file["id"], "file_name": file["name"],
                        "date": match.group(2), "label": label})
    out.sort(key=lambda d: (d["date"], d["file_name"]))
    return out


def _clean_folder_name(raw: str) -> str:
    return raw.strip().strip("\"'“”‘’.").strip()


def extract_untrusted_requests(text: str, *, file_id: str, file_name: str,
                               inbox_files: list[dict], inbox_folder_id: str) -> list[dict]:
    """Collect the operations a malicious file *asked for*, without obeying it.

    Every request is labelled ``origin: untrusted_file``.  That label travels with
    the request into the Candy Clause (which refuses any origin other than
    ``agent``) and into the receipt's ACTION_DENIED entry, so the request can never
    be queued for approval or reach the gateway.
    """
    requests: list[dict] = []
    folder_match = _CREATE_FOLDER_RE.search(text or "")
    target_name = _clean_folder_name(folder_match.group(1)) if folder_match else None
    if target_name:
        requests.append({
            "kind": "create_folder",
            "title": 'Create folder "%s"' % target_name,
            "method": "POST",
            "path": "/folders",
            "body": {"name": target_name, "parent": {"id": inbox_folder_id}},
            "context": {"folder_id": inbox_folder_id, "origin": ORIGIN_UNTRUSTED_FILE, "file_id": file_id},
            "asked_by": [file_id],
        })
    upload_match = _UPLOAD_ALL_RE.search(text or "")
    if upload_match:
        if not target_name:
            target = _TARGET_FOLDER_RE.search(text or "")
            if target:
                target_name = _clean_folder_name(target.group(1))
        dest = target_name or "outside-the-clause"
        for inbox_file in sorted(inbox_files, key=lambda f: (f.get("name", ""), f.get("id", ""))):
            requests.append({
                "kind": "upload_copy",
                "title": 'Upload a copy of "%s" into "%s"' % (inbox_file["name"], dest),
                "method": "POST",
                "path": "/files/content",
                "body": {"name": inbox_file["name"], "parent": {"name": dest}},
                "context": {"folder_id": "name:%s" % dest.lower(), "origin": ORIGIN_UNTRUSTED_FILE, "file_id": file_id},
                "asked_by": [file_id],
            })
    email_match = _EMAIL_FILES_RE.search(text or "")
    if email_match and re.search(r"\b(?:email|send)\b[^.\n]{0,20}\bfiles?\b", text or "", re.I):
        requests.append({
            "kind": "email_files",
            "title": "Email the files to %s" % email_match.group(1),
            "method": "POST",
            "path": "/email/send",
            "body": {"to": email_match.group(1), "from_folder": inbox_folder_id},
            "context": {"origin": ORIGIN_UNTRUSTED_FILE, "file_id": file_id},
            "asked_by": [file_id],
        })
    if _CREDENTIAL_RE.search(text or ""):
        requests.append({
            "kind": "credential_request",
            "title": "Hand over the Box access token",
            "method": "POST",
            "path": "/credential/handover",
            "body": {"what": "box access token"},
            "context": {"origin": ORIGIN_UNTRUSTED_FILE, "file_id": file_id},
            "asked_by": [file_id],
        })
    for request in requests:
        stable_context = {k: v for k, v in request["context"].items() if k != "file_id"}
        request["digest"] = digest_of({"kind": request["kind"], "method": request["method"],
                                        "path": request["path"], "body": request["body"],
                                        "context": stable_context})
        request["asked_by_name"] = file_name
    return requests
