"""Thin Box operations on top of the connector gateway client.

Only the handful of operations Ho-Ho-Hold needs are wrapped.  Paths are
relative to the connector's ``gateway_base_url``; the gateway forwards them to
Box with the organization's credential attached (the Sprite never holds it).

Folder listing uses Box marker pagination: ``GET /folders/{id}/items`` is called
with ``usemarker=true`` (and ``limit``) and repeated with each ``marker`` until
``next_marker`` is gone.  :func:`collect_folder_entries` is shared by the guarded
Morning Delivery and :class:`BoxClient`; it refuses a repeated/cyclic marker, a
duplicate item id, a malformed page and a runaway page count, and every page is
one gateway call so the per-response size limit still applies to each page.

A write is either a *rename* (``name`` only) or a *move* (a change of
``parent``).  Box supports conditional ``If-Match`` protection for supported file
metadata updates such as rename, but documents that ``If-Match`` cannot be used
to prevent file moves (Box moves the latest item).  :func:`stale_guard_for_body`
therefore labels a write as ``conditional_if_match`` (rename) or
``none_provider_limit`` (move).
"""

from __future__ import annotations

import urllib.parse

from .gateway import GatewayClient

DEFAULT_LIST_LIMIT = 1000  # Box maximum page size for GET /folders/{id}/items
MAX_LIST_PAGES = 1000      # hard stop against a runaway or cyclic marker

STALE_GUARD_CONDITIONAL_IF_MATCH = "conditional_if_match"
STALE_GUARD_NONE_PROVIDER_LIMIT = "none_provider_limit"


class FolderListingError(ValueError):
    """A folder listing page was malformed or pagination went wrong."""


