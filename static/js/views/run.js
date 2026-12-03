// Live run view: streams pipeline events over SSE, then shows the decision and full detail.
import { api, esc, money, when, dateFmt, icon, statusPill, decisionPill, checkIcon, toast } from "../ui.js";

const STAGES = [
  ["intake", "Receive & fingerprint", "File received, hashed for duplicate-file detection"],
  ["read", "Read document", "Text layer, or deskew + OCR for scans"],
  ["extract", "Extract fields", "AI / layout engine → structured invoice with confidence"],
  ["validate", "Validate invoice", "Mandatory fields, arithmetic, GST rules, dates"],
  ["vendor", "Verify vendor & bank", "Vendor master, status, identity, bank account"],
  ["duplicates", "Duplicate detection", "File fingerprint + multi-signal invoice matching"],
  ["po_match", "PO & receipt match", "2-way vs PO, 3-way vs goods receipt, split billing"],
  ["decide", "Decide & route", "Policy → approve / hold / reject, with owner"],
  ["act", "Act on decision", "Post to ledger, schedule payment, draft emails"],
];
const STAGE_NAMES = Object.fromEntries(STAGES.map(([k, l]) => [k, l]));

export async function render(el, { id }) {
  const state = { stages: Object.fromEntries(STAGES.map(([k]) => [k, { status: "pending", logs: [], summary: "", ms: null }])), current: null, open: new Set() };
  el.innerHTML = `
    <div class="row" style="margin-bottom:14px">
      <div><h1 id="title">Run ${esc(id)}</h1><div class="small muted" id="subtitle">Loading…</div></div>
      <div class="spacer"></div>
      <a class="btn" id="open-file" target="_blank" rel="noopener" href="/api/runs/${esc(id)}/file">${icon.file} Original</a>
      <button class="btn" id="rerun">${icon.refresh} Re-run</button>
    </div>
    <div class="card decision pending" id="decision"></div>
    <div class="grid g-main" style="margin-top:16px">
      <div class="card">
        <div class="card-head"><h2>Live pipeline</h2><span class="small faint">click a stage for its log</span>
          <div class="spacer"></div><span id="elapsed" class="small faint tnum"></span></div>
        <ol class="pipeline" id="pipeline"></ol>
      </div>
      <div class="card" style="overflow:hidden">
        <div class="card-head"><h2>Document</h2><div class="spacer"></div><span class="small faint" id="docmeta"></span></div>
        <div class="docpane" id="doc"></div>
      </div>
    </div>
    <div class="card" style="margin-top:16px" id="detail-card">
      <div class="tabs" id="tabs"></div>
      <div id="tab-body"><div class="empty">Details appear when the run completes.</div></div>
    </div>`;

  let run = await api(`/api/runs/${id}`).catch((e) => { el.innerHTML = `<div class="empty">${esc(e.message)}</div>`; return null; });
  if (!run) return;
  header(run);
  const showDoc = (pages) => {
    el.querySelector("#doc").innerHTML = Array.from({ length: pages }, (_, i) =>
      `<img src="/api/runs/${id}/preview/${i}" alt="Page ${i + 1} of the invoice" loading="lazy">`).join("");
  };
  showDoc(run.result?.document?.pages || 1);
  renderPipeline();
  renderDecision(null);

  el.querySelector("#rerun").addEventListener("click", async () => {
    try { const r = await api(`/api/runs/${id}/rerun`, { method: "POST" }); toast("Re-running with the current policy"); location.hash = "#/runs/" + r.run_id; }
    catch (e) { toast(e.message, true); }
  });

  // --- live stream -------------------------------------------------------
  const t0 = Date.now();
  const tick = setInterval(() => {
    if (!state.done) el.querySelector("#elapsed").textContent = ((Date.now() - t0) / 1000).toFixed(1) + " s";
  }, 100);
  const es = new EventSource(`/api/runs/${id}/events`);
  es.onmessage = (m) => onEvent(JSON.parse(m.data));
  es.addEventListener("end", async () => { es.close(); await finish(); });
  es.onerror = async () => {
    // stream dropped (e.g. server restart): fall back to polling the run
    es.close();
    const r = await api(`/api/runs/${id}`).catch(() => null);
    if (r && (r.status === "completed" || r.status === "failed")) finish();
  };

  function onEvent(e) {
    if (e.stage === "run") {
      if (e.kind === "log") (state.stages[state.current || "intake"].logs).push(e);
      return;
    }
    const s = state.stages[e.stage];
    if (!s) return;
    if (e.kind === "stage_start") { s.status = "running"; state.current = e.stage; state.open = new Set([...state.open].filter((k) => state.stages[k].status !== "pass")); state.open.add(e.stage); }
    else if (e.kind === "log") s.logs.push(e);
    else if (e.kind === "stage_end") {
      s.status = e.status; s.summary = e.message; s.ms = e.data?.ms;
      if (e.status === "pass" || e.status === "skip") state.open.delete(e.stage);
    }
    renderPipeline();
    renderDecision(null);
  }

  async function finish() {
    state.done = true;
    clearInterval(tick);
    run = await api(`/api/runs/${id}`);
    header(run);
    const total = Object.values(state.stages).reduce((a, s) => a + (s.ms || 0), 0);
    el.querySelector("#elapsed").textContent = run.duration_ms ? (run.duration_ms / 1000).toFixed(1) + " s end-to-end" : (total / 1000).toFixed(1) + " s";
    renderPipeline();
    renderDecision(run);
    renderTabs(run);
    if ((run.result?.document?.pages || 1) > 1) showDoc(run.result.document.pages);
    window.ledgerly?.refreshStatus();
  }

  // --- renderers ---------------------------------------------------------
  function header(r) {
    el.querySelector("#title").innerHTML = `${esc(r.vendor_name || r.filename)} ${r.invoice_number ? `<span class="faint" style="font-weight:500">· ${esc(r.invoice_number)}</span>` : ""}`;
    el.querySelector("#subtitle").innerHTML = `<span class="mono">${esc(r.run_id)}</span> · ${esc(r.filename)} · via ${esc(r.source)} · received ${when(r.created_at)}
      ${r.engine ? ` · extraction: <b>${esc(r.engine)}</b>` : ""}`;
    el.querySelector("#rerun").disabled = !(r.status === "completed" || r.status === "failed") || r.final_status === "APPROVED";
    const doc = r.result?.document;
    if (doc) el.querySelector("#docmeta").textContent = `${doc.kind}${doc.ocr_used ? " · OCR: " + doc.ocr_engine : ""}`;
  }

  function renderPipeline() {
    const ol = el.querySelector("#pipeline");
    ol.innerHTML = STAGES.map(([k, label, hint]) => {
      const s = state.stages[k];
      const dot = s.status === "running" ? '<span class="spinner" style="width:12px;height:12px"></span>'
        : s.status === "pending" ? "" : checkIcon(s.status === "note" ? "warn" : s.status);
      const cls = [s.status, s.status !== "pending" && s.status !== "running" ? "done" : "", state.open.has(k) ? "open" : ""].join(" ");
      return `<li class="stage ${cls}" data-k="${k}">
        <div class="stage-dot">${dot}</div>
        <div class="stage-head">
          <div style="min-width:0"><div class="stage-title">${label}</div>
            <div class="stage-sum">${esc(s.summary || (s.status === "running" ? "working…" : hint))}</div></div>
          <div class="stage-ms">${s.ms != null ? s.ms + " ms" : ""}</div>
        </div>
        <div class="stage-logs">${s.logs.map(logLine).join("") || '<div class="small faint">No log lines.</div>'}</div>
      </li>`;
    }).join("");
    ol.querySelectorAll(".stage-head").forEach((h) => h.addEventListener("click", () => {
      const k = h.parentElement.dataset.k;
      state.open.has(k) ? state.open.delete(k) : state.open.add(k);
      h.parentElement.classList.toggle("open");
    }));
  }

  function logLine(e) {
    const st = e.status || "info";
    let msg = esc(e.message || "");
    const i = msg.indexOf(": ");
    if (e.data && e.data.title && i > 0 && i < 60) msg = `<b>${msg.slice(0, i)}</b> — ${msg.slice(i + 2)}`;
    return `<div class="logline ${st}">${checkIcon(st)}<div>${msg}</div></div>`;
  }

  function renderDecision(r) {
    const box = el.querySelector("#decision");
    if (!r || !(r.status === "completed" || r.status === "failed")) {
      const done = Object.values(state.stages).filter((s) => !["pending", "running"].includes(s.status)).length;
      const cur = state.current ? STAGE_NAMES[state.current] : "Waiting in queue";
      box.className = "card decision pending";
      box.innerHTML = `<div class="icon"><span class="spinner" style="width:22px;height:22px;border-width:3px"></span></div>
        <div><h2>Processing… ${esc(cur)}</h2>
          <div class="muted small" style="margin:6px 0 10px">Stage ${Math.min(done + 1, STAGES.length)} of ${STAGES.length}. Every step below is real execution, streamed as it happens.</div>
          <div class="progress" style="max-width:520px"><span style="width:${(done / STAGES.length) * 100}%"></span></div></div><div></div>`;
      return;
    }
    const res = r.result || {};
    const d = res.decision || { status: "ERROR", headline: r.headline, reasons: [], next_actions: [], notes: [] };
    const status = r.status === "failed" ? "ERROR" : r.final_status === "SUPERSEDED" ? d.status : r.final_status;
    const ic = { APPROVED: icon.check, ON_HOLD: icon.pause, REJECTED: icon.x, ERROR: icon.alert }[status] || icon.info;
    const human = r.reviewer ? `<div class="banner" style="margin-top:12px">${icon.info}<div><b>${esc(r.reviewer)}</b> ${r.final_status === "APPROVED" ? "approved" : "rejected"} this invoice ${when(r.reviewed_at)}: “${esc(r.review_comment)}”. The machine decision was <b>${esc(d.status.replace("_", " ").toLowerCase())}</b>.</div></div>` : "";
    const superseded = r.final_status === "SUPERSEDED" ? `<div class="banner warn" style="margin-top:12px">${icon.refresh}<div>This run was superseded by a re-run.</div></div>` : "";
    const right = d.status === "APPROVED" && d.payment
      ? `<div class="protected"><div class="small muted">Payment scheduled</div><div class="v" style="color:var(--text)">${money(d.payment.amount)}</div>
           <div class="small muted">${dateFmt(d.payment.scheduled_for)} · NEFT</div><div class="small faint">to ${esc(d.payment.account)} (${esc(d.payment.bank)}) — on file</div></div>`
      : d.value_protected ? `<div class="protected"><div class="small muted">Money protected</div><div class="v">${money(d.value_protected)}</div>
           <div class="small faint">payment blocked</div></div>` : "";
    box.className = `card decision ${status}`;
    box.innerHTML = `
      <div class="icon">${ic}</div>
      <div>
        <div class="row">${decisionPill(status)}${r.reviewer ? '<span class="pill neutral">human-reviewed</span>' : ""}</div>
        <h2 style="margin-top:8px">${esc(d.headline || r.headline)}</h2>
        <div class="meta">
          <span>Vendor <b>${esc(res.vendor?.legal_name || res.invoice?.vendor_name || "—")}</b></span>
          <span>Invoice <b>${esc(res.invoice?.invoice_number || "—")}</b></span>
          <span>PO <b>${esc(res.po?.po_number || "—")}</b>${res.po_match?.method && res.po_match.method !== "explicit" ? ` <span class="faint">(${esc(res.po_match.method)})</span>` : ""}</span>
          <span>Total <b>${money(res.invoice?.total)}</b></span>
          <span>Routed to <b>${esc(d.route_to || r.route_to || "")}</b></span>
        </div>
        ${d.reasons?.length ? `<ul class="reasons">${d.reasons.map((x) => `<li><b>${esc(x.title)}${x.route ? " → " + esc(x.route) : ""}</b>${esc(x.message)}</li>`).join("")}</ul>` : ""}
        ${d.notes?.length ? `<ul class="reasons">${d.notes.map((x) => `<li style="border-style:dashed"><b>Note · ${esc(x.title)}</b>${esc(x.message)}</li>`).join("")}</ul>` : ""}
        ${d.next_actions?.length ? `<div style="margin-top:12px"><div class="small" style="font-weight:600">Next actions</div>
          <ol class="actions-list">${d.next_actions.map((a) => `<li>${esc(a)}</li>`).join("")}</ol></div>` : ""}
        ${r.error ? `<div class="banner warn" style="margin-top:12px">${icon.alert}<div>${esc(r.error)}</div></div>` : ""}
        ${human}${superseded}
      </div>
      ${right}`;
    if (r.final_status === "ON_HOLD" && !r.reviewer) {
      const fraud = (res.checks || []).some((c) => c.id === "BANK_MATCH" && c.status === "fail");
      const rv = document.createElement("div");
      rv.className = "review-box";
      rv.style.gridColumn = "1 / -1";
      rv.style.margin = "4px -20px -18px";
      rv.innerHTML = `<div class="row" style="margin-bottom:8px"><b>Human review</b><span class="small muted">A reason is mandatory and goes into the audit trail.</span></div>
        ${fraud ? `<div class="banner warn" style="margin-bottom:8px">${icon.shield}<div>Bank-detail change: approving requires confirming the change was verified by calling the number on file.</div></div>` : ""}
        <textarea id="rv-comment" placeholder="${fraud ? "e.g. Verified by call to +91 44 2815 3300 (Mr. Rao, Finance) — new account confirmed, master updated under maker-checker" : "e.g. Variance approved by PO owner over email; amend PO to follow"}"></textarea>
        <div class="row" style="margin-top:8px"><input type="text" id="rv-name" value="AP Reviewer" style="width:200px">
          <div class="spacer"></div><button class="btn bad" id="rv-reject">${icon.x} Reject</button>
          <button class="btn good" id="rv-approve">${icon.check} Approve & post</button></div>`;
      box.appendChild(rv);
      const send = async (action) => {
        try {
          await api(`/api/runs/${id}/review`, { method: "POST", body: { action, comment: rv.querySelector("#rv-comment").value, reviewer: rv.querySelector("#rv-name").value || "AP Reviewer" } });
          toast(action === "approve" ? "Approved and posted to ledger" : "Rejected");
          finish();
        } catch (e) { toast(e.message, true); }
      };
      rv.querySelector("#rv-approve").addEventListener("click", () => send("approve"));
      rv.querySelector("#rv-reject").addEventListener("click", () => send("reject"));
    }
  }

  function renderTabs(r) {
    const res = r.result;
    if (!res) { el.querySelector("#tab-body").innerHTML = `<div class="empty">No details — processing failed: ${esc(r.error || "")}</div>`; return; }
    const tabs = [
      ["extracted", "Extracted data"],
      ["checks", "Checks", res.checks.length],
      ["po", "PO match"],
      ["comms", "Communications", (res.communications || []).length],
      ["erp", "ERP payload"],
      ["text", "Document text"],
      ["audit", "Audit trail", (r.audit || []).length],
    ];
    const bar = el.querySelector("#tabs");
    bar.innerHTML = tabs.map(([k, l, n]) => `<button data-t="${k}">${l}${n != null ? `<span class="badge">${n}</span>` : ""}</button>`).join("");
    const show = (k) => {
      bar.querySelectorAll("button").forEach((b) => b.classList.toggle("active", b.dataset.t === k));
      el.querySelector("#tab-body").innerHTML = TAB[k](res, r);
      el.querySelectorAll("[data-send]").forEach((b) => b.addEventListener("click", async () => {
        try { await api(`/api/outbox/${b.dataset.send}/send`, { method: "POST" }); b.outerHTML = '<span class="pill APPROVED">Sent</span>'; toast("Email sent (written to outbox as .eml)"); }
        catch (e) { toast(e.message, true); }
      }));
    };
    bar.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => show(b.dataset.t)));
    show("extracted");
  }

  return () => { es.close(); clearInterval(tick); };
}

