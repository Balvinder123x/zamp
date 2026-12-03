import { api, esc, money, compactINR, pct, when, statusPill, icon } from "../ui.js";

const SERIES = [
  { key: "APPROVED", label: "Approved", color: "var(--good)" },
  { key: "ON_HOLD", label: "On hold", color: "var(--warn)" },
  { key: "REJECTED", label: "Rejected", color: "var(--bad)" },
];

export async function render(el) {
  el.innerHTML = `
    <div class="page-head">
      <div><h1>Accounts Payable overview</h1>
      <p>Every invoice the process has handled — what it decided, why, and what it stopped.</p></div>
    </div>
    <div id="dash"><div class="empty"><span class="spinner"></span></div></div>`;
  let timer;
  const load = async () => {
    try {
      const d = await api("/api/dashboard");
      const runs = await api("/api/runs?limit=12");
      draw(el.querySelector("#dash"), d, runs);
    } catch (e) {
      el.querySelector("#dash").innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    }
  };
  await load();
  timer = setInterval(load, 5000);
  return () => clearInterval(timer);
}

function draw(root, d, runs) {
  const t = d.totals;
  if (!t.processed && !runs.length) {
    root.innerHTML = `
      <div class="card"><div class="card-body" style="padding:40px;text-align:center">
        <h2 style="font-size:18px">No invoices processed yet</h2>
        <p class="muted" style="max-width:520px;margin:8px auto 18px">Upload a vendor invoice, drop one into the inbox folder,
        or run the prepared scenarios to see the process work end to end.</p>
        <a class="btn primary" href="#/process">${icon.upload} Process an invoice</a>
      </div></div>`;
    return;
  }
  root.innerHTML = `
    <div class="grid g-6">
      ${kpi("Invoices processed", t.processed, `${t.in_queue ? t.in_queue + " in queue" : "all caught up"}`)}
      ${kpi("Touchless rate", pct(t.touchless_rate), `${t.auto_approved} auto-approved, no human touch`)}
      ${kpi("Value processed", compactINR(t.value_processed), "invoice totals, incl. GST")}
      ${kpi("Money protected", compactINR(t.value_protected), "duplicates, fraud, over-billing blocked", "hero")}
      ${kpi("Awaiting review", t.on_hold, `${t.rejected} rejected / returned`)}
      ${kpi("Avg. processing time", t.avg_seconds != null ? t.avg_seconds + " s" : "—", "invoice in → decision out")}
    </div>
    <div class="grid g-main" style="margin-top:16px">
      <div class="card">
        <div class="card-head"><h2>Decisions by day</h2><div class="spacer"></div>
          <div class="legend">${SERIES.map((s) => `<span><i style="background:${s.color}"></i>${s.label}</span>`).join("")}</div></div>
        <div class="card-body"><div class="chart" id="chart"></div></div>
      </div>
      <div class="card">
        <div class="card-head"><h2>Why invoices were stopped</h2></div>
        <div class="card-body">${reasons(d.reasons)}</div>
      </div>
    </div>
    <div class="grid g-2" style="margin-top:16px">
      <div class="card">
        <div class="card-head"><h2>Review queue</h2><span class="pill ON_HOLD">${d.review_queue.length}</span>
          <div class="spacer"></div><a href="#/review" class="small">Open queue →</a></div>
        <div class="card-body flush">${queue(d.review_queue)}</div>
      </div>
      <div class="card">
        <div class="card-head"><h2>Recent runs</h2><div class="spacer"></div><a href="#/runs" class="small">All runs →</a></div>
        <div class="card-body flush">${recent(runs)}</div>
      </div>
    </div>`;
  chart(root.querySelector("#chart"), d.series);
  root.querySelectorAll("tr[data-run]").forEach((tr) => tr.addEventListener("click", () => (location.hash = "#/runs/" + tr.dataset.run)));
}

function kpi(label, value, sub, cls = "") {
  return `<div class="card kpi ${cls}"><div class="label">${esc(label)}</div><div class="value">${esc(value)}</div>
          <div class="sub">${esc(sub)}</div></div>`;
}

function reasons(list) {
  if (!list.length) return `<div class="empty">Nothing stopped yet.</div>`;
  const max = Math.max(...list.map((r) => r.count));
  return list.map((r) => `
    <div class="hbar"><div title="${esc(r.reason)}" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(r.reason)}</div>
      <div class="track"><div class="fill" style="width:${(r.count / max) * 100}%"></div></div>
      <div class="right tnum">${r.count}</div></div>`).join("");
}

