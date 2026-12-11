/* NSE AI Insights — polling, views, chat. No dependencies. */
const S = { data: null, timer: null, chatBusy: false };
const $ = (id) => document.getElementById(id);
const inr = (n) => (n === null || n === undefined || isNaN(n) ? "—" : Number(n).toLocaleString("en-IN", { maximumFractionDigits: 2 }));
const pct = (n) => (n === null || n === undefined || isNaN(n) ? "—" : `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`);
const cls = (n) => (n > 0 ? "up" : n < 0 ? "down" : "");
const fmtPrice = (x) => {
  if (!x || x.price == null) return "—";
  const cur = String(x.currency || "").toUpperCase();
  const sym = cur === "INR" ? "₹" : cur === "JPY" ? "¥" : cur === "GBP" ? "£" : cur === "HKD" ? "HK$" : cur === "USD" || cur === "" ? "$" : cur + " ";
  return sym + inr(x.price);
};

/* ---------- views ---------- */
const TITLES = { overview: "Market Overview", heatmap: "Heatmap", sectors: "Sectors", insights: "Insights", flow: "Flow", paper: "Paper" };
// Order-flow terminal, served same-origin through the backend proxy
// (/app/orderblock → the flow engine in this same repo/container).
// One address everywhere: laptop, LAN, Render, phone.
const FLOW_URL = "/app/orderblock";
function wireFlow() {
  const frame = $("flowFrame");
  if (frame && !frame.dataset.wired) {
    frame.dataset.wired = "1";
    frame.src = FLOW_URL;
    frame.addEventListener("load", () => {
      const st = $("flowStatus");
      if (st) st.textContent = "live tape";
    });
    frame.addEventListener("error", () => {
      const st = $("flowStatus");
      if (st) st.textContent = "terminal offline — start it on :4600";
    });
  }
  const open = $("flowOpen");
  if (open && !open.dataset.wired) {
    open.dataset.wired = "1";
    open.addEventListener("click", () => window.open(FLOW_URL, "_blank", "noopener"));
  }
}
S.screen = "all";
// theme: terminal (dark gold) · blush (light pastel, Tejaswini palette)
try {
  const saved = localStorage.getItem("nse-theme");
  if (saved) document.documentElement.dataset.theme = saved;
} catch {}
function paintThemeBtns() {
  document.querySelectorAll(".themes button").forEach((b) =>
    b.classList.toggle("on", b.dataset.theme === document.documentElement.dataset.theme));
}
document.querySelectorAll(".themes button").forEach((b) => {
  b.addEventListener("click", () => {
    document.documentElement.dataset.theme = b.dataset.theme;
    try { localStorage.setItem("nse-theme", b.dataset.theme); } catch {}
    paintThemeBtns();
  });
});
paintThemeBtns();
document.querySelectorAll("#screenChips button").forEach((b) => {
  b.addEventListener("click", () => {
    document.querySelectorAll("#screenChips button").forEach((x) => x.classList.remove("on"));
    b.classList.add("on");
    S.screen = b.dataset.screen;
    if (S.data) render(S.data);
  });
});
document.querySelectorAll("#nav button").forEach((b) => {
  b.addEventListener("click", () => {
    document.querySelectorAll("#nav button").forEach((x) => x.classList.remove("active"));
    b.classList.add("active");
    document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
    $("view-" + b.dataset.view).classList.add("active");
    if (b.dataset.view === "flow") wireFlow();
    if (b.dataset.view === "paper") fetchPaper(true);
  });
});