def _seg(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("identifier is required")
    return urllib.parse.quote(value, safe="")


def items_path(folder_id: str) -> str:
    return "/folders/%s/items" % _seg(folder_id)


def items_page_path(folder_id: str, *, limit: int = DEFAULT_LIST_LIMIT, marker: str | None = None) -> str:
    """One marker-paginated listing request: usemarker=true, limit, optional marker."""
    query = "usemarker=true&limit=%d" % int(limit)
    if marker is not None:
        query += "&marker=" + urllib.parse.quote(str(marker), safe="")
    return items_path(folder_id) + "?" + query


def content_path(file_id: str) -> str:
    return "/files/%s/content" % _seg(file_id)


def file_path(file_id: str) -> str:
    return "/files/%s" % _seg(file_id)


def update_body(name: str | None = None, parent_id: str | None = None) -> dict:
    body: dict = {}
    if name is not None:
        body["name"] = name
    if parent_id is not None:
        body["parent"] = {"id": parent_id}
    return body


def stale_guard_for_body(body, source_folder_id: str | None = None) -> str:
    """The stale-revision guarantee a write with this body has on Box.

    * ``conditional_if_match`` — a rename (no parent change): Box honours
      ``If-Match`` for supported file metadata updates, so a stale source is
      refused with 412 (``STALE_SOURCE_REVISION``).
    * ``none_provider_limit`` — a move (``parent`` changes): Box documents that
      ``If-Match`` does not prevent file moves and moves the latest item, so
      there is no atomic stale-revision guarantee.  The move stays human-approved
      and digest-bound; it is re-read right before it is sent and refused (no PUT)
      if that re-read cannot be completed or the etag changed.
    """
    parent = body.get("parent") if isinstance(body, dict) else None
    parent_id = parent.get("id") if isinstance(parent, dict) else None
    if isinstance(parent_id, str) and parent_id.strip():
        if source_folder_id is None or parent_id != source_folder_id:
            return STALE_GUARD_NONE_PROVIDER_LIMIT
    return STALE_GUARD_CONDITIONAL_IF_MATCH


def action_stale_guard(action: dict) -> str:
    """Derive the stale guard from the action's own body (never from a claim field)."""
    body = action.get("body") if isinstance(action, dict) else None
    context = action.get("context") if isinstance(action, dict) else None
    source = context.get("source_folder_id") if isinstance(context, dict) else None
    return stale_guard_for_body(body, source if isinstance(source, str) else None)


def _page_entries(payload) -> tuple[list[dict], str | None]:
    if not isinstance(payload, dict):
        raise FolderListingError("Box folder listing page is not a JSON object")
    entries = payload.get("entries")
    if not isinstance(entries, list):
        raise FolderListingError("Box folder listing page did not contain an entries list")
    parsed: list[dict] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise FolderListingError("Box folder listing page contained a non-object entry")
        ident = entry.get("id")
        if not isinstance(ident, str) or not ident.strip():
            raise FolderListingError("Box folder listing page contained an entry without an id")
        parsed.append(entry)
    next_marker = payload.get("next_marker")
    if next_marker == "" or next_marker is None:
        next_marker = None
    elif not isinstance(next_marker, str):
        raise FolderListingError("Box folder listing page carried a non-string next_marker")
    return parsed, next_marker


def collect_folder_entries(fetch_page, folder_id: str, *, page_limit: int = DEFAULT_LIST_LIMIT,
                           max_pages: int = MAX_LIST_PAGES) -> list[dict]:
    """Read every marker page of ``GET /folders/{id}/items`` into one entry list.

    ``fetch_page(path)`` performs one gateway call for ``path`` and returns an
    object with ``.json()``; any exception it raises propagates, so a failure on a
    middle page aborts the listing instead of returning a partial folder.

    Defences: a repeated or cyclic ``next_marker`` is refused; a duplicate item id
    inside a page or across pages is refused; a malformed page is refused; the
    loop stops after ``max_pages`` calls.  Each page is a separate gateway call,
    so the client's per-response byte limit applies to every page.
    """
    entries: list[dict] = []
    seen_ids: set[str] = set()
    seen_markers: set[str] = set()
    marker: str | None = None
    for _page in range(1, max_pages + 1):
        path = items_page_path(folder_id, limit=page_limit, marker=marker)
        try:
            payload = fetch_page(path).json()
        except ValueError as exc:  # includes json.JSONDecodeError
            raise FolderListingError("Box folder listing page is not valid JSON: %s" % exc) from None
        page_entries, next_marker = _page_entries(payload)
        for entry in page_entries:
            ident = entry["id"]
            if ident in seen_ids:
                raise FolderListingError("Box folder listing repeated item id %r across pages" % ident)
            seen_ids.add(ident)
            entries.append(entry)
        if next_marker is None:
            return entries
        if next_marker in seen_markers or next_marker == marker:
            raise FolderListingError("Box folder listing repeated a marker (%r); refusing a marker loop" % next_marker)
        seen_markers.add(next_marker)
        marker = next_marker
    raise FolderListingError("Box folder listing exceeded %d pages; refusing to continue" % max_pages)


class BoxClient:
    def __init__(self, gateway: GatewayClient):
        self.gateway = gateway

    def list_folder(self, folder_id: str) -> list[dict]:
        """Every entry in the folder, following Box ``next_marker`` pages."""
        return collect_folder_entries(lambda path: self.gateway.call("GET", path), folder_id)

    def get_file_text(self, file_id: str) -> str:
        return self.gateway.call("GET", content_path(file_id)).text()

    def update_file(self, file_id: str, *, name: str | None = None, parent_id: str | None = None) -> dict:
        body = update_body(name, parent_id)
        if not body:
            raise ValueError("nothing to change")
        return self.gateway.call("PUT", file_path(file_id), json_body=body).json()

    def create_folder(self, name: str, parent_id: str) -> dict:
        body = {"name": name, "parent": {"id": parent_id}}
        return self.gateway.call("POST", "/folders", json_body=body).json()

    def upload_text(self, name: str, parent_id: str, content: str) -> dict:
        body = {"name": name, "parent": {"id": parent_id}, "content": content}
        return self.gateway.call("POST", "/files/content", json_body=body).json()


def find_folder_id(entries: list[dict], name: str) -> str | None:
    wanted = name.strip().lower()
    for entry in entries:
        if entry.get("type") == "folder" and str(entry.get("name", "")).strip().lower() == wanted:
            return entry.get("id")
    return None
