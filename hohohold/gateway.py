"""Client for the Fly.io Sprites connector gateway.

A connector holds the provider credential inside the Fly.io organization and
attaches it to requests that come from an authorized Sprite.  The Sprite only
needs the connector's gateway base URL.  This client therefore:

* never accepts or stores a provider credential;
* refuses to send an ``Authorization`` header;
* discovers the gateway URL from ``sprite-env connectors find <provider>``
  inside a Sprite (or loads a saved descriptor in offline mode);
* accepts only gateway URLs on the documented Sprites hosts unless offline
  mode is explicitly requested;
* bounds every response read: the default transport reads at most
  ``max_response_bytes + 1`` bytes, so an oversized body is cut off and refused
  (``RESPONSE_TOO_LARGE``) instead of being buffered in full; provider error
  bodies have their own smaller cap (``ERROR_BODY_MAX_BYTES``).
"""

from __future__ import annotations

import http.client
import json
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from .util import sha256_hex

SPRITES2_HOST = "sprite.internal"
SPRITES1_HOST = "api.sprites.dev"
DEFAULT_MAX_RESPONSE_BYTES = 64 * 1024 * 1024
ERROR_BODY_MAX_BYTES = 64 * 1024


class ConnectorError(RuntimeError):
    """The connector is missing, restricted, or misconfigured."""


class GatewayNetworkError(RuntimeError):
    """The request never got an HTTP response."""


class GatewayHTTPError(RuntimeError):
    def __init__(self, status: int, code: str, message: str, method: str, path: str):
        self.status = status
        self.code = code
        self.message = message
        self.method = method
        self.path = path
        super().__init__("%s %s -> %s %s: %s" % (method, path, status, code, message))


@dataclass(frozen=True)
class GatewayResponse:
    status: int
    headers: dict
    body: bytes
    method: str
    path: str

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.text())


def build_gateway_url(base_url: str, path: str) -> str:
    """Join a connector gateway base URL and a provider path."""
    if not isinstance(base_url, str) or not base_url.strip():
        raise ConnectorError("gateway base URL is empty")
    if not isinstance(path, str) or not path.startswith("/"):
        raise ConnectorError("gateway path must start with /")
    if "#" in path:
        raise ConnectorError("gateway path must not contain a fragment")
    if any(ord(c) < 32 for c in path) or "\\" in path:
        raise ConnectorError("gateway path contains invalid characters")
    return base_url.rstrip("/") + path


def _connection_id_from_url(base_url: str) -> str:
    parsed = urllib.parse.urlsplit(base_url)
    parts = [p for p in parsed.path.split("/") if p]
    # /v1/gateway/<provider>/<connection_id>
    if len(parts) >= 4 and parts[0] == "v1" and parts[1] == "gateway":
        return parts[3]
    return ""


