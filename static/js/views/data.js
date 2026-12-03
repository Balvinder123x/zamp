import { api, esc, money, dateFmt } from "../ui.js";

const TABS = [["pos", "Purchase orders"], ["vendors", "Vendor master"], ["grns", "Goods receipts"], ["ledger", "AP ledger"]];

export async function render(el) {
  el.innerHTML = `
    <div class="page-head"><div><h1>Master data</h1>
      <p>The procurement side the process checks invoices against — seeded from the CSV spreadsheets in <code>data/seed/</code>.
      PO balances update live as invoices are posted.</p></div></div>
    <div class="card"><div class="tabs" id="tabs">${TABS.map(([k, l]) => `<button data-t="${k}">${l}</button>`).join("")}</div>
      <div id="body"><div class="empty"><span class="spinner"></span></div></div></div>`;
  const show = async (k) => {
    el.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.t === k));
    const body = el.querySelector("#body");
    body.innerHTML = `<div class="empty"><span class="spinner"></span></div>`;
    body.innerHTML = await VIEWS[k]();
  };
  el.querySelectorAll("#tabs button").forEach((b) => b.addEventListener("click", () => show(b.dataset.t)));
  show("pos");
}

const VIEWS = {
  async pos() {
    const pos = await api("/api/master/pos");
    return `<table class="t"><thead><tr><th>PO</th><th>Vendor</th><th>Description</th><th>Lines (billed / received / ordered)</th><th class="num">PO value</th><th style="width:160px">Billed</th></tr></thead><tbody>
      ${pos.map((p) => {
        const ratio = p.value ? p.billed_value / p.value : 0;
        return `<tr><td><b>${esc(p.po_number)}</b><div class="small faint">${dateFmt(p.po_date)} · ${esc(p.status)}</div></td>
          <td>${esc(p.vendor_name)}<div class="small faint">${esc(p.vendor_id)}</div></td>
          <td class="small">${esc(p.description)}<div class="faint">${esc(p.requester)}, ${esc(p.department)}</div></td>
          <td class="small">${p.lines.map((l) => `<div>#${l.line_no} ${esc(l.description)} — <span class="tnum">${l.billed_qty} / ${l.received_qty} / ${l.qty}</span> ${esc(l.unit)} @ ${money(l.unit_price)}</div>`).join("")}</td>
          <td class="num">${money(p.value)}</td>
          <td><div class="progress ${ratio > 1.0001 ? "over" : ""}"><span style="width:${Math.min(100, ratio * 100)}%"></span></div>
            <div class="small faint tnum" style="margin-top:4px">${money(p.billed_value)} · ${Math.round(ratio * 100)}%</div></td></tr>`;
      }).join("")}</tbody></table>`;
  },
  async vendors() {
    const vs = await api("/api/master/vendors");
    return `<table class="t"><thead><tr><th>Vendor</th><th>GSTIN</th><th>Status</th><th>Bank account on file</th><th>Terms</th><th>Contact</th></tr></thead><tbody>
      ${vs.map((v) => `<tr><td><b>${esc(v.legal_name)}</b><div class="small faint">${esc(v.vendor_id)} · ${esc(v.category)}</div></td>
        <td class="mono">${esc(v.gstin)}</td>
        <td><span class="pill ${v.status === "ACTIVE" ? "pass" : "fail"}">${esc(v.status)}</span>${v.status_reason ? `<div class="small faint" style="max-width:260px">${esc(v.status_reason)}</div>` : ""}</td>
        <td class="small">${esc(v.bank_name)}<div class="mono">XXXX${esc(String(v.bank_account).slice(-4))} · ${esc(v.ifsc)}</div></td>
        <td class="small">Net ${v.payment_terms_days}</td><td class="small">${esc(v.email)}<div class="faint">${esc(v.phone)}</div></td></tr>`).join("")}</tbody></table>`;
  },
  async grns() {
    const g = await api("/api/master/grns");
    return `<table class="t"><thead><tr><th>Receipt</th><th>PO</th><th>Line</th><th class="num">Qty received</th><th>Date</th></tr></thead><tbody>
      ${g.map((x) => `<tr><td class="mono">${esc(x.grn_id)}</td><td>${esc(x.po_number)}</td><td>#${x.line_no}</td><td class="num">${x.qty_received}</td><td>${dateFmt(x.received_date)}</td></tr>`).join("")}</tbody></table>`;
  },
  async ledger() {
    const l = await api("/api/master/ledger");
    return `<table class="t"><thead><tr><th>Ledger ID</th><th>Vendor</th><th>Invoice</th><th>PO</th><th class="num">Taxable</th><th class="num">Total</th><th>Status</th><th>Source</th></tr></thead><tbody>
      ${l.map((x) => `<tr><td class="mono small">${esc(x.ledger_id)}</td><td>${esc(x.vendor_name)}</td>
        <td>${esc(x.invoice_number)}<div class="small faint">${dateFmt(x.invoice_date)}${x.service_period ? " · " + esc(x.service_period) : ""}</div></td>
        <td>${esc(x.po_number || "—")}</td><td class="num">${money(x.taxable_amount)}</td><td class="num">${money(x.total_amount)}</td>
        <td><span class="pill ${x.status === "PAID" ? "neutral" : "pass"}">${esc(x.status)}</span></td>
        <td class="small">${x.run_id ? `<a href="#/runs/${esc(x.run_id)}">${esc(x.run_id)}</a>` : "historical"}</td></tr>`).join("")}</tbody></table>`;
  },
};