/* ---------- paper trading ---------- */
S.paperAt = 0;
async function fetchPaper(force) {
  const now = Date.now();
  if (!force && now - S.paperAt < 30000) return;
  S.paperAt = now;
  try {
    const r = await fetch("/api/paper", { cache: "no-store" });
    if (!r.ok) return;
    const d = await r.json();
    if (d && d.paper) renderPaper(d.paper);
  } catch { /* paper panel keeps last frame */ }
}
function paperCurve(ec) {
  const svg = $("paperCurve");
  if (!svg) return;
  const pts = (ec || []).filter((p) => p.e != null);
  if (pts.length < 2) { svg.innerHTML = ""; return; }
  const vs = pts.map((p) => p.e), lo = Math.min(...vs), hi = Math.max(...vs), rg = (hi - lo) || 1;
  const n = pts.length;
  const path = pts.map((p, i) => `${(i / (n - 1) * 596 + 2).toFixed(1)},${(116 - (p.e - lo) / rg * 108).toFixed(1)}`).join(" L");
  const up = pts[n - 1].e >= pts[0].e;
  svg.innerHTML = `<polyline points="${path}" fill="none" stroke="${up ? "#19E58C" : "#FF3B5C"}" stroke-width="2"/>`;
}
function renderPaper(p) {
  const s = p.summary || {}, cfg = p.config || {};
  const vt = p.veto || { kept_count: 0, avoided_count: 0, net_if_filtered: 0 };
  const note = $("paperNote");
  if (note) note.textContent = `${s.note || ""} · max ${cfg.max_trades_day}/day · ${cfg.max_open} open · costs in every fill · veto would have skipped ${vt.avoided_count || 0}, kept ${vt.kept_count || 0}`;
  const kpi = $("paperKpis");
  if (kpi) kpi.innerHTML = [
    ["Equity", "₹" + inr(s.equity), cls(s.total_pnl)],
    ["Total P&L", (s.total_pnl >= 0 ? "+" : "") + "₹" + inr(s.total_pnl), cls(s.total_pnl)],
    ["Today P&L", (s.day_pnl >= 0 ? "+" : "") + "₹" + inr(s.day_pnl), cls(s.day_pnl)],
    ["Net if filtered", (vt.net_if_filtered >= 0 ? "+" : "") + "₹" + inr(vt.net_if_filtered), cls(vt.net_if_filtered)],
    ["Max drawdown", (s.max_dd_pct || 0).toFixed(2) + "%", (s.max_dd_pct || 0) > 5 ? "down" : ""],
    ["Win rate", (p.win_rate_pct || 0).toFixed(1) + "%", ""],
    ["Expectancy/trade", "₹" + inr(p.expectancy_rs), cls(p.expectancy_rs)],
  ].map(([l, v, c]) => `<div class="card"><small>${l}</small><b class="${c}">${v}</b></div>`).join("");
  paperCurve(p.equity_curve);
  const sb = document.querySelector("#paperSetups tbody");
  if (sb) sb.innerHTML = (p.setups || []).length ? p.setups.map((t) =>
    `<tr><td>${esc(t.symbol)}</td><td>${esc(t.side)} ${esc(t.agree ?? "")}/${esc(t.total ?? "")} · ${t.strength}</td><td>₹${inr(t.ltp)}</td><td class="muted">${esc(t.buildup || "—")}</td><td>${esc(t.zone || "—")}</td><td>${t.dist === 0 ? "IN ZONE" : t.dist != null ? t.dist + "% away" : "—"}</td><td>${esc(t.ob_side || "—")}${t.ob_str ? ` ${t.ob_str}×` : ""}</td></tr>`).join("")
    : `<tr><td colspan="7" class="muted">No OB context right now — needs a live session.</td></tr>`;
  const sn = $("paperSetupN");
  if (sn) sn.textContent = `${(p.setups || []).length} zones`;
  const cn = $("paperClosedN");
  if (cn) cn.textContent = `${p.closed_count || (p.closed || []).length} total · latest ${(p.closed || []).length}`;
  const dn = $("paperDailyN");
  if (dn) dn.textContent = `${(p.daily || []).length} days`;
  const on = $("paperOpenN");
  if (on) on.textContent = `${(p.open || []).length} live`;
  const ob = document.querySelector("#paperOpen tbody");
  if (ob) ob.innerHTML = (p.open || []).length ? p.open.map((t) =>
    `<tr><td>${esc(t.symbol)}</td><td class="${t.direction === "LONG" ? "up" : "down"}">${t.direction}</td><td>${t.qty}</td><td>₹${inr(t.entry)}</td><td>₹${inr(t.last)}</td><td>₹${inr(t.stop)}</td><td>₹${inr(t.target)}</td><td class="${cls(t.unrealized)}">${t.unrealized >= 0 ? "+" : ""}₹${inr(t.unrealized)}</td><td>${t.r_multiple}R</td><td>${esc(t.agree || "")} · ${t.strength}</td><td class="muted">${esc(t.ob || "—")}</td><td class="muted">${t.would_veto ? "would skip" : "keep"}</td></tr>`).join("")
    : `<tr><td colspan="12" class="muted">No open positions — engine scans 09:30–14:30 on live tape.</td></tr>`;
  const fo = $("foldOpen");
  if (fo && (p.open || []).length) {
    try { if (localStorage.getItem("paper-foldOpen") === null) fo.open = true; } catch { fo.open = true; }
  }
  const cb = document.querySelector("#paperClosed tbody");
  if (cb) cb.innerHTML = (p.closed || []).length ? p.closed.map((t) =>
    `<tr><td>${esc(t.id)}</td><td>${esc(t.symbol)}</td><td class="${t.direction === "LONG" ? "up" : "down"}">${t.direction}</td><td>${t.qty}</td><td>₹${inr(t.entry)}</td><td>₹${inr(t.exit_price)}</td><td>${esc(t.exit)}</td><td class="${cls(t.pnl)}">${t.pnl >= 0 ? "+" : ""}₹${inr(t.pnl)}</td><td>₹${inr(t.fees)}</td><td class="muted">${esc(t.ob || "—")}</td><td class="muted">${t.would_veto ? "would skip" : "keep"}</td><td>${esc(t.closed_at || "")}</td></tr>`).join("")
    : `<tr><td colspan="12" class="muted">No closed trades yet.</td></tr>`;
  const db = document.querySelector("#paperDaily tbody");
  if (db) db.innerHTML = (p.daily || []).length ? p.daily.map((d) =>
    `<tr><td>${esc(d.date)}</td><td>${d.trades}</td><td>${d.wins}</td><td class="${cls(d.realized)}">${d.realized >= 0 ? "+" : ""}₹${inr(d.realized)}</td></tr>`).join("")
    : `<tr><td colspan="4" class="muted">No trading days yet.</td></tr>`;
  const rk = $("paperRisk");
  if (rk && document.activeElement !== rk) rk.value = ((cfg.risk_pct || 0.015) * 100).toFixed(1);
}
async function paperPost(url, body) {
  try {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    const d = await r.json();
    if (d && d.config && $("paperRisk")) $("paperRisk").value = ((d.config.risk_pct || 0.015) * 100).toFixed(1);
    fetchPaper(true);
  } catch { /* ignore */ }
}
const btnPS = $("paperSave"), btnPR = $("paperReset");
if (btnPS) btnPS.addEventListener("click", () => {
  const v = parseFloat(($("paperRisk") || {}).value);
  if (isFinite(v)) paperPost("/api/paper/config", { risk_pct: v / 100 });
});
if (btnPR) btnPR.addEventListener("click", () => { if (confirm("Reset the paper book to \u20B915,00,000? Trade history is cleared.")) paperPost("/api/paper/reset"); });