// --------------------------------------------------------------------------
const FIELD_LABELS = {
  vendor_name: "Vendor name", vendor_gstin: "Vendor GSTIN", buyer_gstin: "Billed-to GSTIN", invoice_number: "Invoice number",
  invoice_date: "Invoice date", due_date: "Due date", po_reference: "PO reference", service_period: "Service period",
  payment_terms: "Payment terms", subtotal: "Taxable value", total: "Invoice total", bank_account: "Bank account",
  ifsc: "IFSC", bank_name: "Bank name", account_name: "Account name",
};

function confBar(c) {
  if (c == null) return "";
  return `<span class="conf ${c < 0.7 ? "low" : ""}"><span class="bar"><span style="width:${Math.round(c * 100)}%"></span></span>${Math.round(c * 100)}%</span>`;
}

const TAB = {
  extracted(res) {
    const f = res.fields || {};
    const inv = res.invoice || {};
    const rows = Object.keys(FIELD_LABELS).map((k) => {
      const v = f[k];
      const val = v ? (k === "subtotal" || k === "total" ? money(v.value) : esc(v.value)) : '<span class="faint">not found</span>';
      return `<div class="k">${FIELD_LABELS[k]}</div>
        <div>${val}${v?.evidence ? `<div class="evidence" title="${esc(v.evidence)}">${esc(String(v.evidence).slice(0, 110))}</div>` : ""}</div>
        <div style="text-align:right">${v ? confBar(v.confidence) + `<div class="src">${esc(v.source)}</div>` : ""}</div>`;
    }).join("");
    const items = inv.line_items || [];
    const taxes = inv.tax_lines || [];
    return `<div class="grid g-2" style="padding:16px 18px">
      <div><h3 style="margin-bottom:8px">Header fields <span class="small faint" style="font-weight:400">· engine: ${esc(res.engine)}</span></h3><div class="kv">${rows}</div></div>
      <div class="stack">
        <div><h3 style="margin-bottom:8px">Line items</h3>
          <table class="t"><thead><tr><th>Description</th><th>HSN</th><th class="num">Qty</th><th class="num">Rate</th><th class="num">Amount</th></tr></thead><tbody>
          ${items.map((li) => `<tr><td>${esc(li.description)}</td><td class="small">${esc(li.hsn || "—")}</td><td class="num">${li.quantity ?? "—"}</td>
            <td class="num">${money(li.unit_price)}</td><td class="num">${money(li.amount)}</td></tr>`).join("") || `<tr><td colspan="5" class="empty">No line items read</td></tr>`}
          </tbody></table>
          ${inv.prices_include_tax ? '<div class="small muted" style="margin-top:6px">Rates are GST-inclusive — compared to the PO on an ex-GST basis.</div>' : ""}</div>
        <div><h3 style="margin-bottom:8px">Tax</h3>
          <table class="t"><tbody>${taxes.map((t) => `<tr><td>${esc(t.type)}${t.rate != null ? " @ " + t.rate + "%" : ""}<div class="evidence">${esc(t.evidence || "")}</div></td><td class="num">${money(t.amount)}</td></tr>`).join("") || '<tr><td class="faint">No tax lines</td></tr>'}
          <tr><td><b>Taxable value</b></td><td class="num">${money(inv.subtotal)}</td></tr>
          <tr><td><b>Total</b></td><td class="num"><b>${money(inv.total)}</b></td></tr></tbody></table></div>
        ${inv.amount_in_words ? `<div class="small"><b>Amount in words:</b> “${esc(inv.amount_in_words.text)}” → ${money(inv.amount_in_words.value)}</div>` : ""}
        ${(inv.notices || []).length ? `<div class="banner warn">${icon.alert}<div><b>Notice printed on invoice:</b> ${esc(inv.notices.join(" "))}</div></div>` : ""}
      </div></div>`;
  },
  checks(res) {
    const groups = {};
    res.checks.forEach((c) => (groups[c.stage] = groups[c.stage] || []).push(c));
    return Object.entries(groups).map(([stage, cs]) => `<div class="stage-group">${esc(STAGE_NAMES[stage] || stage)}</div>
      ${cs.map((c) => `<div class="check-row ${c.status}">${checkIcon(c.status)}<div><b>${esc(c.title)}</b><div class="small faint mono">${esc(c.id)}</div></div>
        <div>${esc(c.message)}</div>
        <div class="right">${c.effect !== "none" ? `<span class="pill ${c.effect === "reject" ? "fail" : c.effect === "hold" ? "warn" : "note"}">${esc(c.effect)}</span>` : `<span class="pill ${c.status}">${esc(c.status)}</span>`}
          ${c.route_label ? `<div class="small faint" style="margin-top:4px">${esc(c.route_label)}</div>` : ""}
          ${c.value_at_risk ? `<div class="small" style="margin-top:2px;color:var(--good-text)">${money(c.value_at_risk)} protected</div>` : ""}</div></div>`).join("")}`).join("");
  },
  po(res) {
    const po = res.po;
    const pm = res.po_match || {};
    const cands = pm.candidates?.length ? `<div style="padding:16px 18px 0"><h3>PO inference</h3>
      <p class="small muted" style="margin:4px 0 8px">No PO number was printed, so every open PO of this vendor was scored on line-item similarity and value fit.</p>
      <table class="t"><thead><tr><th>Candidate</th><th>Description</th><th class="num">Lines matched</th><th class="num">Line score</th><th class="num">Value fit</th><th class="num">Confidence</th></tr></thead><tbody>
      ${pm.candidates.map((c) => `<tr><td><b>${esc(c.po_number)}</b></td><td class="small">${esc(c.description)}</td><td class="num">${Math.round(c.coverage * 100)}%</td>
        <td class="num">${Math.round(c.line_score * 100)}%</td><td class="num">${Math.round(c.value_fit * 100)}%</td><td class="num"><b>${Math.round(c.confidence * 100)}%</b></td></tr>`).join("")}</tbody></table></div>` : "";
    if (!po) return cands + `<div class="empty">No purchase order matched.</div>`;
    const lines = pm.lines || [];
    return `${cands}<div style="padding:16px 18px">
      <div class="row"><h3>${esc(po.po_number)}</h3><span class="muted small">${esc(po.description)} · raised ${dateFmt(po.po_date)} by ${esc(po.requester)} (${esc(po.department)}) · value ${money(po.value)}</span></div>
      <table class="t" style="margin-top:10px"><thead><tr><th>PO line</th><th class="num">PO price</th><th class="num">Invoice price</th><th class="num">Variance</th>
        <th class="num">Ordered</th><th class="num">Billed before</th><th class="num">This invoice</th><th class="num">Received (GRN)</th></tr></thead><tbody>
      ${lines.map((l) => {
        const over = l.prior_billed + l.this_invoice > l.ordered;
        const unrec = l.prior_billed + l.this_invoice > l.received;
        return `<tr><td>#${l.po_line_no} ${esc(l.description)}${l.prior_invoices ? `<div class="small faint">earlier: ${esc(l.prior_invoices)}</div>` : ""}</td>
          <td class="num">${money(l.po_price)}</td><td class="num">${money(l.inv_price)}</td>
          <td class="num" style="color:${l.variance_pct > 0.005 ? "var(--warn-text)" : "inherit"}">${l.variance_pct > 0 ? "+" : ""}${l.variance_pct.toFixed(2)}%</td>
          <td class="num">${l.ordered}</td><td class="num">${l.prior_billed}</td>
          <td class="num" style="color:${over ? "var(--bad-text)" : "inherit"};font-weight:${over ? 700 : 400}">${l.this_invoice}</td>
          <td class="num" style="color:${unrec ? "var(--bad-text)" : "inherit"}">${l.received}</td></tr>`;
      }).join("") || '<tr><td colspan="8" class="empty">No lines matched</td></tr>'}</tbody></table>
      <p class="small muted" style="margin-top:8px">Billed before = posted/paid invoices already consuming this PO. A split PO is fine; cumulative billing above the order or the goods receipt is not.</p></div>`;
  },
  comms(res, r) {
    const list = res.communications || [];
    if (!list.length) return `<div class="empty">No communication needed for this decision.</div>`;
    const status = Object.fromEntries((r.outbox || []).map((o) => [o.id, o.status]));
    return `<div style="padding:16px 18px">${list.map((c) => `<div class="email">
      <div class="email-head row"><div><span class="tag ${c.audience === "vendor" ? "variant" : "edge"}">${c.audience === "vendor" ? "To vendor" : "Internal"}</span>
        <b style="margin-left:6px">${esc(c.subject)}</b><div class="small muted">To: ${esc(c.to)}</div></div><div class="spacer"></div>
        ${status[c.outbox_id] === "SENT" ? '<span class="pill APPROVED">Sent</span>' : `<button class="btn sm" data-send="${c.outbox_id}">${icon.send} Send</button>`}</div>
      <pre>${esc(c.body)}</pre></div>`).join("")}
      <p class="small muted" style="margin-top:10px">Drafts are generated by the process; a human presses send (human-in-the-loop for anything leaving the company).</p></div>`;
  },
  erp(res) {
    if (!res.erp_payload) return `<div class="empty">Nothing posted — the invoice was not approved automatically.${res.decision?.status === "ON_HOLD" ? " Approving it in review posts it to the ledger." : ""}</div>`;
    return `<div style="padding:12px 18px 6px" class="small muted">Posting file written to <code>exports/${esc(res.erp_payload.source_run)}.json</code> — ready for ERP import.</div>
      <pre class="json">${esc(JSON.stringify(res.erp_payload, null, 2))}</pre>`;
  },
  text(res) {
    return `<div style="padding:12px 18px 6px" class="small muted">What the reader saw, reconstructed row by row (${esc(res.document?.kind)}${res.document?.ocr_used ? ", OCR: " + esc(res.document.ocr_engine) : ""}).</div>
      <pre class="json">${esc(res.document?.text || "")}</pre>`;
  },
  audit(res, r) {
    return `<table class="t"><thead><tr><th>When</th><th>Actor</th><th>Action</th><th>Detail</th></tr></thead><tbody>
      ${(r.audit || []).map((a) => `<tr><td class="small nowrap">${when(a.ts)}</td><td>${esc(a.actor)}</td><td><code>${esc(a.action)}</code></td><td class="small">${esc(a.detail)}</td></tr>`).join("")}
      </tbody></table>`;
  },
};
