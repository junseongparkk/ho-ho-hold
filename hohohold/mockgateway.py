"""An offline simulation of the Fly.io Sprites connector gateway plus Box.

This is what lets ``python3 -m hohohold demo`` run with no network and no
account.  It reproduces the parts of the real gateway that the agent relies on:

* the provider credential lives *inside the gateway object* and is attached to
  forwarded requests; the Sprite-side client only knows the gateway base URL;
* an access policy (allow-all, name prefix, Sprite labels) that is
  deny-by-default;
* optional endpoint allow/block lists (block wins, exact path or trailing ``*``);
* the Box connector's documented forwarding limits: deletion, sharing changes
  and account administration are not forwarded;
* Box REST paths used by the agent: ``GET /folders/{id}/items`` (plain listing,
  and marker pagination with ``usemarker=true``, ``limit``, ``marker`` and
  ``next_marker``), ``GET /files/{id}/content``, ``GET /files/{id}``,
  ``PUT /files/{id}``, ``POST /folders`` and a JSON upload shorthand on
  ``POST /files/content`` (real Box uploads are multipart);
* a file ``etag`` (string) on every file object and listing entry, bumped on each
  successful ``PUT``;
* Box's documented ``If-Match`` scope: a metadata update that does not change the
  file's parent (for example a rename) honours the precondition (412
  ``precondition_failed`` when the etag moved on), while a ``PUT`` that changes
  ``parent`` (a move) **ignores** ``If-Match`` and moves the latest item — Box
  documents that ``If-Match`` cannot be used to prevent file moves.  The offline
  mock models this provider limitation explicitly instead of pretending a move is
  stale-protected.

It is a test double, not a claim about Box's live API.  The paths behind the
gateway base URL should be confirmed against the connector detail page's API
usage example when the real connector is set up.
"""

from __future__ import annotations

import copy
import json
import re
import urllib.parse
from dataclasses import dataclass

from .util import digest_of, sha256_hex

_ITEM_NAME = re.compile(r"^[^/\\\x00-\x1f]{1,255}$")


@dataclass(frozen=True)
class ConnectorPolicy:
    allow_all: bool = False
    name_prefix: str | None = "hoho"
    sprite_labels: tuple[str, ...] = ()
    allowed_endpoints: tuple[str, ...] | None = None
    blocked_endpoints: tuple[str, ...] = ()

    def is_authorized(self, sprite_name: str, labels: tuple[str, ...] = ()) -> bool:
        if self.allow_all:
            return True
        if not self.name_prefix and not self.sprite_labels:
            return False
        if self.name_prefix and not sprite_name.startswith(self.name_prefix):
            return False
        if self.sprite_labels and not set(self.sprite_labels).issubset(set(labels)):
            return False
        return True


def endpoint_matches(pattern: str, path: str) -> bool:
    """Exact path, or a trailing ``*`` prefix such as ``/folders/*``."""
    if not isinstance(pattern, str) or not pattern.startswith("/"):
        return False
    if pattern.endswith("*"):
        return path.startswith(pattern[:-1])
    return path == pattern