/* collapsible paper sections: remember state, auto-open live positions */
try {
  document.querySelectorAll("#view-paper details.fold").forEach((d) => {
    const saved = localStorage.getItem("paper-" + d.id);
    if (saved === "open") d.open = true;
    else if (saved === "shut") d.open = false;
    d.addEventListener("toggle", () => {
      try { localStorage.setItem("paper-" + d.id, d.open ? "open" : "shut"); } catch {}
    });
  });
} catch {}

/* ---------- polling ---------- */
async function poll() {
  try {
    const r = await fetch("/api/status", { cache: "no-store" });
    if (!r.ok) return;
    S.data = await r.json();
    render(S.data);
    const pv = $("view-paper");
    if (pv && pv.classList.contains("active")) fetchPaper(false);
  } catch { /* keep last frame on blips */ }
}
async function action(url) {
  try {
    const r = await fetch(url, { method: "POST" });
    if (r.ok) { S.data = await r.json().then((d) => d.status || d); render(S.data); }
  } catch {}
  poll();
}
const btnR = $("btnRefresh"), btnT = $("btnToggle");
if (btnR) btnR.addEventListener("click", () => action("/api/refresh"));
if (btnT) btnT.addEventListener("click", async () => {
  if (!S.data) return;
  await action(S.data.running ? "/api/stop" : "/api/start");
});

