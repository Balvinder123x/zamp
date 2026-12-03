import { api, esc, icon, tagClass, decisionPill, toast } from "../ui.js";

export async function render(el) {
  el.innerHTML = `
    <div class="page-head"><div><h1>Scenario lab</h1>
      <p>Regression check for the whole process: every prepared scenario runs in an isolated sandbox (fresh ledger, current policy)
      and the decision is compared with the expected outcome. Nothing here touches live data.</p></div>
      <div class="spacer"></div><button class="btn primary" id="go">${icon.flask} Run all scenarios</button></div>
    <div id="out"><div class="card"><div class="empty">Press <b>Run all scenarios</b> — takes a few seconds.</div></div></div>`;
  el.querySelector("#go").addEventListener("click", async (ev) => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    el.querySelector("#out").innerHTML = `<div class="card"><div class="empty"><span class="spinner"></span> Running ${""}scenarios in a sandbox…</div></div>`;
    try {
      const r = await api("/api/lab/run", { method: "POST" });
      const ok = r.passed === r.total;
      el.querySelector("#out").innerHTML = `
        <div class="card decision ${ok ? "APPROVED" : "REJECTED"}" style="grid-template-columns:auto 1fr">
          <div class="icon">${ok ? icon.check : icon.alert}</div>
          <div><h2>${r.passed} / ${r.total} scenarios behave as designed</h2>
          <div class="small muted" style="margin-top:4px">Policy used: price tolerance ${r.policy.price_tolerance_pct}%, auto-approve ≤ ₹${Number(r.policy.auto_approve_limit).toLocaleString("en-IN")}, engine ${esc(r.policy.ai_engine)}.
          ${ok ? "" : "A mismatch after a policy change can be intended — e.g. a tighter tolerance holds the freight variance."}</div></div></div>
        <div class="card" style="margin-top:16px"><table class="t"><thead><tr><th>Scenario</th><th>Expected</th><th>Actual</th><th>Decision headline</th><th>Failed checks</th><th class="num">Time</th></tr></thead><tbody>
        ${r.results.map((x) => `<tr><td><span class="tag ${tagClass(x.tag)}">${esc(x.tag)}</span><div style="margin-top:4px"><b>${esc(x.title)}</b></div></td>
          <td>${decisionPill(x.expected)}</td><td>${decisionPill(x.actual)} ${x.pass ? `<span style="color:var(--good-text)">${icon.check}</span>` : `<span style="color:var(--bad-text)">${icon.x}</span>`}</td>
          <td class="small">${esc(x.headline)}</td><td class="small mono">${esc(x.failing_checks.join(", ") || "—")}</td>
          <td class="num small">${(x.ms / 1000).toFixed(1)} s</td></tr>`).join("")}
        </tbody></table></div>`;
    } catch (e) { toast(e.message, true); el.querySelector("#out").innerHTML = ""; }
    btn.disabled = false;
  });
}
