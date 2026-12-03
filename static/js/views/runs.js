import { api, esc, money, when, statusPill } from "../ui.js";

const FILTERS = [["", "All"], ["APPROVED", "Approved"], ["ON_HOLD", "On hold"], ["REJECTED", "Rejected"], ["running", "Processing"]];

export async function render(el, { review }) {
  let status = review ? "ON_HOLD" : "";
  let q = "";
  el.innerHTML = `
    <div class="page-head">
      <div><h1>${review ? "Review queue" : "All runs"}</h1>
      <p>${review ? "Invoices the process would not pay on its own. Each one is routed to the person who can resolve it."
                  : "Every invoice received, with its decision. Click a row to see exactly what happened."}</p></div>
    </div>
    <div class="row wrap" style="margin-bottom:12px">
      ${review ? "" : `<div class="filters">${FILTERS.map(([k, l]) => `<button class="chip ${k === status ? "active" : ""}" data-f="${k}">${l}</button>`).join("")}</div>`}
      <div class="spacer"></div>
      <input type="search" id="q" placeholder="Search vendor, invoice #, PO, run…" style="width:300px">
    </div>
    <div class="card"><div class="card-body flush" id="tbl"><div class="empty"><span class="spinner"></span></div></div></div>`;
  el.querySelectorAll("[data-f]").forEach((b) => b.addEventListener("click", () => {
    status = b.dataset.f;
    el.querySelectorAll("[data-f]").forEach((x) => x.classList.toggle("active", x === b));
    load();
  }));
  el.querySelector("#q").addEventListener("input", (e) => { q = e.target.value; load(); });

  let busy = false;
  async function load() {
    const rows = await api(`/api/runs?${new URLSearchParams({ status, q })}`);
    busy = rows.some((r) => r.status === "running" || r.status === "queued");
    const tbl = el.querySelector("#tbl");
    if (!rows.length) {
      tbl.innerHTML = `<div class="empty">${review ? "The review queue is empty — nothing needs a human right now." : "No runs match."}</div>`;
      return;
    }
    tbl.innerHTML = `<table class="t"><thead><tr>
        <th>Run</th><th>Vendor / invoice</th><th>PO</th><th class="num">Amount</th><th>Decision</th>
        <th>${review ? "Owner" : "Reason"}</th><th>Source</th><th>Received</th></tr></thead><tbody>
      ${rows.map((r) => `<tr class="click" data-run="${esc(r.run_id)}">
        <td class="mono small">${esc(r.run_id)}</td>
        <td><b>${esc(r.vendor_name || "—")}</b><div class="small faint">${esc(r.invoice_number || r.filename)}</div></td>
        <td class="small">${esc(r.po_number || "—")}</td>
        <td class="num">${money(r.total)}</td>
        <td>${statusPill(r)}</td>
        <td class="small" style="max-width:340px">${esc(review ? r.route_to : (r.headline || "").replace(/^(On hold|Rejected|Returned to vendor|Approved for payment) — /, ""))}</td>
        <td class="small faint">${esc(r.source)}${r.engine ? " · " + esc(r.engine) : ""}</td>
        <td class="small faint nowrap">${when(r.created_at)}</td></tr>`).join("")}
      </tbody></table>`;
    tbl.querySelectorAll("tr[data-run]").forEach((tr) => tr.addEventListener("click", () => (location.hash = "#/runs/" + tr.dataset.run)));
  }
  await load();
  const timer = setInterval(() => { if (busy) load(); }, 1500);
  const slow = setInterval(load, 8000);
  return () => { clearInterval(timer); clearInterval(slow); };
}