/* ---------- render ---------- */
function render(d) {
  const clock = d.market_clock || {};
  $("clockLine").textContent = `${clock.reason || ""} · ${clock.today || ""} ${new Date().toLocaleTimeString("en-IN")}${d.stale ? " · cached snapshot" : ""}`;
  const live = d.running && (clock.shouldStream !== false);
  $("livePill").classList.toggle("off", !live);
  $("liveText").textContent = live ? "Live" : d.running ? "Scheduled" : "Stopped";
  const btnT2 = $("btnToggle");
  if (btnT2) { btnT2.textContent = d.running ? "Stop" : "Start"; btnT2.className = d.running ? "btn danger" : "btn primary"; }

  const ins = d.insights || {};
  const sigOf = (s) => ((ins.sectors || []).find((x) => x.symbol === s) || {});
  const regime = ins.regime || "—";
  $("regimeMini").textContent = `REGIME · ${regime}`;
  const rn = $("regimeName");
  rn.textContent = regime;
  rn.className = regime === "RISK-ON" ? "bull" : regime === "RISK-OFF" ? "bear" : "neutral";
  $("regimeConf").textContent = ins.regimeConfidence != null ? `${ins.regimeConfidence}%` : "—";
  $("regimeBar").style.width = `${ins.regimeConfidence || 0}%`;

  // stat cards
  const rows = d.sector_rows || [];
  const avg = rows.length ? rows.reduce((a, r) => a + (r.percentChange || 0), 0) / rows.length : null;
  const vx = d.vix || {};
  $("statCards").innerHTML = [
    ["Sectors tracked", rows.length, ""],
    ["Avg sector move", avg == null ? "—" : pct(avg), cls(avg)],
    ["Breadth", ins.breadthPct != null ? `${ins.breadthPct >= 0 ? "+" : ""}${(ins.breadthPct * 100).toFixed(1)}%` : "—", cls(ins.breadthPct)],
    ["Advancing", ins.greenCount ?? "—", "up"],
    ["Declining", ins.redCount ?? "—", "down"],
    ["India VIX", vx.last != null ? inr(vx.last) : "—", cls(vx.percentChange)],
    ["NSE ticks", d.fetch_count ?? 0, ""],
  ].map(([l, v, c]) => `<div class="card"><small>${l}</small><b class="${c}">${v}</b></div>`).join("");

  // feed
  const feed = ins.feed || [];
  $("feed").innerHTML = feed.length
    ? feed.map((f) => `<div class="feed-item ${f.tone}"><time>${f.time}</time><p>${esc(f.text)}</p></div>`).join("")
    : `<div class="feed-item"><time>--:--</time><p>Loading market snapshot…</p></div>`;

  // order-flow snapshot strip (tredye engine top setups)
  const flow = d.flow || {};
  const flowAt = $("flowAt");
  if (flowAt) flowAt.textContent = flow.at ? `· live ${esc(flow.at)}` : "";
  const tops = flow.top || [];
  const strip = $("flowStrip");
  if (strip) {
    strip.innerHTML = tops.length ? tops.map((s, i) => {
      const chg = (s.change != null) ? ` (${s.change >= 0 ? "+" : ""}₹${inr(s.change)})` : "";
      return `<div class="fcard ${String(s.side || "").toLowerCase() === "bear" ? "down" : "up"}" data-flow="${i}">`
      + `<div class="fsym"><span>#${i + 1} ${esc(s.symbol)}</span><span class="verdict ${String(s.side || "").toLowerCase() === "bear" ? "bear" : "bull"}">${esc(s.side || "")}</span></div>`
      + `<div class="fp">${s.percentChange >= 0 ? "+" : ""}${Number(s.percentChange).toFixed(2)}%</div>`
      + `<div class="fmeta">₹${inr(s.last)}${chg} · ${esc(s.buildup || "")}<br>flow ${esc(s.flowAgree || "")} · setup <b>${s.setup ?? "—"}</b></div></div>`;
    }).join("") : `<p class="muted">Flow engine warming up…</p>`;
    strip.querySelectorAll(".fcard").forEach((el) => {
      el.addEventListener("click", () => {
        const v = document.querySelector('#nav button[data-view="flow"]');
        if (v) v.click();
      });
    });
  }

  // ticker tape (doubled for a seamless loop)
  const tapeItems = [...rows].sort((a, b) => (b.percentChange || 0) - (a.percentChange || 0))
    .map((r) => `<span>${esc(r.symbol)} <b class="${cls(r.percentChange)}">${pct(r.percentChange)}</b></span>`).join("");
  $("tapeTrack").innerHTML = tapeItems + tapeItems;

  // heatmap → flow terminal (funnel + dense tiles)
  S.flowSort = S.flowSort || "movers";
  const sel = $("flowSort");
  if (sel && !sel.dataset.wired) { sel.dataset.wired = "1"; sel.addEventListener("change", () => { S.flowSort = sel.value; if (S.data) render(S.data); }); }
  if (sel) sel.value = S.flowSort;
  const bullN = rows.filter((r) => (r.percentChange || 0) > 0).length;
  const bearN = rows.filter((r) => (r.percentChange || 0) < 0).length;
  const bnEl = $("bullN"), brEl = $("bearN");
  if (bnEl) bnEl.textContent = bullN;
  if (brEl) brEl.textContent = bearN;
  let ordered = [...rows];
  if (S.flowSort === "signal") ordered.sort((a, b) => ((sigOf(b.symbol).signal) || 0) - ((sigOf(a.symbol).signal) || 0));
  else if (S.flowSort === "weak") ordered.sort((a, b) => (a.percentChange || 0) - (b.percentChange || 0));
  else ordered.sort((a, b) => Math.abs(b.percentChange || 0) - Math.abs(a.percentChange || 0));
  const tiles = ordered.slice(0, 24);
  S._tiles = tiles.map((r) => ({ ...(sigOf(r.symbol)), ...r }));
  const piv = (t) => {
    if (t.high == null || t.low == null || t.last == null || t.high <= t.low) return null;
    const P = (t.high + t.low + t.last) / 3, H = t.high, L = t.low;
    return { P, R1: 2 * P - L, S1: 2 * P - H, R2: P + (H - L), S2: P - (H - L) };
  };
  const sparkPath = (pts, W, Hh) => {
    if (!pts || pts.length < 2) return "";
    const vs = pts.map((p) => p[1]);
    const mn = Math.min(...vs), mx = Math.max(...vs), rg = (mx - mn) || 1;
    return pts.map((p, i) => `${i === 0 ? "M" : "L"}${(i / (pts.length - 1) * W).toFixed(1)},${(Hh - 4 - (p - mn) / rg * (Hh - 10)).toFixed(1)}`).join(" ");
  };
  $("heatmap").innerHTML = S._tiles.map((t, i) => {
    const s = t.signal ?? 50, tone = t.tone || "neutral", vd = t.verdict || "NEUTRAL";
    const p = t.rangePos != null ? Math.round(t.rangePos * 100) : null;
    const zone = (p == null || t.high == null || t.low == null || t.high <= t.low) ? ""
      : `<div class="zone"><div class="zone-track"><i class="zone-fill" style="left:0%;width:${p}%"></i><i class="zone-now" style="left:calc(${p}% - 2px)"></i></div><div class="zone-scale"><span>L ₹${inr(t.low)}</span><span>H ₹${inr(t.high)}</span></div></div>`;
    const pv = piv(t);
    const pvHtml = pv ? `<div class="fpiv"><span>R1 <b>₹${inr(pv.R1)}</b></span><span>R2 <b>₹${inr(pv.R2)}</b></span><span>S1 <b>₹${inr(pv.S1)}</b></span><span>S2 <b>₹${inr(pv.S2)}</b></span><span class="rr">zone ₹${inr(t.low)}–₹${inr(t.high)}</span></div>` : "";
    const pts = (d.series || {})[t.symbol] || [];
    const col = (t.percentChange || 0) >= 0 ? "#3ddc84" : "#ff6b6b";
    const dAttr = sparkPath(pts, 260, 46);
    const spark = dAttr ? `<svg viewBox="0 0 260 46" preserveAspectRatio="none" style="width:100%;height:46px;display:block;margin:6px 0 2px"><path d="${dAttr}" fill="none" stroke="${col}" stroke-width="1.6" opacity="0.9"/></svg>` : "";
    return `<div class="ftile ${cls(t.percentChange)}" data-tile="${i}">`
      + `<div class="frow1"><span class="frank">#${i + 1}</span><span class="fsym">${esc(t.symbol)}</span><span class="verdict ${tone}">${vd}</span></div>`
      + `<div class="fpct">${pct(t.percentChange)}</div>`
      + `<div class="ltp" style="font:500 12px var(--mono);color:var(--dim)">₹${inr(t.last)} · Adv ${t.advances ?? 0} / Dec ${t.declines ?? 0} · sig ${s}</div>`
      + spark + zone + pvHtml + `</div>`;
  }).join("");
  wireInspector();

  // sectors table (with screen filters)
  let tableRows = [...rows].sort((a, b) => (b.percentChange || 0) - (a.percentChange || 0));
  const rangeTxt = (r) => {
    const s = sigOf(r.symbol);
    if (s.rangePos == null) return "—";
    const p = Math.round(s.rangePos * 100);
    return p >= 80 ? `near highs ${p}%` : p <= 20 ? `near lows ${p}%` : `mid ${p}%`;
  };
  if (S.screen === "leaders") tableRows = tableRows.filter((r) => (r.percentChange || 0) > 0);
  if (S.screen === "laggards") tableRows = tableRows.filter((r) => (r.percentChange || 0) < 0);
  if (S.screen === "signal") tableRows = tableRows.filter((r) => (sigOf(r.symbol).signal || 0) >= 55);
  $("sectorCount").textContent = `· ${tableRows.length}/${rows.length} sectors`;
  document.querySelector("#sectorTable tbody").innerHTML = tableRows.map((r) => {
      const s = sigOf(r.symbol);
      return `<tr><td>${esc(r.symbol)}</td><td>₹${inr(r.last)}</td><td class="${cls(r.percentChange)}">${pct(r.percentChange)}</td><td>${r.advances}</td><td>${r.declines}</td><td class="muted">${rangeTxt(r)}</td><td><span class="verdict ${s.tone || "neutral"}">${s.verdict || "—"}</span></td></tr>`;
    }).join("");

  // stock groups
  const groups = d.sector_stock_groups || [];
  $("stockGroups").innerHTML = groups.map((g) => `
    <div class="group"><h4>${esc(g.sector)} <span class="dir-${g.direction === "gain" ? "gain" : "loss"}">· ${g.direction === "gain" ? "▲ leaders" : "▼ laggards"}</span></h4>
    ${(g.stocks || []).map((s) => `<div class="stockrow"><span>${esc(s.symbol)}</span><span class="${cls(s.percentChange)}">₹${inr(s.current)} · ${pct(s.percentChange)}</span></div>`).join("") || `<p class="muted">No stocks right now.</p>`}
    </div>`).join("");

  // insights panels
  const row = (s) => `<div class="mrow"><div>${esc(s.symbol)}<small>Adv ${s.advances} · Dec ${s.declines}</small></div><b class="${cls(s.percentChange)}">${pct(s.percentChange)}</b></div>`;
  $("leaders").innerHTML = (ins.leaders || []).map(row).join("") || "<p class='muted'>—</p>";
  $("laggards").innerHTML = (ins.laggards || []).map(row).join("") || "<p class='muted'>—</p>";
  const bp = ins.breadthPct || 0;
  const gpct = Math.round(((bp + 1) / 2) * 100);
  // breadth donut + read
  let tA = 0, tD = 0, tU = 0;
  rows.forEach((r) => { tA += r.advances || 0; tD += r.declines || 0; tU += r.unchanged || 0; });
  const tT = tA + tD + tU || 1;
  const advShare = Math.round(tA / tT * 100);
  const C = 2 * Math.PI * 34;
  const seg = (frac, off, color) => `<circle cx="45" cy="45" r="34" fill="none" stroke="${color}" stroke-width="12" stroke-dasharray="${(frac * C).toFixed(1)} ${C.toFixed(1)}" stroke-dashoffset="${(-off * C).toFixed(1)}" transform="rotate(-90 45 45)" opacity="0.9"/>`;
  $("breadthBox").innerHTML = `
    <div class="donut-wrap">
      <svg width="90" height="90" viewBox="0 0 90 90">${seg(tA / tT, 0, "#3ddc84")}${seg(tD / tT, tA / tT, "#ff6b6b")}${seg(tU / tT, (tA + tD) / tT, "#5b6373")}<text x="45" y="50" text-anchor="middle" fill="var(--txt)" font-size="15" font-family="var(--mono)" font-weight="600">${advShare}%</text></svg>
      <div class="donut-legend"><div style="color:var(--green)">■ ${tA} advances</div><div style="color:var(--red)">■ ${tD} declines</div><div>■ ${tU} unchanged</div></div>
    </div>
    <div class="btrack"><i style="width:${gpct}% ;background:linear-gradient(90deg,#3ddc84,#38e1c6)"></i></div>
    <p>Breadth reads <b style="color:${bp >= 0 ? "var(--green)" : "var(--red)"}">${bp >= 0 ? "+" : ""}${(bp * 100).toFixed(1)}%</b> — ${ins.greenCount || 0} sectors advancing against ${ins.redCount || 0} declining. Participation ${Math.abs(bp) > 0.3 ? "is broad — the move has legs" : "is narrow — leadership is fragile"}.</p>`;

  // performance map (diverging bars)
  const pmax = Math.max(0.5, ...rows.map((r) => Math.abs(r.percentChange || 0)));
  $("perfMap").innerHTML = [...rows].sort((a, b) => (b.percentChange || 0) - (a.percentChange || 0)).slice(0, 14).map((r) => {
    const v = r.percentChange || 0, w = Math.abs(v) / pmax * 50;
    const fill = v >= 0
      ? `<i style="left:50%;width:${w}%;background:linear-gradient(90deg,#3ddc84,#38e1c6)"></i>`
      : `<i style="right:50%;width:${w}%;background:#ff6b6b"></i>`;
    return `<div class="perf-row"><span class="nm">${esc(r.symbol)}</span><span class="bar">${fill}</span><span class="vl ${cls(v)}">${pct(v)}</span></div>`;
  }).join("");

  // session sparklines (top 4 by |move| with series data)
  const series = d.series || {};
  const top4 = [...rows].sort((a, b) => Math.abs(b.percentChange || 0) - Math.abs(a.percentChange || 0)).slice(0, 4);
  $("sparks").innerHTML = top4.map((r) => {
    const pts = series[r.symbol] || [];
    let svg;
    if (pts.length > 1) {
      const vs = pts.map((p) => p[1]);
      const mn = Math.min(...vs), mx = Math.max(...vs), rg = (mx - mn) || 1;
      const step = 200 / (pts.length - 1);
      const dAttr = pts.map((p, i) => `${i === 0 ? "M" : "L"}${(i * step).toFixed(1)},${(44 - (p[1] - mn) / rg * 38).toFixed(1)}`).join(" ");
      const col = (r.percentChange || 0) >= 0 ? "#3ddc84" : "#ff6b6b";
      svg = `<svg width="100%" height="52" viewBox="0 0 200 52" preserveAspectRatio="none"><path d="${dAttr}" fill="none" stroke="${col}" stroke-width="2"/></svg>`;
    } else {
      svg = `<p class="muted" style="font-size:12px">Loading trend…</p>`;
    }
    return `<div class="spark"><h5>${esc(r.symbol)}<span class="${cls(r.percentChange)}">${pct(r.percentChange)}</span></h5>${svg}</div>`;
  }).join("");

  // AI briefings
  const briefs = d.briefings || [];
  $("briefings").innerHTML = briefs.length ? [...briefs].reverse().map((b) => renderBrief(b.text, b.at)).join("") : `<p class="muted" style="font-size:13px">No briefings yet today.</p>`;
  const bb = $("btnBrief");
  if (bb && !bb.dataset.wired) {
    bb.dataset.wired = "1";
    bb.addEventListener("click", async () => {
      bb.textContent = "Generating…"; bb.disabled = true;
      try { await fetch("/api/brief", { method: "POST" }); await poll(); }
      catch {}
      bb.textContent = "Generate now"; bb.disabled = false;
    });
  }

  // system status panel (product view — no internals)
  const m = d.mcp || {};
  const ms = d.mcp_snapshot || {};
  const liveFeed = d.running && (d.market_clock || {}).shouldStream !== false;
  $("mcpBox").innerHTML = `
    <div class="kv"><span>Market data</span><b>${liveFeed ? "● streaming" : "○ paused"}</b></div>
    <div class="kv"><span>Analytics engine</span><b>● active</b></div>
    <div class="kv"><span>AI analyst</span><b>${(d.chat || {}).online ? "● online" : "○ resting"}</b></div>
    <div class="kv"><span>Last sync</span><b>${ms.at || d.last_success_at || "—"}</b></div>`;

  // global markets (world indices, BTC, gold…)
  const g = d.global || {};
  const gitems = g.items || [];
  $("globalAt").textContent = g.at ? `· as of ${esc(g.at)}` : g.error ? "· updating…" : "";
  $("globalGrid").innerHTML = gitems.map((x) =>
    `<div class="gcard"><small>${esc(x.label)}</small><b>${esc(fmtPrice(x))}</b><span class="${cls(x.dayPct)}">${x.dayPct == null ? "—" : `${x.dayPct >= 0 ? "+" : ""}${x.dayPct.toFixed(2)}%`}</span></div>`
  ).join("") || `<p class="muted">World markets loading…</p>`;

  // levels in play — full day-range anatomy for trade planning
  const lvl = (ins.sectors || []).filter((s) => s.rangePos != null && s.high != null && s.low != null)
    .sort((a, b) => Math.abs((b.percentChange || 0)) - Math.abs((a.percentChange || 0))).slice(0, 8);
  $("levelsBox").innerHTML = lvl.map((s) => {
    const lo = s.low, hi = s.high, last = s.last, op = s.open;
    const p = Math.round(s.rangePos * 100);
    const oPos = op != null && hi > lo ? Math.min(100, Math.max(0, (op - lo) / (hi - lo) * 100)) : null;
    const offHigh = ((hi - last) / hi * 100).toFixed(1);
    const offLow = ((last - lo) / lo * 100).toFixed(1);
    const note = p >= 80 ? "hugging highs" : p <= 20 ? "near day lows" : "mid-range";
    const tone = p >= 80 ? "up" : p <= 20 ? "down" : "";
    const loX = Math.min(p, oPos == null ? p : Math.round(oPos));
    const hiX = Math.max(p, oPos == null ? p : Math.round(oPos));
    return `<div class="lvl-row"><span class="nm">${esc(s.symbol)} · <b class="${cls(s.percentChange)}">${pct(s.percentChange)}</b></span>`
      + `<span class="lvl-chart"><span class="lvl-bar"><i class="zone" style="left:${loX}%;width:${Math.max(hiX - loX, 1.5)}%"></i>`
      + (oPos == null ? "" : `<i class="open" style="left:calc(${Math.round(oPos)}% - 1px)"></i>`)
      + `<i class="dot" style="left:calc(${p}% - 2px)"></i></span>`
      + `<span class="lvl-scale"><em>L ₹${inr(lo)}</em><em>₹${inr(last)}</em><em>H ₹${inr(hi)}</em></span></span>`
      + `<span class="lvl-note"><b class="${tone}">${note}</b> · ${offHigh}% off high · ${offLow}% off low</span></div>`;
  }).join("") || `<p class="muted">Levels loading…</p>`;

  // latest AI briefing docked in the regime box
  const allBriefs = d.briefings || [];
  const hb = $("heroBrief");
  const latest = allBriefs.length ? allBriefs[allBriefs.length - 1] : null;
  if (latest && latest.text) {
    hb.hidden = false;
    hb.innerHTML = renderBrief(latest.text, latest.at);
  } else {
    hb.hidden = true;
    hb.innerHTML = "";
  }
  const c = d.chat || {};
  const cs = $("chatStatus");
  if (c.online) {
    cs.style.display = "";
    cs.textContent = "● online";
  } else {
    cs.style.display = "none";
  }
  $("chatProv").textContent = "Answers cite live market numbers.";
}