@dataclass(frozen=True)
class ConnectorDescriptor:
    provider: str
    connection_id: str
    gateway_base_url: str
    match: str = "connected"
    usage_snippet: str = ""
    source: str = ""

    def validate_origin(self, allow_offline: bool = False) -> None:
        parsed = urllib.parse.urlsplit(self.gateway_base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ConnectorError("gateway base URL is not a valid http(s) URL")
        if parsed.username or parsed.password:
            raise ConnectorError("gateway base URL must not carry credentials")
        if parsed.query or parsed.fragment:
            raise ConnectorError("gateway base URL must not carry a query or fragment")
        host = parsed.hostname.lower()
        path_ok = parsed.path.startswith("/v1/gateway/")
        if host == SPRITES2_HOST and parsed.scheme == "http" and path_ok:
            return
        if host == SPRITES1_HOST and parsed.scheme == "https" and path_ok:
            return
        if allow_offline:
            return
        raise ConnectorError(
            "unexpected gateway host %r (expected %s or %s); use --offline only with a saved descriptor"
            % (host, SPRITES2_HOST, SPRITES1_HOST)
        )

    def to_dict(self) -> dict:
        return {
            "provider": self.provider,
            "connection_id": self.connection_id,
            "gateway_base_url": self.gateway_base_url,
            "match": self.match,
            "usage_snippet": self.usage_snippet,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, payload: dict) -> "ConnectorDescriptor":
        if not isinstance(payload, dict):
            raise ConnectorError("descriptor must be a JSON object")
        base = payload.get("gateway_base_url")
        if not isinstance(base, str) or not base:
            raise ConnectorError("descriptor is missing gateway_base_url")
        provider = payload.get("provider") or "box"
        if not isinstance(provider, str) or not provider:
            raise ConnectorError("descriptor provider is invalid")
        connection_id = payload.get("connection_id") or _connection_id_from_url(base)
        return cls(
            provider=provider,
            connection_id=connection_id,
            gateway_base_url=base,
            match=payload.get("match", "connected"),
            usage_snippet=payload.get("usage_snippet", ""),
            source=payload.get("source", ""),
        )


def descriptor_from_find_json(payload: dict, provider: str) -> ConnectorDescriptor:
    """Parse the JSON printed by ``sprite-env connectors find <provider>``."""
    if not isinstance(payload, dict):
        raise ConnectorError("connectors find did not return a JSON object")
    match = payload.get("match")
    connector = payload.get("connector") or {}
    if match == "connected":
        base = connector.get("gateway_base_url")
        if not isinstance(base, str) or not base:
            raise ConnectorError("connected connector has no gateway_base_url")
        cid = connector.get("connection_id") or connector.get("id") or _connection_id_from_url(base)
        prov = connector.get("provider") or provider
        return ConnectorDescriptor(
            provider=prov,
            connection_id=cid,
            gateway_base_url=base,
            match="connected",
            usage_snippet=connector.get("usage_snippet", "") or "",
            source="sprite-env connectors find %s" % provider,
        )
    if match == "restricted":
        reason = connector.get("access_reason") or "the connector policy denies this Sprite"
        manage = connector.get("manage_url") or ""
        raise ConnectorError(("connector is restricted: %s %s" % (reason, manage)).strip())
    if match == "available":
        step = payload.get("next_step") or "set the connector up in the Fly.io dashboard"
        raise ConnectorError("connector is available but not connected: %s" % step)
    if match == "unsupported":
        raise ConnectorError("connector match is unsupported")
    raise ConnectorError("no connector matched provider %r (match=%r)" % (provider, match))


def discover_connector(provider: str = "box", run=subprocess.run) -> ConnectorDescriptor:
    """Ask the Sprite's own environment which connector it may use."""
    try:
        proc = run(
            ["sprite-env", "connectors", "find", provider],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except FileNotFoundError:
        raise ConnectorError(
            "sprite-env was not found; this command must run inside a Fly.io Sprite (or pass --descriptor for a saved file)"
        ) from None
    except subprocess.TimeoutExpired:
        raise ConnectorError("sprite-env connectors find timed out") from None
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:200]
        raise ConnectorError("sprite-env connectors find failed: %s" % detail)
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise ConnectorError("sprite-env connectors find did not print JSON") from None
    desc = descriptor_from_find_json(payload, provider)
    desc.validate_origin(allow_offline=False)
    return desc


def load_descriptor_file(path: str, *, allow_offline: bool = False) -> ConnectorDescriptor:
    """Load a saved descriptor (the JSON from connectors find, or a flat file)."""
    with open(path, "r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if isinstance(payload, dict) and "connector" in payload and "match" in payload:
        desc = descriptor_from_find_json(payload, payload.get("provider") or "box")
    else:
        desc = ConnectorDescriptor.from_dict(payload)
    desc.validate_origin(allow_offline=allow_offline)
    return desc


def _default_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float,
                       max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
                       error_max_bytes: int = ERROR_BODY_MAX_BYTES):
    """urllib transport with bounded reads.

    A successful response reads at most ``max_response_bytes + 1`` bytes; if that
    extra byte exists the client sees a body over the limit and raises
    ``RESPONSE_TOO_LARGE`` without ever reading the rest.  An HTTP error body is
    read up to a smaller independent cap and truncated there; its first bytes are
    still enough to map the status and the error code.
    """
    max_response_bytes = max(0, int(max_response_bytes))
    error_cap = max(0, min(int(error_max_bytes), max_response_bytes))
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read(max_response_bytes + 1)
            return response.status, dict(response.headers.items()), payload
    except urllib.error.HTTPError as exc:
        try:
            payload = exc.read(error_cap + 1)[:error_cap]
        except Exception:  # pragma: no cover - defensive
            payload = b""
        return exc.code, dict(exc.headers.items()) if exc.headers else {}, payload
    except urllib.error.URLError as exc:
        raise GatewayNetworkError("could not reach the connector gateway: %s" % exc.reason) from None
    except TimeoutError:
        raise GatewayNetworkError("the connector gateway timed out") from None
    except (OSError, http.client.HTTPException) as exc:
        # A connection dropped after the request was sent: the write may or may not
        # have reached the provider.  Surface it as an unknown outcome, not a success.
        raise GatewayNetworkError("the connection to the connector gateway was lost: %s" % exc) from None


def _error_from_response(method: str, path: str, status: int, body: bytes) -> GatewayHTTPError:
    text = body.decode("utf-8", errors="replace")
    message = ""
    code = "HTTP_%d" % status
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        payload = None
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            message = str(err.get("message") or err.get("code") or "")
            if err.get("code"):
                code = str(err["code"])
        elif isinstance(err, str):
            message = err
        if payload.get("code"):
            code = str(payload["code"])
    if not message:
        message = text.strip()[:200] or "request failed"
    low = (message + " " + text).lower()
    if status == 403 and "denies all sprites" in low:
        code = "POLICY_DENIED"
    elif status == 403 and "endpoint not allowed" in low:
        code = "ENDPOINT_NOT_ALLOWED"
    elif status == 401:
        code = "GATEWAY_UNAUTHORIZED"
    elif status == 404:
        code = "NOT_FOUND"
    return GatewayHTTPError(status, code, message, method, path)


class GatewayClient:
    """Calls a Sprites connector gateway without ever holding the key."""

    def __init__(self, descriptor: ConnectorDescriptor, *, transport=None, timeout: float = 30.0,
                 max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES, allow_offline: bool = False):
        descriptor.validate_origin(allow_offline=allow_offline)
        self.descriptor = descriptor
        if transport is None:
            def bounded_transport(method, url, headers, body, timeout):
                return _default_transport(method, url, headers, body, timeout,
                                          max_response_bytes=max_response_bytes)
            transport = bounded_transport
        self._transport = transport
        self.timeout = timeout
        self.max_response_bytes = max_response_bytes

    def url_for(self, path: str) -> str:
        return build_gateway_url(self.descriptor.gateway_base_url, path)

    def call(self, method: str, path: str, *, json_body=None, raw_body=None,
             content_type: str | None = None, extra_headers: dict | None = None) -> GatewayResponse:
        if not isinstance(method, str) or not method:
            raise ConnectorError("method is required")
        method = method.upper()
        if json_body is not None and raw_body is not None:
            raise ConnectorError("pass json_body or raw_body, not both")
        headers = {"Accept": "application/json", "User-Agent": "hohohold"}
        for key, value in (extra_headers or {}).items():
            if not isinstance(key, str) or not isinstance(value, str) or not key or not value:
                raise ConnectorError("extra headers must be non-empty strings")
            if any(ord(c) < 32 for c in key + value) or "\n" in key or "\n" in value:
                raise ConnectorError("extra header contains invalid characters")
            low = key.lower()
            if low == "authorization" or low in ("host", "cookie", "content-length", "content-type"):
                raise ConnectorError("header %r cannot be set by the Sprite" % key)
            headers[key] = value
        body: bytes | None = None
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False, sort_keys=True).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif raw_body is not None:
            body = raw_body if isinstance(raw_body, (bytes, bytearray)) else str(raw_body).encode("utf-8")
            headers["Content-Type"] = content_type or "application/octet-stream"
        for key in headers:
            if key.lower() == "authorization":
                raise ConnectorError("the gateway attaches credentials; a Sprite must never send Authorization")
        url = self.url_for(path)
        status, resp_headers, resp_body = self._transport(method, url, headers, body, self.timeout)
        if len(resp_body) > self.max_response_bytes:
            raise GatewayHTTPError(413, "RESPONSE_TOO_LARGE", "gateway response exceeded the client limit", method, path)
        if not (200 <= status < 300):
            raise _error_from_response(method, path, status, resp_body)
        return GatewayResponse(status=status, headers=dict(resp_headers or {}), body=resp_body, method=method, path=path)
