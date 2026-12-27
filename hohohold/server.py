"""Read-only dashboard server (standard library only).

Serves the Nice List page at ``/``, a JSON summary at ``/api/summary``, a
plain-text receipt verdict at ``/verify`` and ``/healthz``.  Only GET and HEAD
are accepted: approvals never travel over the public URL — a person says yes
inside the Sprite shell with ``python3 -m hohohold approve``.

Two views of ``/``:

* **full** (default on a loopback bind host: ``127.0.0.1``, ``localhost``, ``::1``) —
  the Nice List page written by the run, with file names, ids, excerpts and the
  gateway ledger.  Treat it as the owner's private page.
* **public** (automatic when the server listens on any other host, e.g.
  ``0.0.0.0`` inside a Sprite service) — **synthetic fixture only by default**:
  the minimal summary page (counts and the receipt verdict) is published when the
  state directory is the synthetic demo fixture (``delivery.json`` has
  ``synthetic_fixture: true``).  A **real inbox state** is withheld — the public
  page carries no counts, no verdict and no receipt id, and ``/verify`` and
  ``/api/summary`` answer 403 ``REAL_STATE_WITHHELD`` — unless the operator opts
  in with ``--publish-real-summary``.  Even when published, the page carries no
  file names, folder ids, excerpts, connector id or gateway URL, and says whether
  the state is the synthetic demo fixture or a real inbox state.

An explicit full page on a **non-loopback** host (``public=False`` / ``--full-page``)
starts only when the state directory is positively verified as the synthetic fixture
at that moment (``delivery.json`` exists, parses, and has ``synthetic_fixture: true``);
missing, malformed or false state is treated as real state and the server refuses to
start.  The check is repeated per request, so a state that turns real later is
withheld with 403 ``REAL_STATE_WITHHELD`` instead of served.  Loopback full-page use
is never restricted.

Counts and the verdict are themselves metadata (how busy the inbox is, when it was
last run), so the default for a public URL is the synthetic fixture only.

The choice of view is fixed once, from the **bind host** passed to ``make_server``
and never from anything in a request.  Headers such as ``X-Forwarded-For``,
``Forwarded``, ``X-Real-IP``, ``Host`` or ``X-Forwarded-Host`` are not read, so a
request through the Fly proxy cannot promote itself to the full page by claiming
to come from loopback.  Every response carries ``Cache-Control: no-store``.
"""

from __future__ import annotations

import html
import json
import os
import socketserver
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .receipt import DEFAULT_DEMO_SEAL_KEY, seal_key_id, verify_document

# A live state directory uses receipt.json / report.html; the offline demo writes
# the same artifacts as nice_list_receipt.json / nice_list_report.html.  Both names
# are served so `serve --state-dir examples` and the public demo directory work.
RECEIPT_NAMES = ("receipt.json", "nice_list_receipt.json")
REPORT_NAMES = ("report.html", "nice_list_report.html")

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


class DashboardConfigError(ValueError):
    """The dashboard was asked to start in a mode that could publish real state."""


