import { api, esc, icon, toast } from "../ui.js";

export async function render(el) {
  const [items, health] = await Promise.all([api("/api/policy"), api("/api/health")]);
  el.innerHTML = `
    <div class="page-head"><div><h1>Policy & engine</h1>
      <p>The rules are data, not code: an AP lead can tighten a tolerance here and re-run an invoice to see the decision change.</p></div></div>
    <div class="grid g-main">
      <div class="card">
        <div class="card-head"><h2>AP policy</h2><div class="spacer"></div>
          <button class="btn sm" id="reset">${icon.reset} Defaults</button><button class="btn sm primary" id="save">Save changes</button></div>
        <div id="rows">${items.map(row).join("")}</div>
      </div>
      <div class="stack">
        <div class="card"><div class="card-head"><h2>Engines</h2></div><div class="card-body stack small">
          <div><b>Extraction</b><div class="muted">${esc(health.extraction_engine)}</div>
            <div class="faint" style="margin-top:4px">${health.claude_configured
              ? "Claude reads the original PDF/image (vision) into a schema-constrained JSON. Every value is then grounded against the page text; the local engine cross-checks the total."
              : "No ANTHROPIC_API_KEY set — the local engine is in use. Add a key to <code>.env</code> and restart to enable Claude; the local engine stays as automatic fallback."}</div></div>
          <div><b>Local OCR</b><div class="muted">${esc(health.ocr)}</div>
            <div class="faint" style="margin-top:4px">Scans are deskewed and contrast-normalised before OCR. Provider order: RapidOCR → Windows OCR → Tesseract.</div></div>
          <div><b>Decisions</b><div class="faint">Always deterministic rules over the extracted data — AI reads, rules decide. Same input + same policy = same decision.</div></div>
        </div></div>
        <div class="banner">${icon.info}<div>Try it: set <b>Unit-price tolerance</b> to <b>1</b>, save, then re-run the Bluestone freight invoice (+1.19%). It moves from approved to held for Procurement.</div></div>
      </div>
    </div>`;
  const rows = el.querySelector("#rows");
  rows.addEventListener("input", (e) => {
    const r = e.target.closest(".policy-row");
    if (r) r.querySelector(".changed").classList.remove("hidden");
  });
  el.querySelector("#save").addEventListener("click", async () => {
    const values = {};
    rows.querySelectorAll("[data-key]").forEach((inp) => {
      values[inp.dataset.key] = inp.type === "checkbox" ? inp.checked : inp.tagName === "SELECT" ? inp.value
        : inp.dataset.type === "int" ? parseInt(inp.value, 10) : parseFloat(inp.value);
    });
    try { const it = await api("/api/policy", { method: "PUT", body: values }); rows.innerHTML = it.map(row).join(""); toast("Policy saved — applies to the next run"); window.ledgerly.refreshStatus(); }
    catch (e) { toast(e.message, true); }
  });
  el.querySelector("#reset").addEventListener("click", async () => {
    const it = await api("/api/policy/reset", { method: "POST" });
    rows.innerHTML = it.map(row).join("");
    toast("Defaults restored");
  });
}

function row(p) {
  let input;
  if (p.type === "bool") input = `<label class="row"><input type="checkbox" data-key="${p.key}" ${p.value ? "checked" : ""}> Enabled</label>`;
  else if (p.key === "ai_engine") input = `<select data-key="${p.key}">${["auto", "claude", "local"].map((o) => `<option ${o === p.value ? "selected" : ""}>${o}</option>`).join("")}</select>`;
  else input = `<input type="number" step="any" data-type="${p.type}" data-key="${p.key}" value="${p.value}" style="width:100%">`;
  const changed = p.value !== p.default;
  return `<div class="policy-row"><div><b>${esc(p.label)}</b> <span class="changed ${changed ? "" : "hidden"}">modified</span>
    <div class="help">${esc(p.help)} <span class="faint">Default: ${esc(p.default)}</span></div></div><div>${input}</div></div>`;
}
