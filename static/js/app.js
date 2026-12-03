// Ledgerly SPA: hash router + shell.
import { api, icon, esc } from "./ui.js";
import * as dashboard from "./views/dashboard.js";
import * as processView from "./views/process.js";
import * as runs from "./views/runs.js";
import * as run from "./views/run.js";
import * as data from "./views/data.js";
import * as policy from "./views/policy.js";
import * as lab from "./views/lab.js";
import * as outbox from "./views/outbox.js";

const NAV = [
  { section: "Operate" },
  { href: "#/", label: "Dashboard", icon: icon.home, match: /^\/?$/ },
  { href: "#/process", label: "Process invoices", icon: icon.upload, match: /^\/process/ },
  { href: "#/runs", label: "All runs", icon: icon.list, match: /^\/runs/ },
  { href: "#/review", label: "Review queue", icon: icon.inbox, match: /^\/review/, count: true },
  { section: "Configure" },
  { href: "#/data", label: "Master data", icon: icon.db, match: /^\/data/ },
  { href: "#/policy", label: "Policy & engine", icon: icon.sliders, match: /^\/policy/ },
  { href: "#/lab", label: "Scenario lab", icon: icon.flask, match: /^\/lab/ },
  { href: "#/outbox", label: "Outbox", icon: icon.mail, match: /^\/outbox/ },
];

const ROUTES = [
  [/^\/?$/, dashboard, "Dashboard"],
  [/^\/process$/, processView, "Process invoices"],
  [/^\/runs$/, runs, "All runs"],
  [/^\/review$/, runs, "Review queue", { review: true }],
  [/^\/runs\/([\w-]+)$/, run, "Run"],
  [/^\/data$/, data, "Master data"],
  [/^\/policy$/, policy, "Policy & engine"],
  [/^\/lab$/, lab, "Scenario lab"],
  [/^\/outbox$/, outbox, "Outbox"],
];

let cleanup = null;
let holdCount = 0;

function renderNav(path) {
  document.getElementById("nav").innerHTML = NAV.map((n) =>
    n.section ? `<div class="nav-label">${n.section}</div>`
      : `<a href="${n.href}" class="${n.match.test(path) ? "active" : ""}">${n.icon}<span>${n.label}</span>
         ${n.count && holdCount ? `<span class="count">${holdCount}</span>` : ""}</a>`).join("");
}

async function route() {
  const path = location.hash.replace(/^#/, "") || "/";
  if (cleanup) { try { cleanup(); } catch (_) {} cleanup = null; }
  renderNav(path);
  const view = document.getElementById("view");
  for (const [re, mod, title, extra] of ROUTES) {
    const m = path.match(re);
    if (m) {
      document.getElementById("crumbs").innerHTML = `Brightline Retail · Accounts Payable / <b>${esc(title === "Run" ? m[1] : title)}</b>`;
      view.innerHTML = "";
      window.scrollTo(0, 0);
      cleanup = (await mod.render(view, { id: m[1], ...(extra || {}) })) || null;
      return;
    }
  }
  view.innerHTML = `<div class="empty">Page not found. <a href="#/">Back to dashboard</a></div>`;
}

async function refreshStatus() {
  try {
    const [h, q] = await Promise.all([api("/api/health"), api("/api/runs?status=ON_HOLD")]);
    holdCount = q.length;
    renderNav(location.hash.replace(/^#/, "") || "/");
    const claude = h.extraction_engine.startsWith("Claude");
    document.getElementById("engine-status").innerHTML = `
      <div>Extraction engine</div>
      <div class="engine">${claude ? icon.zap : icon.shield}<span>${esc(h.extraction_engine)}</span></div>
      <div style="margin-top:6px">Local OCR</div>
      <div class="engine">${icon.eye}<span>${esc(h.ocr.split(" (")[0])}</span></div>
      <div style="margin-top:8px;color:#64748b">v${esc(h.version)}</div>`;
  } catch (e) {
    document.getElementById("engine-status").textContent = "Server unreachable";
  }
}

window.addEventListener("hashchange", route);
window.ledgerly = { refreshStatus };
route();
refreshStatus();
setInterval(refreshStatus, 8000);