function queue(rows) {
  if (!rows.length) return `<div class="empty">Nothing waiting for a human. ${icon.check}</div>`;
  return `<table class="t"><thead><tr><th>Invoice</th><th>Why it's held</th><th>Owner</th><th class="num">Amount</th></tr></thead><tbody>
    ${rows.slice(0, 6).map((r) => `<tr class="click" data-run="${esc(r.run_id)}">
      <td><b>${esc(r.vendor_name || r.filename)}</b><div class="small faint mono">${esc(r.invoice_number || r.run_id)}</div></td>
      <td class="small">${esc((r.headline || "").replace(/^On hold — /, ""))}</td>
      <td class="small">${esc(r.route_to || "")}</td><td class="num">${money(r.total)}</td></tr>`).join("")}
  </tbody></table>`;
}

function recent(rows) {
  if (!rows.length) return `<div class="empty">No runs yet.</div>`;
  return `<table class="t"><tbody>
    ${rows.slice(0, 7).map((r) => `<tr class="click" data-run="${esc(r.run_id)}">
      <td><b>${esc(r.vendor_name || r.filename)}</b><div class="small faint">${esc(r.invoice_number || "")} · ${when(r.created_at)}</div></td>
      <td>${statusPill(r)}</td><td class="num">${money(r.total)}</td></tr>`).join("")}
  </tbody></table>`;
}

function chart(el, series) {
  const W = 640, H = 220, padL = 28, padB = 26, padT = 8;
  const max = Math.max(1, ...series.map((d) => d.APPROVED + d.ON_HOLD + d.REJECTED));
  const step = Math.max(1, Math.ceil(max / 4));
  const top = Math.ceil(max / step) * step;
  const y = (v) => padT + (H - padT - padB) * (1 - v / top);
  const bw = (W - padL) / series.length;
  const barW = Math.min(26, bw * 0.6);
  let svg = "";
  for (let v = 0; v <= top; v += step) {
    svg += `<line class="${v === 0 ? "baseline" : "gridline"}" x1="${padL}" x2="${W}" y1="${y(v)}" y2="${y(v)}"/>
            <text class="axis-label" x="${padL - 8}" y="${y(v) + 4}" text-anchor="end">${v}</text>`;
  }
  series.forEach((d, i) => {
    const cx = padL + bw * i + bw / 2;
    let acc = 0;
    const segs = SERIES.filter((s) => d[s.key] > 0);
    segs.forEach((s, j) => {
      const y0 = y(acc), y1 = y(acc + d[s.key]);
      const h = Math.max(0, y0 - y1 - (j < segs.length - 1 ? 2 : 0));
      const isTop = j === segs.length - 1;
      const r = isTop ? Math.min(4, h / 2, barW / 2) : 0;
      // rounded only at the data end (top), square at the baseline
      svg += `<path fill="${s.color}" d="M${cx - barW / 2},${y0} V${y0 - h + r} Q${cx - barW / 2},${y0 - h} ${cx - barW / 2 + r},${y0 - h}
              H${cx + barW / 2 - r} Q${cx + barW / 2},${y0 - h} ${cx + barW / 2},${y0 - h + r} V${y0} Z"/>`;
      acc += d[s.key];
    });
    if (i % 2 === series.length % 2 || series.length < 8) {
      const label = new Date(d.date + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" });
      svg += `<text class="axis-label" x="${cx}" y="${H - 6}" text-anchor="middle">${label}</text>`;
    }
    svg += `<rect class="hit" data-i="${i}" x="${padL + bw * i}" y="${padT}" width="${bw}" height="${H - padT - padB}"/>`;
  });
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Invoices decided per day, stacked by outcome">${svg}</svg>`;
  const tip = document.createElement("div");
  tip.className = "tooltip hidden";
  el.appendChild(tip);
  el.querySelectorAll(".hit").forEach((r) => {
    r.addEventListener("mousemove", (ev) => {
      const d = series[+r.dataset.i];
      const total = d.APPROVED + d.ON_HOLD + d.REJECTED;
      tip.innerHTML = `<div style="font-weight:600;margin-bottom:4px">${new Date(d.date + "T00:00:00").toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" })} · ${total} invoice${total === 1 ? "" : "s"}</div>` +
        SERIES.map((s) => `<div class="tt-row"><i style="background:${s.color}"></i>${s.label}<span style="margin-left:auto;padding-left:14px">${d[s.key]}</span></div>`).join("");
      const box = el.getBoundingClientRect();
      tip.style.left = ev.clientX - box.left + "px";
      tip.style.top = ev.clientY - box.top - 10 + "px";
      tip.classList.remove("hidden");
    });
    r.addEventListener("mouseleave", () => tip.classList.add("hidden"));
  });
}
