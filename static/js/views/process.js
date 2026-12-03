import { api, esc, icon, toast, tagClass, decisionPill } from "../ui.js";

export async function render(el) {
  el.innerHTML = `
    <div class="page-head">
      <div><h1>Process invoices</h1>
      <p>Drop vendor invoices (PDF or scanned image). Each one runs through the full pipeline and gets a reasoned decision.</p></div>
    </div>
    <div class="grid g-main">
      <label class="dropzone" id="drop">
        ${icon.upload}
        <div class="big">Drop invoices here, or click to browse</div>
        <div class="muted small">PDF, PNG or JPG · up to 15 MB each · multiple files are processed in arrival order</div>
        <input type="file" id="file" multiple accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.webp" hidden>
      </label>
      <div class="card"><div class="card-body stack">
        <div><h3>Three ways in</h3>
          <p class="muted small" style="margin:6px 0 0">The same pipeline serves every channel; the run records which one was used.</p></div>
        <div class="small"><b>1 · Upload</b> — drag files onto this page.</div>
        <div class="small"><b>2 · AP mailbox</b> — save attachments into <code id="inbox-path">data/runtime/inbox/</code>; they are picked up within 2 seconds.</div>
        <div class="small"><b>3 · API</b> — <code>POST /api/runs</code> with <code>files=@invoice.pdf</code> (multipart) from any ERP or email hook.</div>
      </div></div>
    </div>

    <div class="row" style="margin:28px 0 12px">
      <div><h2>Prepared scenarios</h2>
      <p class="muted small" style="margin:2px 0 0">Realistic invoices from 9 fictional vendors — the happy path plus the edge cases this process is built for.</p></div>
      <div class="spacer"></div>
      <button class="btn" id="reset">${icon.reset} Reset demo data</button>
      <button class="btn" id="run-all">${icon.play} Run all scenarios</button>
    </div>
    <div class="samples" id="samples"><div class="empty"><span class="spinner"></span></div></div>`;

  const drop = el.querySelector("#drop");
  const input = el.querySelector("#file");
  ["dragenter", "dragover"].forEach((e) => drop.addEventListener(e, (ev) => { ev.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((e) => drop.addEventListener(e, (ev) => { ev.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (ev) => upload(ev.dataTransfer.files));
  input.addEventListener("change", () => upload(input.files));

  el.querySelector("#run-all").addEventListener("click", async () => {
    const r = await api("/api/samples/run-all", { method: "POST" });
    toast(`${r.run_ids.length} scenarios queued`);
    location.hash = "#/runs";
  });
  el.querySelector("#reset").addEventListener("click", async () => {
    if (!confirm("Reset the demo? This clears all runs, outbox and audit history, and restores the vendor master, POs and AP ledger to their original state. Policy settings are kept.")) return;
    try { await api("/api/admin/reset-demo", { method: "POST" }); toast("Demo data reset to seed state"); window.ledgerly.refreshStatus(); }
    catch (e) { toast(e.message, true); }
  });

  const samples = await api("/api/samples");
  el.querySelector("#samples").innerHTML = samples.map((s) => `
    <div class="card sample">
      <div class="row"><span class="tag ${tagClass(s.tag)}">${esc(s.tag)}</span><span class="faint small">${esc(s.vendor)}</span></div>
      <h3>${esc(s.title)}</h3>
      <p>${esc(s.story)}</p>
      <div class="watch"><b>Watch for:</b> ${esc(s.watch)}</div>
      <div class="foot">
        <span class="small faint">Expected</span> ${decisionPill(s.expected)}
        <div class="spacer"></div>
        <a class="btn sm ghost" href="/api/samples/${esc(s.id)}/file" target="_blank" rel="noopener">${icon.eye} View</a>
        <button class="btn sm primary" data-run="${esc(s.id)}">${icon.play} Run</button>
      </div>
    </div>`).join("");
  el.querySelectorAll("[data-run]").forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    try {
      const r = await api(`/api/samples/${b.dataset.run}/run`, { method: "POST" });
      location.hash = "#/runs/" + r.run_id;
    } catch (e) { toast(e.message, true); b.disabled = false; }
  }));

  async function upload(files) {
    if (!files || !files.length) return;
    const fd = new FormData();
    [...files].forEach((f) => fd.append("files", f));
    try {
      const r = await api("/api/runs", { method: "POST", body: fd });
      r.errors.forEach((e) => toast(`${e.file}: ${e.error}`, true));
      if (r.run_ids.length === 1) location.hash = "#/runs/" + r.run_ids[0];
      else if (r.run_ids.length) { toast(`${r.run_ids.length} invoices queued`); location.hash = "#/runs"; }
    } catch (e) { toast(e.message, true); }
  }
}