function esc(s) { return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }

function renderBrief(text, at) {
  const lines = String(text || "").split("\n").map((l) => l.trim()).filter(Boolean);
  let h = "";
  const items = [];
  let outlook = "";
  for (const ln of lines) {
    if (/^headline\s*:/i.test(ln)) h = esc(ln.replace(/^headline\s*:/i, "").trim());
    else if (/^outlook\s*:/i.test(ln)) outlook = esc(ln.replace(/^outlook\s*:/i, "").trim());
    else if (/^[-•]/.test(ln)) items.push(`<li>${esc(ln.replace(/^[-•]\s*/, ""))}</li>`);
    else items.push(`<li>${esc(ln)}</li>`);
  }
  return `<div class="brief"><time>${esc(at || "")}</time>`
    + (h ? `<div class="b-head">${h}</div>` : "")
    + (items.length ? `<ul>${items.join("")}</ul>` : "")
    + (outlook ? `<div class="b-out">${outlook}</div>` : "") + `</div>`;
}

/* ---------- visits (one count per session) ---------- */
(function visits() {
  const el = $("visitsProp");
  if (!el) return;
  let counted = null;
  try { counted = sessionStorage.getItem("nse-counted"); } catch { counted = "1"; }
  fetch(counted ? "/api/visits" : "/api/visit", { method: counted ? "GET" : "POST" })
    .then((r) => (r.ok ? r.json() : null))
    .then((d) => {
      if (d && typeof d.count === "number") {
        const s = d.count === 1 ? "visit" : "visits";
        el.textContent = `Property of Akshay Patil · ${d.count.toLocaleString("en-IN")} ${s}`;
        try { sessionStorage.setItem("nse-counted", "1"); } catch {}
      }
    })
    .catch(() => {});
})();

