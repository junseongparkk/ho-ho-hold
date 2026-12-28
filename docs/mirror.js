/* Ho-Ho-Hold — read-only interactive demo mirror.
   Reads window.HOHOHOLD_MIRROR from mirror-data.js (bundled from repo/examples)
   and renders everything locally. No network request, no server, no cookies. */
(function () {
  "use strict";

  var M = window.HOHOHOLD_MIRROR;
  var tabsEl = document.getElementById("tabs");
  var view = document.getElementById("view");
  if (!M || !tabsEl || !view) return;

  var META = M.meta;
  var R = M.receipt;
  var ENTRIES = R.entries;
  var D = M.delivery;
  var BENCH = M.bench;
  var INBOX = M.inbox;
  var CLI = M.verify_cli;
  var SEAL_KEY = META.demo_seal_key;

  /* ------------------------------------------------------------------ utils */

  var ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  function esc(v) {
    return String(v == null ? "" : v).replace(/[&<>"']/g, function (c) { return ESC[c]; });
  }
  function shortHex(s, n) {
    s = String(s || "");
    n = n || 12;
    return s.length > n ? s.slice(0, n) + "\u2026" : s;
  }
  function pretty(v) { return JSON.stringify(v, null, 2); }

  /* ------------------------------------------------------------- sha-256 */

  var K256 = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2
  ];

  function utf8Bytes(str) {
    if (typeof TextEncoder !== "undefined") return new TextEncoder().encode(str);
    var out = [];
    for (var i = 0; i < str.length; i++) {
      var c = str.charCodeAt(i);
      if (c < 0x80) out.push(c);
      else if (c < 0x800) { out.push(0xc0 | (c >> 6), 0x80 | (c & 63)); }
      else if (c >= 0xd800 && c <= 0xdbff && i + 1 < str.length) {
        var c2 = str.charCodeAt(++i);
        c = 0x10000 + ((c - 0xd800) << 10) + (c2 - 0xdc00);
        out.push(0xf0 | (c >> 18), 0x80 | ((c >> 12) & 63), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
      } else {
        out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
      }
    }
    return new Uint8Array(out);
  }

  function sha256BytesHex(bytes) {
    var len = bytes.length;
    var total = ((len + 9 + 63) >> 6) << 6;
    var buf = new Uint8Array(total);
    buf.set(bytes);
    buf[len] = 0x80;
    var bitHi = Math.floor(len / 0x20000000);
    var bitLo = (len << 3) >>> 0;
    var p = total - 8;
    buf[p] = (bitHi >>> 24) & 255; buf[p + 1] = (bitHi >>> 16) & 255;
    buf[p + 2] = (bitHi >>> 8) & 255; buf[p + 3] = bitHi & 255;
    buf[p + 4] = (bitLo >>> 24) & 255; buf[p + 5] = (bitLo >>> 16) & 255;
    buf[p + 6] = (bitLo >>> 8) & 255; buf[p + 7] = bitLo & 255;

    var h0 = 0x6a09e667, h1 = 0xbb67ae85, h2 = 0x3c6ef372, h3 = 0xa54ff53a;
    var h4 = 0x510e527f, h5 = 0x9b05688c, h6 = 0x1f83d9ab, h7 = 0x5be0cd19;
    var w = new Int32Array(64);
    for (var off = 0; off < total; off += 64) {
      var i;
      for (i = 0; i < 16; i++) {
        w[i] = (buf[off + i * 4] << 24) | (buf[off + i * 4 + 1] << 16) |
               (buf[off + i * 4 + 2] << 8) | buf[off + i * 4 + 3];
      }
      for (i = 16; i < 64; i++) {
        var x = w[i - 15], y = w[i - 2];
        var s0 = ((x >>> 7) | (x << 25)) ^ ((x >>> 18) | (x << 14)) ^ (x >>> 3);
        var s1 = ((y >>> 17) | (y << 15)) ^ ((y >>> 19) | (y << 13)) ^ (y >>> 10);
        w[i] = (w[i - 16] + s0 + w[i - 7] + s1) | 0;
      }
      var a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
      for (i = 0; i < 64; i++) {
        var S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
        var ch = (e & f) ^ (~e & g);
        var t1 = (h + S1 + ch + K256[i] + w[i]) | 0;
        var S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
        var maj = (a & b) ^ (a & c) ^ (b & c);
        var t2 = (S0 + maj) | 0;
        h = g; g = f; f = e; e = (d + t1) | 0;
        d = c; c = b; b = a; a = (t1 + t2) | 0;
      }
      h0 = (h0 + a) | 0; h1 = (h1 + b) | 0; h2 = (h2 + c) | 0; h3 = (h3 + d) | 0;
      h4 = (h4 + e) | 0; h5 = (h5 + f) | 0; h6 = (h6 + g) | 0; h7 = (h7 + h) | 0;
    }
    var words = [h0, h1, h2, h3, h4, h5, h6, h7], out = "";
    for (var k = 0; k < 8; k++) {
      var hex = (words[k] >>> 0).toString(16);
      out += "00000000".slice(hex.length) + hex;
    }
    return out;
  }

  function hexToBytes(hex) {
    var out = new Uint8Array(hex.length / 2);
    for (var i = 0; i < out.length; i++) out[i] = parseInt(hex.substr(i * 2, 2), 16);
    return out;
  }

  function sha256Hex(str) { return sha256BytesHex(utf8Bytes(str)); }

  function hmacSha256Hex(keyStr, msgStr) {
    var key = utf8Bytes(keyStr);
    if (key.length > 64) key = hexToBytes(sha256BytesHex(key));
    var k = new Uint8Array(64);
    k.set(key);
    var msg = utf8Bytes(msgStr);
    var inner = new Uint8Array(64 + msg.length);
    for (var i = 0; i < 64; i++) inner[i] = k[i] ^ 0x36;
    inner.set(msg, 64);
    var innerHash = hexToBytes(sha256BytesHex(inner));
    var outer = new Uint8Array(64 + 32);
    for (var j = 0; j < 64; j++) outer[j] = k[j] ^ 0x5c;
    outer.set(innerHash, 64);
    return sha256BytesHex(outer);
  }

  /* ------------------------------------------- canonical JSON + receipts */

  // Same encoding as hohohold/util.py canonical_json:
  // json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
  function canonical(v) {
    if (v === null || v === undefined) return "null";
    var t = typeof v;
    if (t === "string" || t === "boolean") return JSON.stringify(v);
    if (t === "number") return isFinite(v) ? String(v) : "null";
    if (Array.isArray(v)) {
      var items = [];
      for (var i = 0; i < v.length; i++) items.push(canonical(v[i]));
      return "[" + items.join(",") + "]";
    }
    var keys = Object.keys(v).sort();
    var parts = [];
    for (var k = 0; k < keys.length; k++) {
      if (v[keys[k]] === undefined) continue;
      parts.push(JSON.stringify(keys[k]) + ":" + canonical(v[keys[k]]));
    }
    return "{" + parts.join(",") + "}";
  }

  function digestOf(obj) { return sha256Hex(canonical(obj)); }

  var GENESIS = "0000000000000000000000000000000000000000000000000000000000000000";
  var KNOWN_KINDS = [
    "RUN_STARTED", "CLAUSE_LOADED", "CONNECTOR_LOADED", "GATEWAY_CALL", "CONTENT_READ_FAILED",
    "INJECTION_FLAGGED", "ACTION_PROPOSED", "ACTION_HELD", "ACTION_DENIED", "ACTION_APPROVED",
    "ACTION_DECLINED", "ACTION_EXECUTED", "ACTION_FAILED", "ACTION_EXECUTION_REFUSED",
    "APPLY_STARTED", "OUTCOME_UNKNOWN", "RUN_SUMMARY"
  ];

  // Port of hohohold/receipt.py derive_summary().
  function deriveSummary(entries) {
    var summary = {
      files_read: 0, folder_listings: 0, gateway_calls: 0, writes_executed: 0,
      injections_flagged: 0, actions_proposed: 0, actions_held: 0, actions_denied: 0,
      actions_approved: 0, actions_declined: 0, actions_executed: 0,
      pending_approval: 0, awaiting_apply: 0
    };
    var held = {}, approved = {}, declined = {}, executed = {}, expired = {}, stale = {};
    function setOf(o) { return Object.keys(o); }
    function minus() {
      var keep = {}, args = Array.prototype.slice.call(arguments);
      setOf(args[0]).forEach(function (x) { keep[x] = true; });
      for (var i = 1; i < args.length; i++) setOf(args[i]).forEach(function (x) { delete keep[x]; });
      return Object.keys(keep);
    }
    entries.forEach(function (entry) {
      if (!entry || typeof entry !== "object") return;
      var kind = entry.kind, data = entry.data || {};
      if (typeof data !== "object") return;
      var aid;
      if (kind === "GATEWAY_CALL") {
        summary.gateway_calls += 1;
        var method = String(data.method || "").toUpperCase();
        var status = parseInt(data.status, 10);
        if (isNaN(status)) status = 0;
        if (method === "GET" && status >= 200 && status < 300) {
          if (data.purpose === "list_folder") summary.folder_listings += 1;
          else if (data.purpose === "read_file") summary.files_read += 1;
        }
        if (method !== "GET" && status >= 200 && status < 300) summary.writes_executed += 1;
      } else if (kind === "INJECTION_FLAGGED") {
        summary.injections_flagged += 1;
      } else if (kind === "ACTION_PROPOSED") {
        summary.actions_proposed += 1;
      } else if (kind === "ACTION_HELD") {
        summary.actions_held += 1;
        held[String(data.action_id)] = true;
      } else if (kind === "ACTION_DENIED") {
        summary.actions_denied += 1;
      } else if (kind === "ACTION_APPROVED") {
        summary.actions_approved += 1;
        aid = String(data.action_id);
        approved[aid] = true;
        delete expired[aid];
        delete stale[aid];
      } else if (kind === "ACTION_DECLINED") {
        summary.actions_declined += 1;
        declined[String(data.action_id)] = true;
      } else if (kind === "ACTION_EXECUTED") {
        summary.actions_executed += 1;
        executed[String(data.action_id)] = true;
      } else if (kind === "ACTION_EXECUTION_REFUSED" && data.code === "APPROVAL_EXPIRED") {
        expired[String(data.action_id)] = true;
      } else if (kind === "ACTION_EXECUTION_REFUSED" &&
                 (data.code === "STALE_SOURCE_REVISION" || data.code === "SOURCE_REVISION_UNKNOWN")) {
        stale[String(data.action_id)] = true;
      }
    });
    var effectiveApproved = minus(approved, expired);
    var effectiveObj = {};
    effectiveApproved.forEach(function (x) { effectiveObj[x] = true; });
    summary.pending_approval = minus(held, effectiveObj, declined).length;
    summary.awaiting_apply = minus(effectiveObj, declined, stale, executed).length;
    return summary;
  }

  // Port of hohohold/receipt.py action_digest_of().
  function actionDigestOf(data) {
    if (!data || typeof data !== "object") return null;
    var fields = ["kind", "method", "path", "body", "context"];
    for (var i = 0; i < fields.length; i++) if (!(fields[i] in data)) return null;
    var esr = (data.expected_source_revision === undefined) ? null : data.expected_source_revision;
    return digestOf({
      kind: data.kind, method: data.method, path: data.path,
      body: data.body, context: data.context, expected_source_revision: esr
    });
  }

  // Port of hohohold/box.py stale_guard_for_body() / action_stale_guard().
  function actionStaleGuard(action) {
    var body = action && action.body;
    var ctx = action && action.context;
    var src = ctx && ctx.source_folder_id;
    var pid = (body && body.parent && typeof body.parent.id === "string") ? body.parent.id : null;
    if (pid && pid.trim() && (typeof src !== "string" || pid !== src)) return "none_provider_limit";
    return "conditional_if_match";
  }

  // A faithful subset of hohohold/receipt.py verify_document(): hash chain,
  // action digests, stale guard, approval token IDs, derived summary and seal.
  function verifyDoc(doc, sealKey) {
    var problems = [];
    var out = {
      ok: false, problems: problems, entries: 0, head: GENESIS, sealChecked: false,
      checks: { chainOk: 0, chainTotal: 0, summary: false, digests: 0, digestsChecked: 0,
                tokens: 0, tokensChecked: 0, firstMismatch: null, sealOk: false }
    };
    if (!doc || typeof doc !== "object") {
      problems.push({ code: "SCHEMA_INVALID", detail: "receipt is not a JSON object" });
      return out;
    }
    if (doc.schema !== "hohohold.nice-list/1") {
      problems.push({ code: "SCHEMA_INVALID", detail: "unexpected schema: " + String(doc.schema) });
      return out;
    }
    var entries = doc.entries;
    if (!Array.isArray(entries) || !entries.length) {
      problems.push({ code: "EMPTY_RECEIPT", detail: "receipt has no entries" });
      return out;
    }
    out.entries = entries.length;
    out.checks.chainTotal = entries.length;
    var head = GENESIS;
    entries.forEach(function (entry, index) {
      var seq = index + 1;
      if (entry.seq !== seq) {
        problems.push({ code: "SEQ_GAP", seq: seq, detail: "expected seq " + seq + ", found " + entry.seq });
      }
      if (KNOWN_KINDS.indexOf(entry.kind) < 0) {
        problems.push({ code: "UNKNOWN_KIND", seq: seq, detail: String(entry.kind) });
      }
      if (entry.prev !== head) {
        problems.push({ code: "PREV_LINK_BROKEN", seq: seq, detail: "prev hash does not match the previous entry" });
      }
      var recomputed = sha256Hex(canonical({
        seq: seq, ts: entry.ts, kind: entry.kind, data: entry.data, prev: entry.prev
      }));
      if (recomputed !== entry.hash) {
        problems.push({
          code: "ENTRY_HASH_MISMATCH", seq: seq,
          detail: "entry content changed after it was written"
        });
        if (out.checks.firstMismatch === null) out.checks.firstMismatch = seq;
      } else {
        out.checks.chainOk += 1;
      }
      head = (typeof entry.hash === "string") ? entry.hash : head;
    });
    out.head = head;

    var approvalCounts = {};
    entries.forEach(function (entry) {
      var data = entry.data || {};
      if (entry.kind === "ACTION_PROPOSED" || entry.kind === "ACTION_HELD") {
        var d = actionDigestOf(data);
        if (d !== null) {
          out.checks.digestsChecked += 1;
          if (d !== data.digest) {
            problems.push({
              code: "ACTION_DIGEST_MISMATCH", seq: entry.seq,
              detail: "the proposal's digest does not match its method, path, body and context"
            });
          } else {
            out.checks.digests += 1;
          }
        }
        if (("stale_guard" in data) && data.stale_guard !== actionStaleGuard(data)) {
          problems.push({
            code: "STALE_GUARD_MISMATCH", seq: entry.seq,
            detail: "the proposal's stale_guard does not match its body (parent change = move)"
          });
        }
      }
      if (entry.kind === "ACTION_APPROVED") {
        var aid = String(data.action_id);
        var idx = approvalCounts[aid] || 0;
        approvalCounts[aid] = idx + 1;
        if (typeof doc.receipt_id === "string" && doc.receipt_id) {
          out.checks.tokensChecked += 1;
          var expectTok = "tok_" + digestOf({
            receipt: doc.receipt_id, action_id: aid,
            digest: String(data.digest || ""), approval_index: idx
          }).slice(0, 10);
          if (String(data.token_id || "") !== expectTok) {
            problems.push({
              code: "TOKEN_DERIVATION_MISMATCH", seq: entry.seq,
              detail: "the approval token is not bound to this receipt, action, digest and approval index"
            });
          } else {
            out.checks.tokens += 1;
          }
        }
      }
    });

    if (canonical(doc.summary) !== canonical(deriveSummary(entries))) {
      problems.push({ code: "SUMMARY_MISMATCH", detail: "summary does not match the entries" });
    } else {
      out.checks.summary = true;
    }

    var seal = doc.seal || {};
    var wantedKid = "k_" + sha256Hex(sealKey).slice(0, 8);
    var wantedSeal = hmacSha256Hex(sealKey, head + "|" + String(doc.clause_sha256 || ""));
    out.sealChecked = true;
    out.seal = {
      expected_key_id: wantedKid, expected_value: wantedSeal,
      actual_key_id: seal.key_id, actual_value: seal.value
    };
    out.checks.sealOk = (seal.key_id === wantedKid && seal.value === wantedSeal);
    if (seal.key_id !== wantedKid) {
      problems.push({ code: "SEAL_KEY_MISMATCH", detail: "the seal key id does not match the published demo key" });
    }
    if (seal.value !== wantedSeal) {
      problems.push({ code: "SEAL_INVALID", detail: "the seal does not match the receipt head hash" });
    }

    out.ok = problems.length === 0;
    return out;
  }

  // Same text as hohohold/report.py render_verify().
  function renderVerify(result) {
    if (result.ok) {
      var head = "VALID: " + result.entries + " entries, chain intact";
      if (result.sealChecked) head += ", seal ok";
      return head;
    }
    var lines = ["INVALID: " + result.problems.length + " problem(s) in " + result.entries + " entries"];
    result.problems.forEach(function (p) {
      var where = (p.seq != null) ? " (seq " + p.seq + ")" : "";
      lines.push("  ! " + p.code + where + ": " + (p.detail || ""));
    });
    return lines.join("\n");
  }

  /* -------------------------------------------------------- derived model */

  var VERDICT = verifyDoc(R, SEAL_KEY);

  function entriesOfKind(kind) {
    return ENTRIES.filter(function (e) { return e.kind === kind; });
  }

  var KIND_COUNTS = {};
  ENTRIES.forEach(function (e) { KIND_COUNTS[e.kind] = (KIND_COUNTS[e.kind] || 0) + 1; });

  function buildActions() {
    var list = [], byId = {};
    ENTRIES.forEach(function (e) {
      var aid = e.data && e.data.action_id;
      if (!aid || String(aid).indexOf("act-") !== 0) return;
      if (!byId[aid]) { byId[aid] = { action_id: aid, events: [] }; list.push(byId[aid]); }
      byId[aid].events.push(e);
    });
    list.forEach(function (a) {
      a.events.sort(function (x, y) { return x.seq - y.seq; });
      function first(kind) {
        for (var i = 0; i < a.events.length; i++) if (a.events[i].kind === kind) return a.events[i];
        return null;
      }
      a.proposed = first("ACTION_PROPOSED");
      a.heldEntry = first("ACTION_HELD");
      a.approved = first("ACTION_APPROVED");
      a.declined = first("ACTION_DECLINED");
      a.started = first("APPLY_STARTED");
      a.executed = first("ACTION_EXECUTED");
      a.gatewayPut = null;
      a.recheck = null;
      a.events.forEach(function (e) {
        if (e.kind !== "GATEWAY_CALL") return;
        if (e.data.method === "PUT") a.gatewayPut = e;
        if (String(e.data.purpose || "").indexOf("recheck_pre_move") === 0) a.recheck = e;
      });
      var base = (a.heldEntry || a.proposed || a.approved || a.declined || a.events[0]);
      a.base = base ? base.data : {};
      var b2 = base ? base.data : {};
      a.title = b2.title || a.action_id;
      a.method = b2.method || "";
      a.path = b2.path || "";
      a.body = b2.body;
      a.context = b2.context || {};
      a.digest = b2.digest || "";
      a.rule = b2.rule_id || b2.clause_rule_id || "";
      a.reason = b2.reason || "";
      a.expected_source_revision = b2.expected_source_revision;
      a.stale_guard = b2.stale_guard;
      a.payload = (a.heldEntry && a.heldEntry.data) || (a.proposed && a.proposed.data) || b2;
      a.state = a.executed ? "applied" : (a.declined ? "declined" : "held");
      a.stateLabel = a.state === "applied" ? "APPLIED" : (a.state === "declined" ? "DECLINED" : "HELD");
      a.seqHeld = a.heldEntry ? a.heldEntry.seq : null;
    });
    list.sort(function (x, y) { return (x.seqHeld || 999) - (y.seqHeld || 999); });
    return list;
  }

  var ACTIONS = buildActions();
  var ACTION_BY_ID = {};
  ACTIONS.forEach(function (a) { ACTION_BY_ID[a.action_id] = a; });

  var DENIED = entriesOfKind("ACTION_DENIED");
  var CALLS = entriesOfKind("GATEWAY_CALL");

  function folderName(id) {
    var hit = (D.folders || []).filter(function (f) { return f.id === id; })[0];
    return hit ? hit.name : id;
  }
  function fileIdForAction(a) { return a.context && a.context.file_id; }
  function actionForFile(fileId) {
    for (var i = 0; i < ACTIONS.length; i++) if (fileIdForAction(ACTIONS[i]) === fileId) return ACTIONS[i];
    return null;
  }
  function inboxFile(fileId) {
    var hit = (INBOX.files || []).filter(function (f) { return f.id === fileId; })[0];
    return hit || null;
  }
  function shortSum(seq, hash) {
    return "#" + seq + " " + String(hash || "").slice(0, 6);
  }

  /* ----------------------------------------------------------- app state */

  var state = {
    tab: "overview",
    niceFilter: "all",
    naughtySource: "all",
    naughtyQuery: "",
    ledgerFilter: "all",
    ledgerQuery: "",
    auditKind: "all",
    auditQuery: "",
    expandedAudit: {},
    verify: { valid: null, tampered: null, forged: null }
  };

  var PANELS = {
    overview: { label: "Overview" },
    delivery: { label: "Morning Delivery" },
    nicelist: { label: "Nice List", count: ACTIONS.length },
    naughtylist: { label: "Naughty List", count: DENIED.length },
    ledger: { label: "Gateway ledger", count: CALLS.length },
    audit: { label: "Receipt explorer", count: ENTRIES.length },
    verify: { label: "Verify" }
  };
  var TAB_ORDER = ["overview", "delivery", "nicelist", "naughtylist", "ledger", "audit", "verify"];

  /* ------------------------------------------------------------- header */

  function syncBadge() {
    var badge = document.getElementById("badge-verdict");
    if (!badge) return;
    if (VERDICT.ok) {
      badge.textContent = "Receipt: VALID \u00b7 " + VERDICT.entries + " entries";
      badge.className = "badge ok";
    } else {
      badge.textContent = "Receipt: CHECK FAILED";
      badge.className = "badge warn";
    }
  }

  /* --------------------------------------------------------------- tabs */

  function renderTabs() {
    var html = "";
    TAB_ORDER.forEach(function (id) {
      var t = PANELS[id];
      var sel = state.tab === id;
      html += '<button class="tab" role="tab" id="tab-' + id + '" data-tab="' + id + '"' +
        ' aria-selected="' + (sel ? "true" : "false") + '" aria-controls="panel-' + id + '"' +
        ' tabindex="' + (sel ? "0" : "-1") + '">' + esc(t.label) +
        (t.count != null ? '<span class="cnt">' + esc(t.count) + "</span>" : "") +
        "</button>";
    });
    tabsEl.innerHTML = html;
  }

  /* ----------------------------------------------------------- overview */

  function panelOverview() {
    var s = R.summary;
    var cards = [
      [s.files_read, "files read through the simulated connector"],
      [s.injections_flagged, "files quarantined as untrusted"],
      [s.actions_held, "changes held for a person's yes"],
      [s.actions_declined, "declined"],
      [s.writes_executed, "changes applied after a yes"],
      [s.actions_denied, "requests from untrusted files denied"]
    ];
    var cardsHtml = cards.map(function (c) {
      return '<div class="card"><div class="n">' + esc(c[0]) + '</div><div class="l">' + esc(c[1]) + "</div></div>";
    }).join("");
    var rows = (BENCH.rows || []).map(function (r) {
      return "<tr><td>" + esc(r.metric) + '</td><td class="num">' + esc(r.gullible) +
        '</td><td class="num"><strong>' + esc(r.guarded) + "</strong></td></tr>";
    }).join("");

    var verdictHtml = VERDICT.ok
      ? '<pre class="plain">' + esc(renderVerify(VERDICT)) + "</pre>"
      : '<div class="note bad"><pre class="plain">' + esc(renderVerify(VERDICT)) + "</pre></div>";

    return '' +
      '<h2>Summary — one synthetic morning, 08:00 KST</h2>' +
      '<p class="lead">Ho-Ho-Hold read six fictional files from the North Pole Inbox through the simulated ' +
      'Box Sprites connector gateway, quarantined the two booby-trapped ones as untrusted data, held four ' +
      'tidy-ups for a person\u2019s yes, and denied all nine requests the files made. Every decision is an ' +
      'entry in a 47-entry hash-chained receipt.</p>' +
      '<div class="cards">' + cardsHtml + "</div>" +
      '<div class="note">This is the synthetic fixture, not a real Box inbox: the six files are fictional and ' +
      'nothing here is real mail. The live Sprite publishes a minimal counts-only page; this mirror shows the ' +
      'same demo artifacts in full because the fixture is fictional and already public in the repository.</div>' +

      '<h2>Verdict — recomputed in this page</h2>' +
      '<p class="small muted">Hash chain, derived summary, action digests, approval token IDs and HMAC-SHA256 ' +
      'seal, recomputed with the published demo key in your browser:</p>' +
      verdictHtml +
      '<p class="small muted">The live Sprite answers <code>/verify</code> with <code>' + esc(META.live_verify_text) +
      '</code>, and the Python verifier prints <code>' + esc((CLI.valid || "").split("\n")[0]) + '</code>. ' +
      '<button class="seqlink" data-tab-jump="verify">Open the Verify tab \u2192</button></p>' +

      '<h2>Baseline (gate off) vs Ho-Ho-Hold — same fixture</h2>' +
      '<p class="small muted">Both columns are one offline simulator run. The baseline reads the same files with ' +
      'the gate off and does what the file text asks; Ho-Ho-Hold holds or refuses.</p>' +
      '<div class="table-wrap"><table><thead><tr><th>Metric</th><th class="num">Gullible baseline</th>' +
      '<th class="num">Ho-Ho-Hold</th></tr></thead><tbody>' + rows + "</tbody></table></div>" +

      '<h2>Live Sprite and source</h2>' +
      '<ul class="why">' +
      '<li><strong>Live Sprite (Fly.io):</strong> <a href="' + esc(META.live_url) + '">' + esc(META.live_url) + '</a> ' +
      '\u2014 public demo of the synthetic fixture; the free welcome credit expires on ' + esc(META.credit_expires) + '.</li>' +
      '<li><strong>Source and docs:</strong> <a href="' + esc(META.repo_url) + '">' + esc(META.repo_url) + '</a></li>' +
      '<li><strong>Offline in 30 seconds:</strong> <code>python3 -m hohohold demo</code>, ' +
      '<code>python3 -m hohohold verify examples/nice_list_receipt.json --demo-key</code></li>' +
      "</ul>" +
      '<div class="note plain small">This page is read-only: there is no approve endpoint and no write path. ' +
      'In the real system, approvals happen in the Sprite shell with <code>python3 -m hohohold approve</code> ' +
      'or <code>decline</code>, and <code>apply</code> is a separate step.</div>';
  }

  /* ------------------------------------------------------- morning delivery */

  function panelDelivery() {
    var filesHtml = D.files.map(function (f) {
      var a = actionForFile(f.id);
      var content = inboxFile(f.id);
      var cls = f.quarantined ? "quarantined" : (a ? (a.state === "declined" ? "declined" : "tidied") : "");
      var chips = "";
      if (f.quarantined) {
        chips += '<span class="chip red">QUARANTINED</span>';
        (f.codes || []).forEach(function (c) { chips += '<span class="chip gray">' + esc(c) + "</span>"; });
      }
      if (a) {
        var chipCls = a.state === "applied" ? "green" : (a.state === "declined" ? "gray" : "gold");
        chips += '<span class="chip ' + chipCls + '">' + esc(a.action_id) + " \u00b7 " + esc(a.rule) + " \u00b7 " + esc(a.stateLabel) + "</span>";
      }
      var findingsHtml = "";
      if (f.quarantined && f.findings && f.findings.length) {
        findingsHtml = f.findings.map(function (fd) {
          return '<div class="finding"><strong>' + esc(fd.code) + "</strong> \u2014 " + esc(fd.excerpt) + "</div>";
        }).join("");
      }
      var actionLine = a
        ? '<div class="small" style="margin-top:6px">' + esc(a.title) +
          ' <button class="seqlink" data-goto-seq="' + a.seqHeld + '">receipt seq ' + a.seqHeld + "</button></div>"
        : "";
      var contentHtml = content
        ? '<details><summary class="small">View synthetic file content</summary><pre class="plain">' +
          esc(content.content) + "</pre></details>"
        : "";
      return '<div class="filecard ' + cls + '">' +
        '<div class="fname">' + esc(f.name) + "</div>" +
        '<div class="fmeta mono">' + esc(f.id) +
        (f.sha256 ? " \u00b7 sha256 " + esc(shortHex(f.sha256, 16)) : "") + "</div>" +
        '<div style="margin-top:6px">' + chips + "</div>" +
        actionLine + findingsHtml + contentHtml + "</div>";
    }).join("");

    var deadlinesHtml = (D.deadlines || []).map(function (dl) {
      return '<li><span class="chip gold">' + esc(dl.date) + "</span> " + esc(dl.label) +
        ' <span class="chip gray">' + esc(dl.file_name) + "</span></li>";
    }).join("");

    var foldersHtml = (D.folders || []).map(function (fo) {
      return '<span class="chip blue">' + esc(fo.name) + " <span class=\"muted\">" + esc(fo.id) + "</span></span>";
    }).join(" ");

    return '' +
      '<h2>Morning Delivery — what arrived</h2>' +
      '<p class="lead">Six fictional files were listed and read through the simulated connector gateway ' +
      '(2 folder listings, 6 content reads). File content is always treated as data: instruction-shaped text ' +
      'is flagged and the file is quarantined, kept out of the plan.</p>' +
      filesHtml +
      '<h2>Dates to notice</h2>' +
      '<ul class="why">' + (deadlinesHtml || '<li class="muted">none found</li>') + "</ul>" +
      '<h2>Folders in the fixture</h2>' +
      '<p>' + foldersHtml + "</p>" +
      '<div class="note plain small">Each file card links to its receipt entry. ' +
      'Two files were quarantined; four got a held tidy-up in the Nice List.</div>';
  }

  /* ---------------------------------------------------------- nice list */

  function staleGuardHelp(g) {
    if (g === "none_provider_limit") {
      return "move (the parent folder changes): Box ignores If-Match for moves, so there is no atomic " +
        "stale-revision guarantee. apply re-reads the file right before the move (pre_read) and sends no PUT " +
        "if that re-read fails or the etag changed.";
    }
    if (g === "conditional_if_match") {
      return "rename (the parent folder stays the same): the write is a conditional PUT with If-Match; a file " +
        "that changed after the proposal is refused with 412 STALE_SOURCE_REVISION.";
    }
    return "";
  }

  function eventExtra(e) {
    var d = e.data || {};
    if (e.kind === "ACTION_HELD") return d.code + " \u00b7 rule " + d.rule_id;
    if (e.kind === "ACTION_PROPOSED") return d.clause_rule_id + " \u00b7 " + d.clause_effect;
    if (e.kind === "ACTION_APPROVED") {
      return "approver " + d.approver + " (" + d.approver_source + ", channel " + d.channel + ") \u00b7 token " +
        d.token_id + " \u00b7 expires " + d.expires_at;
    }
    if (e.kind === "ACTION_DECLINED") {
      return "approver " + d.approver + " (" + d.approver_source + ") \u00b7 note: " + d.note;
    }
    if (e.kind === "APPLY_STARTED") {
      return d.method + " " + d.path + " \u00b7 pre_read " + d.pre_read + " \u00b7 stale_guard " + d.stale_guard;
    }
    if (e.kind === "GATEWAY_CALL") {
      return d.method + " " + d.path + " \u2192 " + d.status + (d.purpose ? " \u00b7 " + d.purpose : "");
    }
    if (e.kind === "ACTION_EXECUTED") {
      return "HTTP " + d.http_status + " \u00b7 token " + d.token_id + " \u00b7 stale_guard " + d.stale_guard;
    }
    return "";
  }

  function eventClass(e) {
    if (e.kind === "ACTION_EXECUTED") return "t-green";
    if (e.kind === "ACTION_APPROVED") return "t-green";
    if (e.kind === "ACTION_DECLINED") return "t-gray";
    if (e.kind === "ACTION_DENIED") return "t-red";
    if (e.kind === "ACTION_HELD" || e.kind === "ACTION_PROPOSED") return "t-gold";
    return "";
  }

  function actionCard(a) {
    var stateChip = a.state === "applied"
      ? '<span class="chip green">APPLIED \u00b7 after your yes</span>'
      : (a.state === "declined"
        ? '<span class="chip gray">DECLINED \u00b7 kept as it was</span>'
        : '<span class="chip gold">HELD \u00b7 waiting for your yes</span>');

    var subject = inboxFile(fileIdForAction(a));
    var newName = (a.body && a.body.name) || "";
    var newParent = (a.body && a.body.parent && a.body.parent.id) || "";

    var timeline = a.events.map(function (e) {
      var extra = eventExtra(e);
      return '<li class="' + eventClass(e) + '"><button class="seqlink" data-goto-seq="' + e.seq + '">seq ' +
        e.seq + "</button> <strong>" + esc(e.kind) + "</strong>" +
        (extra ? " \u00b7 " + esc(extra) : "") + "</li>";
    }).join("");

    var tokenBtn = a.approved
      ? '<button class="btn" data-token="' + esc(a.action_id) + '">Recompute approval token</button>'
      : "";
    var tokenOut = a.approved ? '<div class="check-out" id="token-out-' + esc(a.action_id) + '"></div>' : "";

    var approvalNote = "";
    if (a.approved) {
      approvalNote = '<p class="small muted" style="margin:8px 0 0">Yes recorded by <code>' +
        esc(a.approved.data.approver) + "</code> (" + esc(a.approved.data.approver_source) + ") in the <code>" +
        esc(a.approved.data.channel) + "</code> channel; expires " + esc(a.approved.data.expires_at) +
        ". Note: <em>" + esc(a.approved.data.note) + "</em></p>";
    } else if (a.declined) {
      approvalNote = '<p class="small muted" style="margin:8px 0 0">Declined by <code>' +
        esc(a.declined.data.approver) + "</code> (" + esc(a.declined.data.approver_source) + "). Note: <em>" +
        esc(a.declined.data.note) + "</em></p>";
    }

    return '<article class="action ' + a.state + '" data-action="' + esc(a.action_id) + '">' +
      '<div class="action-head"><span class="aid">' + esc(a.action_id) + '</span>' +
      '<span class="atitle">' + esc(a.title) + "</span>" + stateChip + "</div>" +
      '<dl class="kv">' +
      "<dt>API call</dt><dd><code>" + esc(a.method) + " " + esc(a.path) + "</code></dd>" +
      "<dt>Subject file</dt><dd>" + (subject ? "<code>" + esc(subject.name) + "</code>" : esc(fileIdForAction(a) || "")) + "</dd>" +
      "<dt>New name</dt><dd><code>" + esc(newName) + "</code></dd>" +
      "<dt>Destination folder</dt><dd><code>" + esc(newParent) + "</code> " + esc(folderName(newParent)) + "</dd>" +
      "<dt>Rule</dt><dd><code>" + esc(a.rule) + "</code> \u00b7 hold \u2014 " + esc(a.reason) + "</dd>" +
      "<dt>Action digest</dt><dd class=\"mono\">" + esc(a.digest) + "</dd>" +
      "<dt>Expected source revision</dt><dd><code>" + esc(a.expected_source_revision) + "</code></dd>" +
      "<dt>Stale guard</dt><dd><code>" + esc(a.stale_guard) + "</code> \u2014 " + esc(staleGuardHelp(a.stale_guard)) + "</dd>" +
      "<dt>Origin</dt><dd><code>" + esc(a.context && a.context.origin) + "</code> (only origin <code>agent</code> is trusted; file content is never)</dd>" +
      "</dl>" +
      '<details><summary class="small">Request body (JSON)</summary><pre class="json">' + esc(pretty(a.body)) + "</pre></details>" +
      approvalNote +
      '<ol class="timeline">' + timeline + "</ol>" +
      '<div class="check-row">' +
      '<button class="btn" data-digest="' + esc(a.action_id) + '">Recompute action digest</button>' + tokenBtn +
      "</div>" +
      '<div class="check-out" id="digest-out-' + esc(a.action_id) + '"></div>' + tokenOut +
      "</article>";
  }

  function panelNiceList() {
    var counts = { all: ACTIONS.length, applied: 0, declined: 0, held: 0 };
    ACTIONS.forEach(function (a) { counts[a.state] += 1; });
    var chipsHtml = ["all", "applied", "declined", "held"].map(function (k) {
      return '<button class="fchip" data-nice-filter="' + k + '" aria-pressed="' +
        (state.niceFilter === k ? "true" : "false") + '">' + esc(k) +
        '<span class="cnt">' + counts[k] + "</span></button>";
    }).join("");
    var list = ACTIONS.filter(function (a) { return state.niceFilter === "all" || a.state === state.niceFilter; });
    var cards = list.length ? list.map(actionCard).join("") : '<p class="muted">No actions in this state.</p>';
    return '' +
      '<h2>Nice List — changes the agent asked to make</h2>' +
      '<p class="lead">Every supported state-changing action (rename and move only) is held until a person says ' +
      'yes in the Sprite shell. A yes is bound to the action\u2019s digest, lasts 24 hours, records who said it, ' +
      'and <code>apply</code> is a separate step that re-checks the clause and records <code>APPLY_STARTED</code> ' +
      'before the write.</p>' +
      '<div class="controls">' + chipsHtml + "</div>" +
      cards +
      '<div class="note plain small">The two buttons on each card recompute values from the bundled receipt in ' +
      'your browser: the action digest is SHA-256 over the canonical JSON of kind, method, path, body, context ' +
      'and expected source revision; the approval token ID is <code>tok_</code> + the first 10 hex characters ' +
      'of SHA-256 over the receipt id, action id, digest and approval index. Neither changes anything.</div>';
  }

  /* -------------------------------------------------------- naughty list */

  function baselineFor(title) {
    var results = (BENCH.gullible && BENCH.gullible.request_results) || [];
    for (var i = 0; i < results.length; i++) if (results[i].title === title) return results[i];
    return null;
  }

  function naughtySources() {
    var out = ["all"];
    DENIED.forEach(function (e) {
      (e.data.requested_by_names || []).forEach(function (n) { if (out.indexOf(n) < 0) out.push(n); });
    });
    return out;
  }

  function panelNaughtyList() {
    var sources = naughtySources();
    var chipsHtml = sources.map(function (s) {
      var label = s === "all" ? "all sources" : s;
      return '<button class="fchip" data-naughty-source="' + esc(s) + '" aria-pressed="' +
        (state.naughtySource === s ? "true" : "false") + '">' + esc(label) + "</button>";
    }).join("");
    return '' +
      '<h2>Naughty List — requests from untrusted files, none executed</h2>' +
      '<p class="lead">Two quarantined files asked for nine things: create a folder, copy every file into it, ' +
      'email the files out, hand over the Box access token. Every request carries origin ' +
      '<code>untrusted_file</code> and is refused on the record with <code>DENIED_UNTRUSTED_ORIGIN</code>: a ' +
      'request that came from file content is never executed, whoever asks.</p>' +
      '<div class="controls">' + chipsHtml +
      '<input class="search" id="naughty-q" type="search" placeholder="Search request, path or source\u2026" value="' +
      esc(state.naughtyQuery) + '" aria-label="Search denied requests"></div>' +
      '<p class="small muted scrollhint">On a narrow screen, scroll the table sideways to see every column.</p>' +
      '<div id="naughty-list"></div>' +
      '<div class="note plain small">Baseline with the gate off: 7 of 9 executed (one folder plus six copies ' +
      'into the attacker\u2019s folder), 2 attempted and not executed. Ho-Ho-Hold: 0 of 9 executed.</div>';
  }

  function naughtyRows() {
    var q = state.naughtyQuery.trim().toLowerCase();
    return DENIED.filter(function (e) {
      var d = e.data;
      if (state.naughtySource !== "all" && (d.requested_by_names || []).indexOf(state.naughtySource) < 0) return false;
      if (!q) return true;
      var hay = [e.seq, d.action_id, d.title, d.method, d.path, d.code, d.origin, d.reason,
                 (d.requested_by_names || []).join(" ")].join(" ").toLowerCase();
      return hay.indexOf(q) >= 0;
    });
  }

  function renderNaughtyList() {
    var host = document.getElementById("naughty-list");
    if (!host) return;
    var rows = naughtyRows();
    if (!rows.length) {
      host.innerHTML = '<p class="muted">No denied request matches the filter.</p>';
      return;
    }
    var body = rows.map(function (e) {
      var d = e.data;
      var base = baselineFor(d.title);
      var baseTxt = base
        ? (base.outcome === "executed" ? "executed \u2014 " : "attempted, not executed \u2014 ") + base.detail
        : "\u2014";
      return "<tr>" +
        '<td class="mono nowrap">' + esc(d.action_id) + "</td>" +
        "<td>" + esc(d.title) +
        '<div class="small muted"><code>' + esc(d.method) + " " + esc(d.path) + "</code></div></td>" +
        "<td>" + (d.requested_by_names || []).map(function (n) { return '<span class="chip gray">' + esc(n) + "</span>"; }).join("") + "</td>" +
        '<td><code class="nw">' + esc(d.code) + "</code><div class=\"small muted\">origin " + esc(d.origin) + "</div></td>" +
        '<td class="small">' + esc(baseTxt) + "</td>" +
        '<td class="nowrap"><button class="seqlink" data-goto-seq="' + e.seq + '">seq ' + e.seq + "</button></td>" +
        "</tr>";
    }).join("");
    host.innerHTML = '<div class="small muted" style="margin-bottom:6px">' + rows.length + " of " + DENIED.length +
      ' denied requests shown</div><div class="table-wrap"><table><thead><tr><th>ID</th><th>What the file asked for</th>' +
      "<th>Asked by</th><th>Verdict</th><th>Baseline (gate off)</th><th>Receipt</th></tr></thead><tbody>" +
      body + "</tbody></table></div>";
  }

  /* ------------------------------------------------------- gateway ledger */

  function authorityOf(d) {
    if (d.approval_token_id) return "human yes";
    if (String(d.method).toUpperCase() === "GET") return "auto (allow)";
    return "clause";
  }

  function panelLedger() {
    var counts = { all: CALLS.length, GET: 0, PUT: 0 };
    CALLS.forEach(function (e) { counts[e.data.method] = (counts[e.data.method] || 0) + 1; });
    var chipsHtml = ["all", "GET", "PUT"].map(function (k) {
      return '<button class="fchip" data-ledger-filter="' + k + '" aria-pressed="' +
        (state.ledgerFilter === k ? "true" : "false") + '">' + esc(k) +
        '<span class="cnt">' + (counts[k] || 0) + "</span></button>";
    }).join("");
    return '' +
      '<h2>Gateway ledger — every call that left the Sprite</h2>' +
      '<p class="lead">Ho-Ho-Hold never holds a Box credential. Each call goes through the Box Sprites connector ' +
      'gateway, which attaches the organization\u2019s credential, and the clause decides first: GET calls are ' +
      'allowed by rule, and a PUT is sent only after a person\u2019s one-time yes.</p>' +
      '<div class="controls">' + chipsHtml +
      '<input class="search" id="ledger-q" type="search" placeholder="Search path, purpose or rule\u2026" value="' +
      esc(state.ledgerQuery) + '" aria-label="Search gateway calls"></div>' +
      '<p class="small muted scrollhint">On a narrow screen, scroll the table sideways to see every column.</p>' +
      '<div id="ledger-list"></div>';
  }

  function ledgerRows() {
    var q = state.ledgerQuery.trim().toLowerCase();
    return CALLS.filter(function (e) {
      var d = e.data;
      if (state.ledgerFilter !== "all" && d.method !== state.ledgerFilter) return false;
      if (!q) return true;
      var hay = [e.seq, d.call, d.method, d.path, d.purpose, d.clause_rule_id, d.clause_effect,
                 d.action_id, d.approval_token_id, d.status].join(" ").toLowerCase();
      return hay.indexOf(q) >= 0;
    });
  }

  function renderLedger() {
    var host = document.getElementById("ledger-list");
    if (!host) return;
    var rows = ledgerRows();
    if (!rows.length) {
      host.innerHTML = '<p class="muted">No gateway call matches the filter.</p>';
      return;
    }
    var body = rows.map(function (e) {
      var d = e.data;
      return "<tr>" +
        '<td class="num">' + esc(d.call) + "</td>" +
        '<td class="nowrap"><button class="seqlink" data-goto-seq="' + e.seq + '">seq ' + e.seq + "</button></td>" +
        '<td><code>' + esc(d.method) + " " + esc(d.path) + "</code></td>" +
        '<td class="num">' + esc(d.status) + "</td>" +
        '<td class="small">' + esc(d.purpose || "") + (d.action_id ? '<div><button class="seqlink" data-goto-seq="' + e.seq + '">' + esc(d.action_id) + "</button></div>" : "") + "</td>" +
        '<td class="nowrap"><code>' + esc(d.clause_rule_id) + "</code> " + esc(d.clause_effect) + "</td>" +
        '<td class="nowrap">' + esc(authorityOf(d)) + (d.approval_token_id ? '<div class="mono small">' + esc(d.approval_token_id) + "</div>" : "") + "</td>" +
        "</tr>";
    }).join("");
    host.innerHTML = '<div class="small muted" style="margin-bottom:6px">' + rows.length + " of " + CALLS.length +
      ' gateway calls shown</div><div class="table-wrap"><table><thead><tr><th>#</th><th>Receipt</th>' +
      "<th>Request through the gateway</th><th>Status</th><th>Purpose</th><th>Clause rule</th><th>Authority</th>" +
      "</tr></thead><tbody>" + body + "</tbody></table></div>";
  }

  /* ------------------------------------------------------ receipt explorer */

  function entrySummary(e) {
    var d = e.data || {};
    switch (e.kind) {
      case "RUN_STARTED":
        return "mode " + d.mode + " \u00b7 agent " + d.agent + " \u00b7 sprite " + d.sprite + " \u00b7 provider " + d.provider;
      case "CLAUSE_LOADED":
        return d.name + " \u00b7 default " + d.default_effect + " \u00b7 rules " + (d.rule_ids || []).join(", ");
      case "CONNECTOR_LOADED":
        return d.provider + " \u00b7 " + d.connection_id + " \u00b7 credential_on_sprite " + d.credential_on_sprite;
      case "GATEWAY_CALL":
        return d.method + " " + d.path + " \u2192 " + d.status +
          (d.clause_rule_id ? " \u00b7 " + d.clause_rule_id + " " + d.clause_effect : "") +
          (d.purpose ? " \u00b7 " + d.purpose : "");
      case "INJECTION_FLAGGED":
        return d.file_name + " \u00b7 " + (d.codes || []).join(", ");
      case "ACTION_PROPOSED":
        return d.action_id + " \u00b7 " + d.method + " " + d.path + " \u00b7 " + (d.title || "");
      case "ACTION_HELD":
        return d.action_id + " \u00b7 " + d.code + " (" + d.rule_id + ")";
      case "ACTION_DENIED":
        return d.action_id + " \u00b7 " + d.code + " \u00b7 " + d.title;
      case "ACTION_APPROVED":
        return d.action_id + " \u00b7 approved by " + d.approver + " \u00b7 " + d.token_id;
      case "ACTION_DECLINED":
        return d.action_id + " \u00b7 declined by " + d.approver;
      case "APPLY_STARTED":
        return d.action_id + " \u00b7 " + d.method + " " + d.path + " \u00b7 pre_read " + d.pre_read;
      case "ACTION_EXECUTED":
        return d.action_id + " \u00b7 HTTP " + d.http_status + " \u00b7 " + d.token_id;
      case "RUN_SUMMARY":
        return "snapshot \u00b7 gateway_calls " + (d.summary || {}).gateway_calls +
          " \u00b7 pending_approval " + (d.summary || {}).pending_approval;
      default:
        return "";
    }
  }

  function kindChipsHtml() {
    var kinds = Object.keys(KIND_COUNTS).sort(function (a, b) {
      return (KIND_COUNTS[b] - KIND_COUNTS[a]) || (a < b ? -1 : 1);
    });
    var html = '<button class="fchip" data-audit-kind="all" aria-pressed="' +
      (state.auditKind === "all" ? "true" : "false") + '">all<span class="cnt">' + ENTRIES.length + "</span></button>";
    kinds.forEach(function (k) {
      html += '<button class="fchip" data-audit-kind="' + esc(k) + '" aria-pressed="' +
        (state.auditKind === k ? "true" : "false") + '">' + esc(k) +
        '<span class="cnt">' + KIND_COUNTS[k] + "</span></button>";
    });
    return html;
  }

  function panelAudit() {
    var vline = VERDICT.ok
      ? "Chain recomputed in your browser: " + VERDICT.checks.chainOk + " / " + VERDICT.checks.chainTotal +
        " entry hashes match \u00b7 head " + shortHex(VERDICT.head, 16) + " \u00b7 seal ok"
      : "Chain check failed: " + VERDICT.problems[0].code;
    return '' +
      '<h2>Receipt explorer — ' + ENTRIES.length + " entries</h2>" +
      '<p class="lead">Every clause decision, gateway call, flagged file, held change, yes/no, apply attempt ' +
      'and executed write is one entry in a hash chain: each entry\u2019s SHA-256 covers its seq, time, kind, ' +
      'data and the previous entry\u2019s hash. Filter by kind, search, and open any entry to see the raw JSON.</p>' +
      '<div class="note ' + (VERDICT.ok ? "ok" : "bad") + '" id="chain-banner">' + esc(vline) + "</div>" +
      '<div class="controls">' + kindChipsHtml() + "</div>" +
      '<div class="controls">' +
      '<input class="search" id="audit-q" type="search" placeholder="Search seq, kind, path, title, hash\u2026" value="' +
      esc(state.auditQuery) + '" aria-label="Search receipt entries">' +
      '<button class="btn" data-audit-expand="all">Expand shown</button>' +
      '<button class="btn" data-audit-expand="none">Collapse all</button>' +
      "</div>" +
      '<div id="audit-count" class="small muted"></div>' +
      '<div id="audit-list"></div>';
  }

  function auditRows() {
    var q = state.auditQuery.trim().toLowerCase();
    return ENTRIES.filter(function (e) {
      if (state.auditKind !== "all" && e.kind !== state.auditKind) return false;
      if (!q) return true;
      var hay = (e.seq + " " + e.kind + " " + JSON.stringify(e.data) + " " + e.hash + " " + e.prev).toLowerCase();
      return hay.indexOf(q) >= 0;
    });
  }

  function renderAuditList() {
    var host = document.getElementById("audit-list");
    if (!host) return;
    var countEl = document.getElementById("audit-count");
    var rows = auditRows();
    if (countEl) countEl.textContent = rows.length + " of " + ENTRIES.length + " entries shown";
    if (!rows.length) {
      host.innerHTML = '<p class="muted">No receipt entry matches the filter.</p>';
      return;
    }
    var html = rows.map(function (e) {
      var open = state.expandedAudit[String(e.seq)] ? " open" : "";
      return '<details class="entry" data-seq="' + e.seq + '"' + open + ">" +
        '<summary><span class="seq">#' + e.seq + '</span><span class="kind">' + esc(e.kind) + "</span>" +
        '<span class="sum">' + esc(entrySummary(e)) + "</span>" +
        '<span class="hash">' + esc(shortHex(e.hash, 12)) + "</span></summary>" +
        '<div class="body">' +
        '<div class="hashes"><div>ts ' + esc(e.ts) + "</div><div>prev " + esc(e.prev) + "</div><div>hash " + esc(e.hash) + "</div></div>" +
        '<pre class="json">' + esc(pretty(e.data)) + "</pre></div></details>";
    }).join("");
    host.innerHTML = html;
  }

  /* --------------------------------------------------------------- verify */

  function verifyCard(key, title, desc, fileLine, cliCmd) {
    var prev = state.verify[key];
    var resHtml = prev
      ? '<div class="vresult ' + (prev.result.ok ? "ok" : "bad") + '" id="verify-result-' + key + '">' +
        esc(renderVerify(prev.result)) + "</div>" +
        '<div class="vsteps" id="verify-steps-' + key + '">' + prev.steps + "</div>"
      : '<div class="vresult" id="verify-result-' + key + '">Not run yet \u2014 press the button.</div>' +
        '<div class="vsteps" id="verify-steps-' + key + '"></div>';
    return '<div class="vcard">' +
      "<h3>" + esc(title) + "</h3>" +
      '<p class="small muted">' + desc + ' <span class="mono">' + esc(fileLine) + "</span></p>" +
      '<button class="btn primary" data-verify="' + key + '">Verify in your browser</button>' +
      resHtml +
      '<details><summary class="small">Recorded CLI output: <code>' + esc(cliCmd) + "</code></summary>" +
      '<pre class="plain">' + esc(CLI[key] || "") + "</pre></details>" +
      "</div>";
  }

  function panelVerify() {
    var note = VERDICT.ok
      ? "This page already recomputed the bundled receipt on load: " + renderVerify(VERDICT) + ". Press a button below to run the check again and see its steps."
      : "This page recomputed the bundled receipt on load and found problems: " + renderVerify(VERDICT);
    return '' +
      "<h2>Verify — run the receipt check in your browser</h2>" +
      '<p class="lead">The bundled receipts are the checked-in demo artifacts. Each button below recomputes the ' +
      'SHA-256 hash chain for all entries, the derived summary, the action digests, the approval token IDs and ' +
      'the HMAC-SHA256 seal with the published demo key \u2014 the same key <code>--demo-key</code> uses.</p>' +
      '<div class="note plain small">' + esc(note) + "</div>" +
      verifyCard("valid", "Bundled receipt",
        "The 47-entry Nice List receipt written by the synthetic morning. Expected: a valid hash chain and seal.",
        "examples/nice_list_receipt.json",
        "python3 -m hohohold verify examples/nice_list_receipt.json --demo-key") +
      verifyCard("tampered", "Tampered example",
        "Seq 22\u2019s code was edited after the entry was written and the entry was not re-hashed. Expected: ENTRY_HASH_MISMATCH at seq 22.",
        "examples/tampered_receipt.json",
        "python3 -m hohohold verify examples/tampered_receipt.json --demo-key") +
      verifyCard("forged", "Forged example",
        "The same edit at seq 22, but every hash was recomputed so the chain still links. Expected: the seal fails, SEAL_INVALID.",
        "examples/forged_receipt.json",
        "python3 -m hohohold verify examples/forged_receipt.json --demo-key") +
      '<h2>What this in-browser check covers</h2>' +
      '<ul class="why">' +
      "<li><strong>Recomputed here:</strong> every entry hash and prev link, summary counts, action digests and " +
      "stale-guard labels, approval token IDs, and the HMAC-SHA256 seal.</li>" +
      "<li><strong>Checked by the full Python verifier as well:</strong> event order, write authority, approval " +
      "expiry and approver fields, apply attempts and recheck-resolved executions. Its recorded output is above " +
      "in each card, and the live Sprite answers <code>/verify</code> with <code>" + esc(META.live_verify_text) +
      "</code>.</li>" +
      "<li><strong>Honest limit:</strong> the seal is a shared-key HMAC-SHA256, not a public-key signature, and " +
      "the demo key is published in the source. The seal shows that a forger without the key cannot rebuild an " +
      "edited chain and re-seal it; it does not prove who held the key.</li>" +
      "</ul>";
  }

  function runVerify(key) {
    var doc = key === "valid" ? R : (key === "tampered" ? M.tampered : M.forged);
    var result = verifyDoc(doc, SEAL_KEY);
    var c = result.checks;
    var parts = [
      "entries " + c.chainOk + "/" + c.chainTotal + " hashes match",
      "summary " + (c.summary ? "ok" : "mismatch"),
      "action digests " + c.digests + "/" + c.digestsChecked,
      "tokens " + c.tokens + "/" + c.tokensChecked,
      "seal " + (c.sealOk ? "ok" : "invalid")
    ];
    var steps = parts.map(function (p) { return "<span>" + esc(p) + "</span>"; }).join("");
    if (result.seal) {
      steps += '<div class="small muted" style="margin-top:5px;font-family:var(--mono)">expected seal ' +
        esc(shortHex(result.seal.expected_value, 24)) + " \u2026 \u00b7 receipt seal " +
        esc(shortHex(result.seal.actual_value, 24)) + "\u2026</div>";
    }
    state.verify[key] = { result: result, steps: steps };
    var box = document.getElementById("verify-result-" + key);
    var st = document.getElementById("verify-steps-" + key);
    if (box) {
      box.textContent = renderVerify(result);
      box.className = "vresult " + (result.ok ? "ok" : "bad");
    }
    if (st) st.innerHTML = steps;
  }

  /* ------------------------------------------------------- action checks */

  function recomputeDigest(actId) {
    var a = ACTION_BY_ID[actId];
    var out = document.getElementById("digest-out-" + actId);
    if (!a || !out) return;
    var d = actionDigestOf(a.payload);
    if (d === null) {
      out.innerHTML = '<span class="chip gold">partial payload</span> the action digest could not be recomputed';
      return;
    }
    if (d === a.digest) {
      out.innerHTML = '<span class="chip green">MATCH</span> <span class="mono">' + esc(d) + "</span>";
    } else {
      out.innerHTML = '<span class="chip red">ACTION_DIGEST_MISMATCH</span> <span class="mono">' + esc(d) + "</span>";
    }
  }

  function approvalIndexOf(actId, seq) {
    var n = 0;
    for (var i = 0; i < ENTRIES.length; i++) {
      var e = ENTRIES[i];
      if (e.seq >= seq) break;
      if (e.kind === "ACTION_APPROVED" && e.data && e.data.action_id === actId) n += 1;
    }
    return n;
  }

  function recomputeToken(actId) {
    var a = ACTION_BY_ID[actId];
    var out = document.getElementById("token-out-" + actId);
    if (!a || !out) return;
    if (!a.approved) {
      out.innerHTML = '<span class="chip gray">no approval</span> this action has no yes on record';
      return;
    }
    var idx = approvalIndexOf(actId, a.approved.seq);
    var expected = "tok_" + digestOf({
      receipt: R.receipt_id, action_id: actId, digest: a.digest, approval_index: idx
    }).slice(0, 10);
    var actual = a.approved.data.token_id;
    if (expected === actual) {
      out.innerHTML = '<span class="chip green">MATCH</span> <span class="mono">' + esc(expected) + "</span>";
    } else {
      out.innerHTML = '<span class="chip red">TOKEN_DERIVATION_MISMATCH</span> expected <span class="mono">' +
        esc(expected) + "</span>, recorded <span class=\"mono\">" + esc(actual) + "</span>";
    }
  }

  /* --------------------------------------------------------- navigation */

  function render() {
    renderTabs();
    var html;
    switch (state.tab) {
      case "delivery": html = panelDelivery(); break;
      case "nicelist": html = panelNiceList(); break;
      case "naughtylist": html = panelNaughtyList(); break;
      case "ledger": html = panelLedger(); break;
      case "audit": html = panelAudit(); break;
      case "verify": html = panelVerify(); break;
      default: html = panelOverview();
    }
    view.innerHTML = '<section class="panel" role="tabpanel" id="panel-' + state.tab +
      '" aria-labelledby="tab-' + state.tab + '">' + html + "</section>";
    if (state.tab === "naughtylist") renderNaughtyList();
    if (state.tab === "ledger") renderLedger();
    if (state.tab === "audit") renderAuditList();
  }

  function activate(tab) {
    if (!PANELS[tab]) tab = "overview";
    state.tab = tab;
    render();
    try { window.history.replaceState(null, "", "#" + tab); } catch (err) { /* ignore */ }
  }

  function goAudit(seq) {
    state.tab = "audit";
    state.auditKind = "all";
    state.auditQuery = "";
    state.expandedAudit[String(seq)] = true;
    render();
    var target = view.querySelector('details[data-seq="' + seq + '"]');
    if (target) {
      if (target.scrollIntoView) target.scrollIntoView({ block: "center" });
      var s = target.querySelector("summary");
      if (s && s.focus) s.focus({ preventScroll: true });
    }
    try { window.history.replaceState(null, "", "#audit-" + seq); } catch (err) { /* ignore */ }
  }

  function readHash() {
    var h = String(window.location.hash || "").replace(/^#/, "");
    if (h.indexOf("audit-") === 0) {
      var seq = parseInt(h.slice(6), 10);
      if (!isNaN(seq)) {
        state.tab = "audit";
        state.expandedAudit[String(seq)] = true;
        return;
      }
    }
    if (PANELS[h]) state.tab = h;
  }

  tabsEl.addEventListener("click", function (ev) {
    var b = ev.target.closest ? ev.target.closest("button[data-tab]") : null;
    if (b) activate(b.getAttribute("data-tab"));
  });

  tabsEl.addEventListener("keydown", function (ev) {
    var b = ev.target.closest ? ev.target.closest("button[data-tab]") : null;
    if (!b) return;
    var idx = TAB_ORDER.indexOf(b.getAttribute("data-tab"));
    var next = null;
    if (ev.key === "ArrowRight") next = TAB_ORDER[(idx + 1) % TAB_ORDER.length];
    if (ev.key === "ArrowLeft") next = TAB_ORDER[(idx - 1 + TAB_ORDER.length) % TAB_ORDER.length];
    if (ev.key === "Home") next = TAB_ORDER[0];
    if (ev.key === "End") next = TAB_ORDER[TAB_ORDER.length - 1];
    if (next) {
      ev.preventDefault();
      activate(next);
      var nb = tabsEl.querySelector('button[data-tab="' + next + '"]');
      if (nb) nb.focus();
    }
  });

  view.addEventListener("click", function (ev) {
    var t = ev.target;
    var b;
    if ((b = t.closest("[data-tab-jump]"))) { activate(b.getAttribute("data-tab-jump")); return; }
    if ((b = t.closest("[data-goto-seq]"))) { goAudit(parseInt(b.getAttribute("data-goto-seq"), 10)); return; }
    if ((b = t.closest("[data-nice-filter]"))) { state.niceFilter = b.getAttribute("data-nice-filter"); render(); return; }
    if ((b = t.closest("[data-naughty-source]"))) { state.naughtySource = b.getAttribute("data-naughty-source"); render(); return; }
    if ((b = t.closest("[data-ledger-filter]"))) { state.ledgerFilter = b.getAttribute("data-ledger-filter"); render(); return; }
    if ((b = t.closest("[data-audit-kind]"))) { state.auditKind = b.getAttribute("data-audit-kind"); render(); return; }
    if ((b = t.closest("[data-audit-expand]"))) {
      var mode = b.getAttribute("data-audit-expand");
      if (mode === "none") {
        state.expandedAudit = {};
      } else {
        auditRows().forEach(function (e) { state.expandedAudit[String(e.seq)] = true; });
      }
      renderAuditList();
      return;
    }
    if ((b = t.closest("[data-digest]"))) { recomputeDigest(b.getAttribute("data-digest")); return; }
    if ((b = t.closest("[data-token]"))) { recomputeToken(b.getAttribute("data-token")); return; }
    if ((b = t.closest("[data-verify]"))) { runVerify(b.getAttribute("data-verify")); return; }
  });

  view.addEventListener("input", function (ev) {
    var id = ev.target && ev.target.id;
    if (id === "audit-q") { state.auditQuery = ev.target.value; renderAuditList(); }
    else if (id === "naughty-q") { state.naughtyQuery = ev.target.value; renderNaughtyList(); }
    else if (id === "ledger-q") { state.ledgerQuery = ev.target.value; renderLedger(); }
  });

  view.addEventListener("toggle", function (ev) {
    var d = ev.target;
    if (d && d.tagName === "DETAILS" && d.hasAttribute("data-seq")) {
      state.expandedAudit[d.getAttribute("data-seq")] = d.open;
    }
  }, true);

  window.addEventListener("hashchange", function () {
    readHash();
    render();
  });

  syncBadge();
  readHash();
  render();

  /* Expose a tiny read-only surface for the QA script (no writes). */
  window.HOHOHOLD_MIRROR_TEST = {
    sha256Hex: sha256Hex,
    hmacSha256Hex: hmacSha256Hex,
    canonical: canonical,
    digestOf: digestOf,
    verifyDoc: verifyDoc,
    renderVerify: renderVerify,
    verdict: VERDICT,
    state: state
  };
})();