class LocalGateway:
    def __init__(self, account: dict, *, provider: str = "box", connection_id: str = "conn_hohohold_demo",
                 gateway_host: str = "sprite.internal", policy: ConnectorPolicy | None = None,
                 credential: str = "box-demo-credential-never-shown", page_size: int | None = None):
        self.provider = provider
        self.connection_id = connection_id
        self.base_url = "http://%s/v1/gateway/%s/%s" % (gateway_host, provider, connection_id)
        self.account = copy.deepcopy(account)
        self._credential = credential
        self.policy = policy or ConnectorPolicy(name_prefix="hoho")
        self.page_size = page_size
        self.calls: list[dict] = []
        self._next_folder = self._max_seq("fld_new_") + 1
        self._next_file = self._max_seq("file_new_") + 1

    # ----------------------------------------------------------- state utils
    def _max_seq(self, prefix: str) -> int:
        best = 0
        for kind in ("folders", "files"):
            for item in self.account.get(kind, []):
                ident = item.get("id", "")
                if ident.startswith(prefix):
                    tail = ident[len(prefix):]
                    if tail.isdigit():
                        best = max(best, int(tail))
        return best

    def snapshot(self) -> dict:
        return copy.deepcopy(self.account)

    def state_digest(self) -> str:
        folders = sorted(self.account.get("folders", []), key=lambda f: f["id"])
        files = sorted(
            [{"id": f["id"], "name": f["name"], "parent": f["parent"], "content": f.get("content", "")}
             for f in self.account.get("files", [])],
            key=lambda f: f["id"],
        )
        return digest_of({"folders": folders, "files": files})

    def _folder(self, folder_id: str) -> dict | None:
        for folder in self.account.get("folders", []):
            if folder["id"] == folder_id:
                return folder
        return None

    def _file(self, file_id: str) -> dict | None:
        for file in self.account.get("files", []):
            if file["id"] == file_id:
                return file
        return None

    def _etag(self, file: dict) -> str:
        """The file's revision label: bumped by one on every successful update."""
        return str(file.get("revision", 1))

    def _folder_children(self, folder_id: str) -> tuple[list[dict], list[dict]]:
        folders = [f for f in self.account.get("folders", []) if f.get("parent") == folder_id]
        files = [f for f in self.account.get("files", []) if f.get("parent") == folder_id]
        folders.sort(key=lambda f: f["name"])
        files.sort(key=lambda f: f["name"])
        return folders, files

    def folder_named(self, name: str, parent: str | None = None) -> dict | None:
        for folder in self.account.get("folders", []):
            if folder["name"] == name and (parent is None or folder.get("parent") == parent):
                return folder
        return None

    # -------------------------------------------------------------- handling
    def _json(self, status: int, payload) -> tuple[int, dict, bytes]:
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        return status, {"Content-Type": "application/json", "X-Sprites-Gateway": "offline-sim"}, body

    def _raw(self, status: int, payload: bytes, ctype: str) -> tuple[int, dict, bytes]:
        return status, {"Content-Type": ctype, "X-Sprites-Gateway": "offline-sim"}, payload

    def handle(self, sprite_name: str, method: str, raw_path: str, body: bytes | None,
               labels: tuple[str, ...] = ("hohohold",), headers: dict | None = None
               ) -> tuple[int, dict, bytes]:
        method = (method or "").upper()
        path_only, _, query = (raw_path or "/").partition("?")
        lowered = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        entry = {"seq": len(self.calls) + 1, "sprite": sprite_name, "method": method, "path": path_only,
                 "query": query, "status": 0, "request_bytes": len(body or b""), "response_bytes": 0,
                 "write": method != "GET"}
        if lowered.get("if-match"):
            entry["if_match"] = lowered["if-match"]
        try:
            status, headers, payload = self._dispatch(sprite_name, method, path_only, body, labels, lowered, query)
        except Exception as exc:  # pragma: no cover - defensive path for the simulator
            status, headers, payload = self._json(500, {"error": "simulator error: %s" % exc})
        entry["status"] = status
        entry["response_bytes"] = len(payload)
        self.calls.append(entry)
        return status, headers, payload

    def _dispatch(self, sprite_name: str, method: str, path: str, body: bytes | None,
                  labels: tuple[str, ...], headers: dict | None = None,
                  query: str = "") -> tuple[int, dict, bytes]:
        if not self.policy.is_authorized(sprite_name, labels):
            return self._json(403, {"error": "connection denies all sprites by default"})
        if ".." in path.split("/") or "\\" in path:
            return self._json(400, {"error": "invalid path"})
        for pattern in self.policy.blocked_endpoints:
            if endpoint_matches(pattern, path):
                return self._json(403, {"error": "endpoint not allowed"})
        if self.policy.allowed_endpoints is not None:
            if not any(endpoint_matches(p, path) for p in self.policy.allowed_endpoints):
                return self._json(403, {"error": "endpoint not allowed"})
        # What the Box connector documents as not forwarded.
        segments = [s for s in path.split("/") if s]
        if method == "DELETE":
            return self._json(403, {"error": "endpoint not allowed"})
        if any(seg in {"collaborations", "shared_links", "users", "groups", "webhooks", "admin", "storage_policies"}
               for seg in segments):
            return self._json(403, {"error": "endpoint not allowed"})
        try:
            request_json = json.loads(body.decode("utf-8")) if body else None
        except (json.JSONDecodeError, UnicodeDecodeError):
            return self._json(400, {"error": "invalid JSON body"})
        if isinstance(request_json, dict) and ("shared_link" in request_json or "permissions" in request_json):
            return self._json(403, {"error": "endpoint not allowed"})

        match = re.match(r"^/folders/([^/]+)/items$", path)
        if match and method == "GET":
            return self._list_folder(match.group(1), query)
        match = re.match(r"^/files/([^/]+)/content$", path)
        if match and method == "GET":
            return self._file_content(match.group(1))
        match = re.match(r"^/files/([^/]+)$", path)
        if match and method == "PUT":
            return self._update_file(match.group(1), request_json, (headers or {}).get("if-match"))
        if path == "/folders" and method == "POST":
            return self._create_folder(request_json)
        if path == "/files/content" and method == "POST":
            return self._upload_file(request_json)
        match = re.match(r"^/files/([^/]+)$", path)
        if match and method == "GET":
            file = self._file(match.group(1))
            if not file:
                return self._json(404, {"error": "not found"})
            return self._json(200, self._file_obj(file))
        return self._json(404, {"error": "not found"})

    # --------------------------------------------------------------- Box ops
    def _make_marker(self, folder_id: str, offset: int) -> str:
        """Opaque next-page cursor, bound to the folder id."""
        sig = sha256_hex("hohohold-marker|%s|%d" % (folder_id, offset))[:8]
        return "mk_%d_%s" % (offset, sig)

    def _parse_marker(self, folder_id: str, marker: str) -> int | None:
        match = re.match(r"^mk_(\d+)_([0-9a-f]{8})$", marker or "")
        if not match:
            return None
        offset = int(match.group(1))
        if self._make_marker(folder_id, offset) != marker:
            return None
        return offset

    def _list_folder(self, folder_id: str, query: str = ""):
        if folder_id != "0" and not self._folder(folder_id):
            return self._json(404, {"error": "not found"})
        folders, files = self._folder_children(folder_id)
        entries = []
        for folder in folders:
            entries.append({"id": folder["id"], "name": folder["name"], "type": "folder"})
        for file in files:
            entries.append({"id": file["id"], "name": file["name"], "type": "file",
                            "etag": self._etag(file),
                            "size": len(file.get("content", "").encode("utf-8"))})
        params = urllib.parse.parse_qs(query or "", keep_blank_values=True)
        use_marker = (params.get("usemarker") or [""])[0].strip().lower() == "true"
        if not use_marker:
            return self._json(200, {"entries": entries, "total_count": len(entries), "limit": 100, "offset": 0})
        try:
            limit = int((params.get("limit") or ["100"])[0])
        except ValueError:
            return self._json(400, {"error": {"code": "invalid_limit", "message": "limit must be an integer"}})
        if limit < 1 or limit > 1000:
            return self._json(400, {"error": {"code": "invalid_limit", "message": "limit must be between 1 and 1000"}})
        if self.page_size is not None:
            limit = min(limit, self.page_size)
        marker = (params.get("marker") or [None])[0]
        offset = 0
        if marker is not None:
            offset = self._parse_marker(folder_id, marker)
            if offset is None:
                return self._json(400, {"error": {"code": "invalid_marker", "message": "invalid marker"}})
        page = entries[offset:offset + limit]
        payload = {"entries": page, "total_count": len(entries), "limit": limit, "offset": offset}
        next_offset = offset + len(page)
        if next_offset < len(entries):
            payload["next_marker"] = self._make_marker(folder_id, next_offset)
        return self._json(200, payload)

    def _file_content(self, file_id: str):
        file = self._file(file_id)
        if not file:
            return self._json(404, {"error": "not found"})
        return self._raw(200, file.get("content", "").encode("utf-8"), "text/plain; charset=utf-8")

    def _file_obj(self, file: dict) -> dict:
        return {"id": file["id"], "name": file["name"], "type": "file", "etag": self._etag(file),
                "parent": {"id": file.get("parent")}, "size": len(file.get("content", "").encode("utf-8"))}

    def _update_file(self, file_id: str, payload, if_match: str | None = None):
        file = self._file(file_id)
        if not file:
            return self._json(404, {"error": "not found"})
        if not isinstance(payload, dict):
            return self._json(400, {"error": "body must be a JSON object"})
        new_name = payload.get("name")
        new_parent = payload.get("parent")
        parent_id = new_parent.get("id") if isinstance(new_parent, dict) else new_parent
        is_move = "parent" in payload and isinstance(parent_id, str) and parent_id != file.get("parent")
        # Box documents that If-Match cannot be used to prevent a file move: a PUT
        # that changes the parent is applied to the latest item and the precondition
        # is ignored.  A metadata update without a parent change (rename) honours it.
        if if_match is not None and not is_move and str(if_match) != self._etag(file):
            return self._json(412, {"error": {"code": "precondition_failed",
                                         "message": "If-Match %s does not match the current etag %s"
                                                    % (if_match, self._etag(file))}})
        if new_name is not None:
            if not isinstance(new_name, str) or not _ITEM_NAME.match(new_name) or new_name in (".", ".."):
                return self._json(400, {"error": "invalid item name"})
            clash = [f for f in self.account.get("files", [])
                     if f["id"] != file_id and f["parent"] == file["parent"] and f["name"] == new_name]
            if clash:
                return self._json(409, {"error": "item_name_in_use"})
            file["name"] = new_name
        if new_parent is not None:
            if not isinstance(parent_id, str) or (parent_id != "0" and not self._folder(parent_id)):
                return self._json(400, {"error": "parent folder not found"})
            file["parent"] = parent_id
        file["revision"] = int(file.get("revision", 1)) + 1
        return self._json(200, self._file_obj(file))

    def _create_folder(self, payload):
        if not isinstance(payload, dict):
            return self._json(400, {"error": "body must be a JSON object"})
        name = payload.get("name")
        parent = payload.get("parent")
        parent_id = parent.get("id") if isinstance(parent, dict) else parent
        if not isinstance(name, str) or not _ITEM_NAME.match(name) or name in (".", ".."):
            return self._json(400, {"error": "invalid folder name"})
        if not isinstance(parent_id, str) or (parent_id != "0" and not self._folder(parent_id)):
            return self._json(400, {"error": "parent folder not found"})
        _, files = self._folder_children(parent_id)
        existing = self._folder_children(parent_id)[0]
        if any(f["name"] == name for f in existing) or any(f["name"] == name for f in files):
            return self._json(409, {"error": "item_name_in_use"})
        folder = {"id": "fld_new_%d" % self._next_folder, "name": name, "parent": parent_id}
        self._next_folder += 1
        self.account.setdefault("folders", []).append(folder)
        return self._json(201, {"id": folder["id"], "name": folder["name"], "type": "folder",
                                "parent": {"id": parent_id}})

    def _upload_file(self, payload):
        if not isinstance(payload, dict):
            return self._json(400, {"error": "body must be a JSON object"})
        name = payload.get("name")
        parent = payload.get("parent")
        parent_id = parent.get("id") if isinstance(parent, dict) else parent
        content = payload.get("content", "")
        if not isinstance(name, str) or not _ITEM_NAME.match(name) or name in (".", ".."):
            return self._json(400, {"error": "invalid item name"})
        if not isinstance(parent_id, str) or (parent_id != "0" and not self._folder(parent_id)):
            return self._json(400, {"error": "parent folder not found"})
        if not isinstance(content, str):
            return self._json(400, {"error": "content must be text in the offline simulator"})
        folders, files = self._folder_children(parent_id)
        if any(f["name"] == name for f in folders) or any(f["name"] == name for f in files):
            return self._json(409, {"error": "item_name_in_use"})
        created = {"id": "file_new_%d" % self._next_file, "name": name, "parent": parent_id, "content": content}
        self._next_file += 1
        self.account.setdefault("files", []).append(created)
        return self._json(201, self._file_obj(created))

    # -------------------------------------------------------------- transport
    def transport(self, sprite_name: str = "hohohold", labels: tuple[str, ...] = ("hohohold",)):
        """Return a transport callable that GatewayClient can use."""
        base = self.base_url

        def _send(method: str, url: str, headers: dict, body: bytes | None, timeout: float):
            for key in headers or {}:
                if key.lower() == "authorization":
                    status, hdrs, payload = self._json(
                        400, {"error": "a Sprite must not send Authorization; the gateway attaches the credential"})
                    self.calls.append({"seq": len(self.calls) + 1, "sprite": sprite_name, "method": method,
                                       "path": "(rejected before routing)", "query": "", "status": status,
                                       "request_bytes": len(body or b""), "response_bytes": len(payload),
                                       "write": method.upper() != "GET"})
                    return status, hdrs, payload
            if not isinstance(url, str) or not url.startswith(base):
                status, hdrs, payload = self._json(404, {"error": "gateway URL mismatch for this connection"})
                return status, hdrs, payload
            rel = url[len(base):] or "/"
            return self.handle(sprite_name, method, rel, body, labels=labels, headers=headers)

        return _send