function wireInspector() {
  const hm = $("heatmap"), box = $("tileInspector");
  if (!hm || !box || hm.dataset.wired) return;
  hm.dataset.wired = "1";
  hm.addEventListener("mousemove", (e) => {
    const tile = e.target.closest(".ftile");
    if (!tile) { box.style.display = "none"; return; }
    const t = (S._tiles || [])[+tile.dataset.tile];
    if (!t) return;
    const rp = t.rangePos == null ? "—" : (t.rangePos >= 0.8 ? "hugging highs" : t.rangePos <= 0.2 ? "near day lows" : "mid-range");
    box.innerHTML = `<h4>${esc(t.symbol)}<span class="verdict ${t.tone || "neutral"}">${t.verdict || ""}</span></h4>`
      + `<div class="kv"><span>Last</span><b>₹${inr(t.last)}</b></div>`
      + `<div class="kv"><span>Day move</span><b class="${cls(t.percentChange)}">${pct(t.percentChange)}</b></div>`
      + (t.high != null ? `<div class="kv"><span>Range</span><b>₹${inr(t.low)} – ₹${inr(t.high)}</b></div>` : "")
      + `<div class="kv"><span>Position</span><b>${rp}</b></div>`
      + `<div class="kv"><span>Breadth</span><b>${t.advances ?? 0} adv / ${t.declines ?? 0} dec</b></div>`
      + `<div class="kv"><span>Signal</span><b>${t.signal ?? "—"}/100</b></div>`;
    box.style.display = "block";
    const pad = 16, w = 280, h = box.offsetHeight || 240;
    let x = e.clientX + 18, y = e.clientY - h / 2;
    if (x + w > window.innerWidth - pad) x = e.clientX - w - 18;
    y = Math.max(pad, Math.min(window.innerHeight - h - pad, y));
    box.style.left = x + "px";
    box.style.top = y + "px";
  });
  hm.addEventListener("mouseleave", () => { box.style.display = "none"; });
}