class _DashboardHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer without the reverse-DNS lookup at bind time.

    ``HTTPServer.server_bind`` fills ``server_name`` with ``socket.getfqdn(host)``,
    which can block for seconds on a host with slow or absent DNS.  The dashboard
    never uses ``server_name``, so the bind host is kept as is.
    """

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port


_EMPTY_PAGE = (
    "<!doctype html><meta charset=\"utf-8\"><title>Ho-Ho-Hold</title>"
    "<body style=\"font-family:sans-serif;padding:32px\"><h1>Ho-Ho-Hold</h1>"
    "<p>No Morning Delivery yet. Inside the Sprite run <code>python3 -m hohohold run</code> first.</p>"
)


def is_loopback_host(host: str) -> bool:
    return str(host or "").strip().lower() in LOOPBACK_HOSTS


def _first_existing(state_dir: Path, names: tuple[str, ...]) -> Path | None:
    for name in names:
        path = state_dir / name
        if path.exists():
            return path
    return None


def load_receipt_doc(state_dir: Path) -> dict | None:
    path = _first_existing(Path(state_dir), RECEIPT_NAMES)
    if path is None:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def load_delivery_doc(state_dir: Path) -> dict | None:
    path = Path(state_dir) / "delivery.json"
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def resolve_seal_key(doc: dict, env=None) -> str | None:
    seal = (doc or {}).get("seal") or {}
    key = (env if env is not None else os.environ).get("HOHOHOLD_SEAL_KEY")
    if key:
        return key
    if seal.get("key_id") == seal_key_id(DEFAULT_DEMO_SEAL_KEY):
        return DEFAULT_DEMO_SEAL_KEY
    return None


def _e(value) -> str:
    return html.escape(str(value), quote=True)


_PUBLIC_CSS = (
    "*{box-sizing:border-box}"
    "body{margin:0;background:#fbf7ee;color:#181b22;font:15px/1.5 -apple-system,BlinkMacSystemFont,"
    "\"Segoe UI\",Roboto,Helvetica,Arial,sans-serif}"
    ".knit{background:repeating-linear-gradient(135deg,#b3261e 0 14px,#f6efe0 14px 28px,#176b3a 28px 42px,"
    "#f6efe0 42px 56px);padding:6px}"
    ".in{background:#fffdf8;border-radius:14px;padding:20px 24px;border:2px solid #1a1a1a;max-width:920px;margin:0 auto}"
    "h1{margin:6px 0 2px;font-size:34px}.sub{margin:0 0 10px;color:#5d6472}"
    ".banner{margin:10px 0;padding:9px 12px;border-radius:10px;font-weight:700;border:1px solid}"
    ".banner.syn{background:#eef8f1;border-color:#176b3a;color:#176b3a}"
    ".banner.real{background:#fdeeec;border-color:#b3261e;color:#b3261e}"
    ".badges{display:flex;flex-wrap:wrap;gap:8px;margin-top:8px}"
    ".badge{display:inline-block;border:1px solid #e4ddcf;background:#fff;border-radius:999px;padding:4px 11px;"
    "font-size:12px;font-weight:600}"
    ".badge.ok{border-color:#176b3a;color:#176b3a;background:#eef8f1}"
    ".badge.warn{border-color:#b3261e;color:#b3261e;background:#fdeeec}"
    "main{max-width:960px;margin:0 auto;padding:18px 18px 36px}"
    "h2{font-size:15px;letter-spacing:.06em;text-transform:uppercase;color:#b3261e;margin:22px 0 8px;"
    "border-bottom:2px solid #e4ddcf;padding-bottom:5px}"
    ".cards{width:100%;border-collapse:separate;border-spacing:7px;table-layout:fixed}"
    ".card{background:#fff;border:1px solid #e4ddcf;border-radius:12px;padding:11px 13px;vertical-align:top}"
    ".card .n{font-size:26px;font-weight:800;line-height:1.1}.card .l{font-size:12px;color:#5d6472;margin-top:2px}"
    "a{color:#176b3a}code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12.5px}"
    "footer{margin-top:26px;color:#5d6472;font-size:12.5px;border-top:1px solid #e4ddcf;padding-top:12px}"
)


def render_public_page(state_dir: Path, publish_real_summary: bool = False) -> bytes:
    """Minimal public summary: counts and verdict only, no names, ids or excerpts.

    A real inbox state is withheld (no counts, no verdict) unless
    ``publish_real_summary`` is set; the synthetic demo fixture is published.
    """
    state_dir = Path(state_dir)
    doc = load_receipt_doc(state_dir)
    synthetic = state_is_synthetic(state_dir)
    if not synthetic and not publish_real_summary:
        return _render_withheld_page()
    if synthetic:
        banner = ("SYNTHETIC FIXTURE — fictional files for the public demo; this is not a real Box inbox.")
        banner_cls = "syn"
    else:
        banner = ("REAL INBOX STATE — file names, ids, excerpts and connector details are withheld on this public page.")
        banner_cls = "real"
    if doc is None:
        badges = ['<span class="badge">Read-only · GET and HEAD only</span>',
                  '<span class="badge">Receipt: none yet</span>']
        cards_html = "<p>No Morning Delivery yet. Inside the Sprite run <code>python3 -m hohohold run</code> first.</p>"
        verdict_line = "No receipt yet."
    else:
        key = resolve_seal_key(doc)
        result = verify_document(doc, seal_key=key, require_seal=key is not None)
        receipt_text = ("Receipt: VALID · %d entries" % result.entry_count) if result.ok else "Receipt: CHECK FAILED"
        badges = ['<span class="badge">Read-only · GET and HEAD only</span>',
                  '<span class="badge">Provider key on Sprite: none</span>',
                  '<span class="badge %s">%s</span>' % ("ok" if result.ok else "warn", _e(receipt_text))]
        summary = doc.get("summary") or {}
        read_label = ("files read through the simulated connector" if synthetic
                      else "files read through the connector gateway")
        cards = [
            (summary.get("files_read", 0), read_label),
            (summary.get("injections_flagged", 0), "files quarantined as untrusted"),
            (summary.get("actions_held", 0), "changes held for a person's yes"),
            (summary.get("actions_declined", 0), "declined"),
            (summary.get("writes_executed", 0), "changes applied after a yes"),
            (summary.get("actions_denied", 0), "requests from untrusted files denied"),
        ]
        cards_html = "<table class=\"cards\"><tr>" + "".join(
            '<td class="card"><div class="n">%s</div><div class="l">%s</div></td>' % (_e(n), _e(label))
            for n, label in cards) + "</tr></table>"
        verdict_line = ("VALID: %d entries" % result.entry_count) if result.ok else ("INVALID: " + ", ".join(result.codes()))
    page = (
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        "<title>Ho-Ho-Hold — Public summary</title>\n<style>%s</style>\n</head>\n<body>\n"
        "<header class=\"knit\"><div class=\"in\">\n"
        "  <h1>Ho-Ho-Hold</h1>\n"
        "  <p class=\"sub\">A Box inbox agent designed to run on a Fly.io Sprite — it holds every supported state-changing action until you say yes.</p>\n"
        "  <div class=\"banner %s\">%s</div>\n"
        "  <div class=\"badges\">%s</div>\n"
        "</div></header>\n<main>\n"
        "  <h2>Summary — counts only</h2>\n  %s\n"
        "  <h2>Verdict</h2>\n  <p><code>%s</code></p>\n"
        "  <p>Machine-readable: <a href=\"/verify\">/verify</a> (plain-text verdict) · "
        "<a href=\"/api/summary\">/api/summary</a> (JSON counters) · <a href=\"/healthz\">/healthz</a></p>\n"
        "  <footer>This public page is read-only (GET and HEAD only; there is no approve endpoint). "
        "Approvals happen in the Sprite shell. File names, folder and file ids, quarantine excerpts, "
        "the connector id and the gateway URL are not published here.</footer>\n"
        "</main>\n</body>\n</html>\n"
        % (_PUBLIC_CSS, banner_cls, _e(banner), " ".join(badges), cards_html, _e(verdict_line))
    )
    return page.encode("utf-8")


def _render_withheld_page() -> bytes:
    """Public host, real inbox state, no opt-in: publish nothing about the inbox."""
    page = (
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        "<title>Ho-Ho-Hold — Public summary withheld</title>\n<style>%s</style>\n</head>\n<body>\n"
        "<header class=\"knit\"><div class=\"in\">\n"
        "  <h1>Ho-Ho-Hold</h1>\n"
        "  <p class=\"sub\">A Box inbox agent designed to run on a Fly.io Sprite — it holds every supported "
        "state-changing action until you say yes.</p>\n"
        "  <div class=\"banner real\">REAL INBOX STATE — summary withheld on this public URL.</div>\n"
        "  <div class=\"badges\"><span class=\"badge\">Read-only · GET and HEAD only</span>"
        "<span class=\"badge\">Provider key on Sprite: none</span>"
        "<span class=\"badge\">Public summary: withheld</span></div>\n"
        "</div></header>\n<main>\n"
        "  <h2>Nothing is published</h2>\n"
        "  <p>This deployment serves the synthetic demo fixture only. The state in this directory is a real "
        "inbox state, so its counts, receipt verdict and receipt id are not shown here: even counters reveal "
        "how much mail there is and when it was last read.</p>\n"
        "  <p>To view a real state, open the dashboard on loopback inside the Sprite shell "
        "(<code>python3 -m hohohold serve --host 127.0.0.1 --state-dir ~/.hohohold</code>), or point this "
        "service at the synthetic demo directory (<code>python3 -m hohohold demo --out-dir ~/.hohohold-demo</code>). "
        "An owner who deliberately wants to publish real-state counts can start the service with "
        "<code>--publish-real-summary</code> and put access control in front of it.</p>\n"
        "  <footer>This page is read-only (GET and HEAD only; there is no approve endpoint). "
        "Approvals happen in the Sprite shell.</footer>\n"
        "</main>\n</body>\n</html>\n"
        % (_PUBLIC_CSS,)
    )
    return page.encode("utf-8")


def state_is_synthetic(state_dir: Path) -> bool:
    """True only when delivery.json exists, parses, and sets synthetic_fixture to true.

    Fail-closed: a missing, malformed or non-dict delivery.json, a missing flag, or
    any value other than the JSON boolean ``true`` is real state.
    """
    doc = load_delivery_doc(Path(state_dir))
    return isinstance(doc, dict) and doc.get("synthetic_fixture") is True


def make_handler(state_dir: Path, public: bool = False, publish_real_summary: bool = False,
                 require_synthetic_full_page: bool = False):
    state_dir = Path(state_dir)

    class Handler(BaseHTTPRequestHandler):
        server_version = "HoHoHold"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # quiet by default
            return

        def _withheld(self) -> bool:
            """True when this host must not publish the state.

            A public host withholds a real state unless real-state summary was opted
            in to.  A public host serving the full page was verified synthetic at
            startup and withholds everything if the state stops being synthetic.
            """
            if state_is_synthetic(state_dir):
                return False
            if public:
                return not publish_real_summary
            return bool(require_synthetic_full_page)

        def _send(self, status: int, body: bytes, ctype: str, send_body: bool = True) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")
            self.end_headers()
            if send_body:
                self.wfile.write(body)

        def _route(self, send_body: bool = True) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/healthz":
                return self._send(200, b"ok\n", "text/plain; charset=utf-8", send_body)
            if path in ("/", "/index.html"):
                if public:
                    return self._send(200, render_public_page(state_dir, publish_real_summary),
                                      "text/html; charset=utf-8", send_body)
                if require_synthetic_full_page and not state_is_synthetic(state_dir):
                    return self._send(403, b"REAL_STATE_WITHHELD: the full page on a public host is served only "
                                            b"for the synthetic fixture\n", "text/plain; charset=utf-8", send_body)
                report = _first_existing(state_dir, REPORT_NAMES)
                if report is not None:
                    return self._send(200, report.read_bytes(), "text/html; charset=utf-8", send_body)
                return self._send(200, _EMPTY_PAGE.encode("utf-8"), "text/html; charset=utf-8", send_body)
            if path == "/verify":
                if self._withheld():
                    return self._send(403, b"REAL_STATE_WITHHELD: this public host publishes the synthetic "
                                            b"fixture only\n", "text/plain; charset=utf-8", send_body)
                doc = load_receipt_doc(state_dir)
                if doc is None:
                    return self._send(404, b"NO_RECEIPT\n", "text/plain; charset=utf-8", send_body)
                key = resolve_seal_key(doc)
                result = verify_document(doc, seal_key=key, require_seal=key is not None)
                text = ("VALID %d entries\n" % result.entry_count) if result.ok else ("INVALID " + ",".join(result.codes()) + "\n")
                return self._send(200 if result.ok else 500, text.encode("utf-8"), "text/plain; charset=utf-8", send_body)
            if path == "/api/summary":
                if self._withheld():
                    payload = {"published": False, "error": "REAL_STATE_WITHHELD: this public host publishes "
                                                              "the synthetic fixture only (start with "
                                                              "--publish-real-summary to opt in)"}
                    body = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
                    return self._send(403, body, "application/json; charset=utf-8", send_body)
                doc = load_receipt_doc(state_dir)
                if doc is None:
                    payload = {"ok": False, "error": "no receipt yet"}
                else:
                    key = resolve_seal_key(doc)
                    result = verify_document(doc, seal_key=key, require_seal=key is not None)
                    payload = {
                        "ok": result.ok,
                        "receipt_id": doc.get("receipt_id"),
                        "verify": {"ok": result.ok, "problems": result.codes(), "entries": result.entry_count},
                        "summary": doc.get("summary"),
                    }
                body = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
                return self._send(200, body, "application/json; charset=utf-8", send_body)
            return self._send(404, b"not found\n", "text/plain; charset=utf-8", send_body)

        def do_GET(self):
            self._route(True)

        def do_HEAD(self):
            self._route(False)

        def _not_allowed(self):
            self._send(405, b"method not allowed: this dashboard is read-only\n", "text/plain; charset=utf-8")

        do_POST = do_PUT = do_DELETE = do_PATCH = _not_allowed
        do_OPTIONS = do_TRACE = do_CONNECT = _not_allowed

    return Handler


def make_server(state_dir: str | Path, host: str = "127.0.0.1", port: int = 8080,
                public: bool | None = None, publish_real_summary: bool = False) -> ThreadingHTTPServer:
    """Create the dashboard server.

    ``public=None`` picks the safe default: the minimal public page whenever the
    server listens on a non-loopback host (for example ``0.0.0.0``), the full
    Nice List page on loopback.  Pass ``public=False`` explicitly (``--full-page``)
    to serve the full page on a public host: the server refuses to start
    (``DashboardConfigError``) unless the state directory is positively verified as
    the synthetic fixture at this moment (``delivery.json`` exists, parses, and has
    ``synthetic_fixture: true``).  Missing, malformed or false state is real state.
    The check is repeated on each request while such a server runs, so a state that
    later becomes real is withheld (403 ``REAL_STATE_WITHHELD``) instead of served.
    Loopback full-page use is unchanged and never needs the synthetic flag.

    On a public host the published state is the synthetic demo fixture only.  A
    real inbox state is withheld (no counts, no verdict; ``/verify`` and
    ``/api/summary`` answer 403) unless ``publish_real_summary=True`` (the
    ``--publish-real-summary`` opt-in).

    The decision uses only the bind host given here.  It is never derived from a
    request's client address or from headers such as X-Forwarded-For, so a request
    relayed by the Fly proxy cannot obtain the full page by claiming to be local.
    """
    state_dir = Path(state_dir)
    public_mode = (not is_loopback_host(host)) if public is None else bool(public)
    full_page_on_public_host = (not public_mode) and (not is_loopback_host(host))
    if full_page_on_public_host and not state_is_synthetic(state_dir):
        raise DashboardConfigError(
            "refusing to serve the full Nice List page on non-loopback host %r: the state directory is not "
            "verified as the synthetic fixture (delivery.json must exist and set synthetic_fixture to true). "
            "Use a loopback host, omit --full-page, or point --state-dir at the synthetic demo fixture."
            % (host,))
    server = _DashboardHTTPServer((host, port), make_handler(state_dir, public=public_mode,
                                                              publish_real_summary=bool(publish_real_summary),
                                                              require_synthetic_full_page=full_page_on_public_host))
    server.public = public_mode
    server.publish_real_summary = bool(publish_real_summary)
    server.full_page_synthetic_only = full_page_on_public_host
    return server
