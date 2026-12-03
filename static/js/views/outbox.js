import { api, esc, icon, when, toast } from "../ui.js";

export async function render(el) {
  el.innerHTML = `
    <div class="page-head"><div><h1>Outbox</h1>
      <p>Every vendor and internal email the process drafted. Nothing leaves without a human pressing send; sent mail is written as .eml to <code>data/runtime/outbox/</code>.</p></div></div>
    <div class="card"><div class="card-body flush" id="list"><div class="empty"><span class="spinner"></span></div></div></div>`;
  const load = async () => {
    const msgs = await api("/api/outbox");
    const list = el.querySelector("#list");
    if (!msgs.length) { list.innerHTML = `<div class="empty">No drafts yet — they appear when an invoice is held or rejected.</div>`; return; }
    list.innerHTML = `<table class="t"><thead><tr><th>Subject</th><th>To</th><th>Type</th><th>Run</th><th>Created</th><th></th></tr></thead><tbody>
      ${msgs.map((m) => `<tr><td><details><summary style="cursor:pointer"><b>${esc(m.subject)}</b></summary>
          <pre style="white-space:pre-wrap;font:13px/1.5 var(--sans);margin:10px 0 0">${esc(m.body)}</pre></details></td>
        <td class="small">${esc(m.to_addr)}</td><td><span class="tag ${m.kind === "vendor" ? "variant" : "edge"}">${m.kind === "vendor" ? "Vendor" : "Internal"}</span></td>
        <td class="small"><a href="#/runs/${esc(m.run_id)}">${esc(m.run_id)}</a></td><td class="small faint nowrap">${when(m.created_at)}</td>
        <td>${m.status === "SENT" ? '<span class="pill APPROVED">Sent</span>' : `<button class="btn sm" data-send="${m.id}">${icon.send} Send</button>`}</td></tr>`).join("")}
      </tbody></table>`;
    list.querySelectorAll("[data-send]").forEach((b) => b.addEventListener("click", async () => {
      try { await api(`/api/outbox/${b.dataset.send}/send`, { method: "POST" }); toast("Sent"); load(); } catch (e) { toast(e.message, true); }
    }));
  };
  load();
}