/* ---------- chat ---------- */
const CHIPS = [
  "Which sector has the strongest momentum right now?",
  "Is market breadth confirming the move?",
  "What is the current market regime?",
  "Show me the weakest sectors and why",
];
$("chatChips").innerHTML = CHIPS.map((q) => `<button type="button">${esc(q)}</button>`).join("");
document.querySelectorAll("#chatChips button").forEach((b) => b.addEventListener("click", () => { $("chatInput").value = b.textContent; send(); }));

function bubble(role, html) {
  $("chatEmpty")?.remove();
  const d = document.createElement("div");
  d.className = role === "user" ? "msg user" : "msg ai";
  if (role === "user") d.textContent = html; else d.innerHTML = html;
  $("chatMsgs").appendChild(d);
  $("chatBox").scrollTo({ top: $("chatBox").scrollHeight, behavior: "smooth" });
}
function md(t) {
  let h = esc(t);
  h = h.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  const lines = h.split("\n");
  let out = "", inList = false;
  for (const ln of lines) {
    if (/^\s*-\s+/.test(ln)) {
      if (!inList) { out += "<ul>"; inList = true; }
      out += `<li>${ln.replace(/^\s*-\s+/, "")}</li>`;
    } else {
      if (inList) { out += "</ul>"; inList = false; }
      out += ln.trim() ? `<p style="margin:0 0 6px">${ln}</p>` : "";
    }
  }
  if (inList) out += "</ul>";
  return out;
}
async function send() {
  const q = $("chatInput").value.trim();
  if (!q || S.chatBusy) return;
  S.chatBusy = true;
  $("chatInput").value = "";
  bubble("user", q);
  const ty = document.createElement("div");
  ty.className = "msg ai typing";
  ty.innerHTML = "<i></i><i></i><i></i>";
  $("chatMsgs").appendChild(ty);
  $("chatBox").scrollTo({ top: $("chatBox").scrollHeight });
  try {
    const r = await fetch("/api/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question: q }) });
    const d = await r.json();
    ty.remove();
    if (d.ok) bubble("ai", md(d.answer) + (d.mcp_symbols && d.mcp_symbols.length ? `<p style="color:var(--faint);font-size:11px;margin:8px 0 0">Based on live data for ${d.mcp_symbols.map(esc).join(", ")}</p>` : ""));
    else { const e = document.createElement("div"); e.className = "err"; e.textContent = d.error || "Ask AI unavailable."; $("chatMsgs").appendChild(e); }
  } catch {
    ty.remove();
    const e = document.createElement("div"); e.className = "err"; e.textContent = "Network error reaching Ask AI.";
    $("chatMsgs").appendChild(e);
  }
  S.chatBusy = false;
  $("chatBox").scrollTo({ top: $("chatBox").scrollHeight, behavior: "smooth" });
}
$("chatForm").addEventListener("submit", (e) => { e.preventDefault(); send(); });

/* floating assistant */
const fab = $("chatFab"), floatBox = $("chatFloat");
if (fab && floatBox) {
  fab.addEventListener("click", () => {
    floatBox.hidden = !floatBox.hidden;
    if (!floatBox.hidden) { setTimeout(() => $("chatInput").focus(), 50); poll(); }
  });
  $("chatClose").addEventListener("click", () => { floatBox.hidden = true; });
}

poll();
S.timer = setInterval(poll, 2000);
