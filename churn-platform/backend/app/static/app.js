"use strict";
/* Churn Prediction System: front end. Pages: Dashboard, Train, Predict, Review & approve, Offers & reasons, Ask the AI, Models, Audit log, Settings. */
const API = (window.CHURN_API || "") + "/api";
const $ = (s, r = document) => r.querySelector(s);
const sleep = ms => new Promise(r => setTimeout(r, ms));
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const n0 = v => Number(v).toLocaleString();
const when = t => t ? new Date(t).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "";
const store = (k, v) => { try { if (v === undefined) return localStorage.getItem(k); v === null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch (e) { return null; } };
const IN_APP = !!window.AndroidBridge;
let TOKEN = store("churn_token") || "", ME = null, AUTHCFG = {}, A = { mode: "login" };
const S = { page: "dash", pred: store("churn_pred") || null, rows: [], sel: new Set(), fl: { level: "All", plan: "All", q: "" }, oq: "", last: null };
const ST = { models: [], datasets: [], runs: [], ai: { configured: false }, cfg: null };
const ACT = {}, PAGES = {};

const NICE = { tenure_months: "Customer tenure", payment_issues: "Payment problems", logins_30d: "Service usage", support_contacts: "Support contacts", monthly_charges: "Monthly charges" };
const nice = f => NICE[f] || String(f).replace(/^plan=/, "Plan: ").replace(/=/g, ": ").replace(/_/g, " ").replace(/^./, c => c.toUpperCase());
const risk = l => `<span class="badge ${esc(l)}">${esc(l)}</span>`;
const bar = (l, n, w, c) => `<div class="bar"><span title="${esc(l)}">${esc(l)}</span><i style="width:${Math.max(w, 1)}%;background:${c}"></i><em>${esc(n)}</em></div>`;
const kpi = (l, v, s = "") => `<div class="card kpi"><span>${l}</span><b>${v}</b><small>${s}</small></div>`;

/* ---------- basics ---------- */
function toast(msg, err) {
  const t = $("#toast"); t.textContent = msg; t.className = "toast" + (err ? " err" : ""); t.hidden = false;
  clearTimeout(toast.t); toast.t = setTimeout(() => (t.hidden = true), err ? 7000 : 3500);
}
async function api(path, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  if (TOKEN) headers["Authorization"] = "Bearer " + TOKEN;
  if (opts.json !== undefined) { opts.body = JSON.stringify(opts.json); headers["Content-Type"] = "application/json"; opts.method = opts.method || "POST"; }
  const r = await fetch(API + path, { ...opts, headers });
  if (r.status === 401 && !opts.noauth) { signedOut("Please sign in again."); throw new Error("Please sign in to continue."); }
  if (!r.ok) {
    let d = r.statusText;
    try { const j = await r.json(); d = typeof j.detail === "string" ? j.detail : "Something went wrong. Please try again."; } catch (e) { /* keep status text */ }
    throw new Error(d);
  }
  return opts.raw ? r : r.json();
}
const guard = fn => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message || String(e), true); } };
async function download(path, name) {
  const r = await api(path, { raw: true });
  if (window.AndroidBridge) { window.AndroidBridge.saveFile(name, await r.text()); return; }
  const b = await r.blob(), a = document.createElement("a"); a.href = URL.createObjectURL(b); a.download = name; a.click(); URL.revokeObjectURL(a.href);
}
function openDlg(html) { const d = $("#dlg"); d.innerHTML = html; d.onclick = e => { if (e.target === d) d.close(); }; if (!d.open) d.showModal(); return d; }
const closeDlg = () => { const d = $("#dlg"); if (d.open) d.close(); };
function confirmDlg(title, html, ok = "OK") {
  return new Promise(res => {
    const d = openDlg(`<div class="dh"><h3>${esc(title)}</h3></div><div class="db">${html}</div><div class="df"><button class="btn ghost" data-dlg="0">Cancel</button><button class="btn danger" data-dlg="1">${esc(ok)}</button></div>`);
    d.onclick = e => { const b = e.target.closest("[data-dlg]"); if (!b) return; d.onclick = null; d.close(); res(b.dataset.dlg === "1"); };
    d.oncancel = () => res(false);
  });
}
/* poll a background run, showing the live agent steps */
async function waitRun(id, box, label) {
  const t0 = Date.now();
  for (;;) {
    const run = await api("/runs/" + id);
    if (!["Queued", "Running"].includes(run.state)) return run;
    if (box) box.innerHTML = `<p><span class="spin"></span> <b>${esc(label)}</b> <span class="note">${Math.round((Date.now() - t0) / 1000)} s</span></p>` +
      `<div class="stepline">${(run.steps || []).map(s => `<span class="${esc(s.status)}">${s.status === "done" ? "✓" : s.status === "failed" ? "✕" : "…"} ${esc(s.agent)}${s.detail ? " · " + esc(s.detail) : ""}</span>`).join("")}</div>`;
    await sleep(1100);
  }
}

/* ---------- sign in, register, codes ---------- */
function signedOut(note = "") {
  TOKEN = ""; ME = null; store("churn_token", null); store("churn_pred", null);
  Object.assign(S, { pred: null, rows: [], sel: new Set(), page: "dash" }); closeDlg(); authScreen("login", { note });
}
function authScreen(mode = "login", extra = {}) {
  A = { mode, ...extra };
  const reg = mode === "register", em = A.email || "";
  const err = `<p id="aerr" class="${A.note ? "warn" : "err"}" role="alert">${esc(A.note || "")}</p>`;
  let form;
  if (mode === "code") {
    form = `<h2>Check your email</h2><p class="mut" style="margin:4px 0 0">We sent a 6-digit code to <b>${esc(A.email)}</b>. It works for 10 minutes. Look in your spam folder if you do not see it.</p>
      <label class="f" for="a_code">6-digit code</label><input type="text" id="a_code" inputmode="numeric" autocomplete="one-time-code" maxlength="6" required>
      ${A.purpose === "reset" ? `<label class="f" for="pw">Choose a new password (at least 8 characters)</label><input type="password" id="pw" minlength="8" autocomplete="new-password" required>` : ""}
      ${err}<button class="btn full" id="abtn">Continue</button><p class="note"><a href="#" data-act="resendCode">Send a new code</a> · <a href="#" data-act="authMode" data-mode="login">Back to sign in</a></p>`;
  } else if (mode === "forgot") {
    form = `<h2>Forgot your password?</h2><p class="mut" style="margin:4px 0 0">Enter your email and we will send you a code so you can choose a new password.</p>
      <label class="f" for="em">Email</label><input type="email" id="em" required autocomplete="email" value="${esc(em)}">${err}<button class="btn full" id="abtn">Send me a code</button>
      <p class="note"><a href="#" data-act="authMode" data-mode="login">Back to sign in</a></p>`;
  } else {
    form = `<div class="tabs"><a href="#" class="${reg ? "" : "on"}" data-act="authMode" data-mode="login">Sign in</a>${AUTHCFG.signup_open === false ? "" : `<a href="#" class="${reg ? "on" : ""}" data-act="authMode" data-mode="register">Register company</a>`}</div>
      <h2>${reg ? "Create your company workspace" : "Welcome back"}</h2><p class="mut" style="margin:4px 0 0">${reg ? "Your data, models and results stay private to your workspace." : "Sign in with your email and password."}</p>
      ${reg ? `<label class="f" for="co">Company name</label><input type="text" id="co" required autocomplete="organization" maxlength="80">` : ""}
      <label class="f" for="em">Email</label><input type="email" id="em" required autocomplete="email" value="${esc(em)}">
      <label class="f" for="pw">Password ${reg ? "(at least 8 characters)" : ""}</label><input type="password" id="pw" required minlength="${reg ? 8 : 1}" autocomplete="${reg ? "new-password" : "current-password"}">
      ${err}<button class="btn full" id="abtn">${reg ? "Create workspace" : "Sign in"}</button>
      ${!reg && AUTHCFG.email_codes ? `<p class="note"><a href="#" data-act="forgot">Forgot password?</a></p>` : ""}`;
  }
  $("#root").innerHTML = `<div class="auth"><section class="hero"><span class="pill">AGENTIC AI PLATFORM</span><h1>Churn Prediction System</h1>
    <p>Learn from your own customer history, find who is about to leave and why, and get a ready-to-send email draft for each customer, all in one private workspace.</p>
    <div class="feat"><div><b>🔒 Private per company</b>Your data, models and logs are never shared</div><div><b>🧠 Best-model search</b>8 algorithms and ensembles compete on your data</div>
    <div><b>✨ Groq AI with a safe fallback</b>Smart column matching and writing, and it still works without a key</div><div><b>🧭 Schema check + general AI</b>A different file layout? The AI matches the columns and carries on</div>
    <div><b>🎯 Plan-aware offers</b>Matched to plan, risk and churn driver</div><div><b>📜 Explained audit log</b>Every action described in plain language</div></div>
    <p class="foot">Customers are never emailed by this app: you read, edit and send each draft yourself.</p></section>
    <section class="authbox"><div style="width:100%;max-width:420px">${AUTHCFG.storage_warning ? `<div class="callout bad" role="alert"><p><b>⚠ Accounts will not be kept on this server.</b></p><p class="note">${esc(AUTHCFG.storage_warning)}</p></div>` : ""}<form id="authform" data-mode="${esc(mode)}">${form}</form></div></section></div>`;
  const f = $("#authform input"); if (f) f.focus();
}
async function doAuth(mode) {
  const v = id => ($(id) ? $(id).value : ""), btn = $("#abtn"), email = (A.email || v("#em")).trim();
  btn.disabled = true;
  try {
    let r;
    if (mode === "forgot") { await api("/auth/code", { json: { email, purpose: "reset" }, noauth: true }); return authScreen("code", { email, purpose: "reset" }); }
    if (mode === "code") {
      r = A.purpose === "reset" ? await api("/auth/reset", { json: { email, code: v("#a_code"), password: v("#pw") }, noauth: true })
        : await api("/auth/verify", { json: { email, code: v("#a_code") }, noauth: true });
    } else if (mode === "register") r = await api("/auth/signup", { json: { email, password: v("#pw"), name: v("#co").trim() }, noauth: true });
    else r = await api("/auth/login", { json: { email, password: v("#pw") }, noauth: true });
    if (r.verify_required) return authScreen("code", { email: r.email, purpose: "verify" });
    await signedIn(r);
  } catch (e) { const el = $("#aerr"); if (el) { el.className = "err"; el.textContent = e.message; } btn.disabled = false; }
}
async function signedIn(r) {
  TOKEN = r.token; ME = r.user; store("churn_token", TOKEN); S.pred = null; store("churn_pred", null); S.page = "dash"; await boot();
}
ACT.authMode = el => authScreen(el.dataset.mode);
ACT.forgot = () => authScreen("forgot", { email: ($("#em") || {}).value || "" });
ACT.resendCode = guard(async () => { await api("/auth/code", { json: { email: A.email, purpose: A.purpose }, noauth: true }); toast("A new code is on its way."); });
ACT.signOut = () => signedOut();
ACT.reload = () => (ME ? go(S.page) : location.reload());

/* ---------- shell ---------- */
const NAV = [["dash", "📊", "Dashboard"], ["train", "🧠", "Train model"], ["predict", "🔮", "Predict"], ["review", "✅", "Review & approve"],
  ["offers", "🎯", "Offers & reasons"], ["ask", "💬", "Ask the AI"], ["models", "📦", "Models"], ["audit", "📜", "Audit log"], ["settings", "⚙️", "Settings"]];
const activeModel = () => ST.models.find(m => m.active) || ST.models[0] || null;
const scored = () => ST.runs.filter(r => r.state === "Completed");
async function refresh() {
  [ST.models, ST.datasets, ST.runs, ST.ai] = await Promise.all([api("/models"), api("/datasets"), api("/runs?kind=predict"), api("/ai/status").catch(() => ({ configured: false }))]);
  if (!S.pred || !ST.runs.some(r => r.id === S.pred && r.state === "Completed")) S.pred = (scored()[0] || {}).id || null;
  store("churn_pred", S.pred);
}
async function boot() {
  try { ME = await api("/auth/me"); await refresh(); }
  catch (e) { if (!TOKEN) return authScreen("login"); $("#root").innerHTML = `<div class="content"><div class="card"><h3>Cannot reach the server</h3><p class="mut">${esc(e.message)}</p><button class="btn" data-act="reload">Try again</button></div></div>`; return; }
  $("#root").innerHTML = `<div class="app"><aside class="sb" id="sb" aria-label="Sidebar"></aside><div class="main"><div class="top"><h2 id="ttl"></h2><span class="mut" id="mdl"></span></div><div id="warnbar"></div><div class="content" id="pg" tabindex="-1"></div></div></div>`;
  go(S.page);
}
function drawShell(p) {
  const hasModel = ST.models.length > 0;
  $("#sb").innerHTML = `<div class="brand"><div class="logo">📈</div><b>Churn Prediction<br>System</b></div>` +
    NAV.map(n => `<button class="nav ${n[0] === p ? "on" : ""}" data-go="${n[0]}" ${n[0] === p ? 'aria-current="page"' : ""}><span class="ic">${n[1]}</span>${n[2]}${!hasModel && ["predict", "review", "offers", "ask"].includes(n[0]) ? "<small>train first</small>" : ""}</button>`).join("") +
    `<div class="who"><b>${esc(ME.name)}</b><span class="mut">${esc(ME.email)} · ${esc(ME.role)}</span><br><a href="#" data-act="signOut">Sign out</a></div>`;
  $("#ttl").textContent = NAV.find(n => n[0] === p)[2];
  $("#warnbar").innerHTML = AUTHCFG.storage_warning ? `<div class="callout bad" role="alert" style="margin:12px 32px 0"><p><b>⚠ Temporary storage:</b> ${esc(AUTHCFG.storage_warning)}</p></div>` : "";
  const m = activeModel(), mt = (m && m.metrics) || {}, h = mt.held_out && mt.held_out[mt.selected];
  $("#mdl").innerHTML = m ? (h ? `Active model: <b>${esc(m.name)}</b> · ${esc(mt.selected.replace(/_/g, " "))} · AUC ${h.roc_auc}` : `Active model: <b>${esc(m.name)}</b> · <span class="warn">rules only</span>`) : `<span class="warn">No trained model yet</span>`;
}
async function go(p) {
  if (!ME) return;
  if (!PAGES[p]) p = "dash";
  S.page = p; location.hash = "#" + p;
  try { await refresh(); drawShell(p); window.scrollTo(0, 0); await PAGES[p](); }
  catch (e) { drawShell(p); $("#pg").innerHTML = `<div class="card"><h3>Something went wrong</h3><p class="err">${esc(e.message)}</p><button class="btn" data-act="reload">Try again</button></div>`; }
}
window.addEventListener("hashchange", () => { const p = location.hash.slice(1); if (ME && PAGES[p] && p !== S.page) go(p); });

/* ---------- shared pieces ---------- */
const needModel = () => `<div class="card"><h3>Train a model first</h3><p class="mut">The app needs to learn from your past customers before it can check current ones.</p><button class="btn" data-go="train">Go to Train model</button></div>`;
const needRun = () => `<div class="card"><h3>No predictions yet</h3><p class="mut">Check your current customers first; the results appear here.</p><button class="btn" data-go="predict">Go to Predict</button></div>`;
function picker() {
  const L = scored(), dn = id => (ST.datasets.find(d => d.id === id) || {}).name || "file";
  return `<div class="card" style="padding:12px 16px;display:flex;gap:12px;align-items:center;flex-wrap:wrap"><b>Prediction run</b>
    <select id="runpick" aria-label="Prediction run" style="max-width:520px">${L.map(r => `<option value="${esc(r.id)}" ${r.id === S.pred ? "selected" : ""}>${esc(dn(r.dataset_id))} · ${esc(String(r.created).slice(0, 16).replace("T", " "))}${r.result && r.result.general_ai ? " · general AI" : ""}</option>`).join("")}</select></div>`;
}
async function loadRows() {
  S.rows = [];
  if (!S.pred) return;
  const pull = async path => { let out = [], off = 0, total = 1; while (off < total && off < 3000) { const r = await api(`${path}?limit=500&offset=${off}`); out = out.concat(r.items); total = r.total; off += 500; } return out; };
  const [cust, offs] = await Promise.all([pull(`/predictions/${S.pred}/customers`), pull(`/predictions/${S.pred}/offers`)]);
  const om = Object.fromEntries(offs.map(o => [o.customer_id, o]));
  S.rows = cust.map(c => ({ ...c, offer: om[c.customer_id] || null }));
}
const factorChips = fs => (fs || []).map(f => `<span class="chip">${f.direction === "high" || f.direction === "is" ? "▲" : "▼"} ${esc(nice(f.feature))}</span>`).join("") || `<span class="mut">No dominant factor</span>`;
const plain = s => String(s || "").replace(/\s*\(score [\d.]+\)/g, "").replace(/_/g, " ");
function generalNote(g) {
  if (!g) return "";
  const map = (g.mapping || []).length ? `<div class="tw" style="margin-top:8px"><table class="mapt"><tr><th>Your column</th><th>Model column</th><th>Matched by</th><th>Confidence</th></tr>${g.mapping.map(m => `<tr><td>${esc(m.file_column)}</td><td>${esc(m.model_column)}</td><td>${esc(m.by)}</td><td>${Math.round(m.confidence * 100)}%</td></tr>`).join("")}</table></div>` : "";
  return `<div class="callout warn"><p><b>✨ Scored with the general AI.</b> ${esc(g.summary || "")}</p>${map}</div>`;
}
/* ---------- dashboard ---------- */
PAGES.dash = async () => {
  const m = activeModel();
  if (!S.pred) {
    return $("#pg").innerHTML = `<div class="card"><h3>Get started</h3><div class="steps">
      <div class="stp"><div><b>Train on your history</b><br><span class="mut">Upload past customers <u>with</u> a churn column. Eight algorithms compete and the most accurate is kept for your company.</span><br><button class="btn sm" style="margin-top:8px" data-go="train">Go to Train model</button></div></div>
      <div class="stp"><div><b>Predict current customers</b><br><span class="mut">Upload current customers <u>without</u> the churn column. If the columns differ from your training file, the app tells you exactly what is different and the general AI can still score them.</span><br><button class="btn sm ghost" style="margin-top:8px" data-go="predict">Go to Predict</button></div></div>
      <div class="stp"><div><b>Review, edit and approve</b><br><span class="mut">Read the reasons, edit the email draft written for each customer at risk, and send it yourself. Nothing is ever emailed to customers by this app.</span></div></div></div>
      <p>${m ? `Your active model: <b>${esc(m.name)}</b>` : `<span class="warn">No trained model yet. Start with step 1.</span>`}</p></div>`;
  }
  const run = await api("/runs/" + S.pred), res = run.result || {}, d = res.dashboard, n = d.customers_scored;
  const a = d.high / n * 100, b = a + d.medium / n * 100, mm = d.model.metrics || {}, mx = Math.max(...d.score_hist, 1), pm = Math.max(...d.by_plan.map(p => p.avg_score), .01);
  const rev = /^[\d,.]+/.exec(d.revenue_at_risk || ""), al = res.alerts || {}, pf = res.performance, au = res.automation || {}, dr = d.drift || {};
  const tn = al.team_notification || {}, hh = mm.held_out && mm.held_out[mm.selected];
  const ai = d.ai_summary;
  $("#pg").innerHTML = picker() + generalNote(res.general_ai) +
    `<div class="grid g4">${kpi("Customers scored", n0(n))}${kpi("High risk", n0(d.high), ((d.high / n) * 100).toFixed(0) + "% of customers")}${kpi("Average churn score", d.avg_score, "≈ expected churn share")}${kpi("Revenue at risk", rev ? n0(Number(rev[0].replace(/,/g, ""))) : "n/a", rev ? "estimate: monthly value of high-risk customers" : esc(d.revenue_at_risk))}</div>
    <div class="card"><h3>💡 Business insights <span class="mut" style="font-weight:400">· domain: ${esc(d.domain)}</span></h3><ul style="margin:0;padding-left:20px;line-height:1.9">${d.insights.map(i => `<li>${esc(i)}</li>`).join("")}</ul>
      ${ai ? `<h3 style="margin-top:16px">✨ AI summary <span class="mut" style="font-weight:400">· ${esc(ai.provider)}</span></h3><ul style="margin:0;padding-left:20px;line-height:1.8">${ai.insights.map(i => `<li>${esc(i)}</li>`).join("")}</ul><p class="note" style="margin-bottom:0"><b>Next:</b> ${ai.next_actions.map(esc).join(" · ")}</p>` : ""}</div>
    <div class="grid g3"><div class="card"><h3>Risk mix</h3><div class="donut" style="background:conic-gradient(var(--red) 0 ${a}%,var(--amb) ${a}% ${b}%,var(--grn) ${b}% 100%)"><div><span><b>${n0(n)}</b>customers</span></div></div>
      <div style="margin-top:14px">${bar("High", d.high, d.high / n * 100, "var(--red)")}${bar("Medium", d.medium, d.medium / n * 100, "var(--amb)")}${bar("Low", d.low, d.low / n * 100, "var(--grn)")}</div></div>
      <div class="card"><h3>Churn by plan (avg. score)</h3>${d.by_plan.map(p => bar(`${p.plan} (${p.customers})`, p.avg_score, p.avg_score / pm * 90, "linear-gradient(90deg,var(--teal),var(--vio))")).join("")}</div>
      <div class="card"><h3>Score distribution</h3><div style="display:flex;align-items:flex-end;gap:4px;height:130px">${d.score_hist.map((v, i) => `<div title="${(i / 10).toFixed(1)}–${((i + 1) / 10).toFixed(1)}: ${v} customers" style="flex:1;height:${v / mx * 100}%;min-height:3px;border-radius:4px 4px 0 0;background:linear-gradient(var(--vio),var(--teal))"></div>`).join("")}</div><div class="mut" style="font-size:12px;display:flex;justify-content:space-between"><span>0.0 low risk</span><span>1.0 high risk</span></div></div></div>
    <div class="grid g2"><div class="card"><h3>Top churn drivers (high-risk customers)</h3>${d.top_factors.map(f => bar(nice(f[0]), f[1], f[1] / d.top_factors[0][1] * 90, "var(--red)")).join("") || "–"}</div>
      <div class="card"><h3>Model health & data quality</h3><p style="margin-top:0">Model <b>${esc(d.model.version)}</b> (${esc(d.model.mode.replace(/_/g, " "))}) · drift: <b class="${dr.status === "stable" ? "ok" : "warn"}">${esc(dr.status)}</b><br><span class="mut">${esc(dr.recommendation || "")}${dr.moved_features && dr.moved_features.length ? " Shifted most: " + dr.moved_features.map(f => esc(nice(f.feature))).join(", ") + "." : ""}</span></p>
        ${hh ? `<p>Best: <b>${esc(mm.selected.replace(/_/g, " "))}</b> · accuracy ${hh.accuracy} · recall ${hh.recall} · ROC-AUC ${hh.roc_auc}</p>` : `<p class="warn">${esc(mm.note || "Scores are rule-based estimates and are not validated.")}</p>`}
        <p class="mut" style="margin-bottom:0">${n0(d.quality.records)} records · ${n0(d.quality.missing_values)} missing values handled · ${d.quality.n_features} features${d.quality.log.length ? " · " + esc(d.quality.log.join("; ")) : ""}</p></div></div>
    <div class="grid g3"><div class="card"><h3>🔔 Alerts</h3><div class="stat"><span>Customers at or above ${al.threshold}</span><b>${n0(al.at_risk_count || 0)}</b></div>
        <p class="note">${tn.sent ? (tn.mode === "dry_run" ? "A summary was saved to the outbox (add the SMTP password to really send it)." : `A summary was emailed to ${esc(tn.to)}.`) : `No summary email: ${esc(tn.reason || "not available")}.`}</p>
        ${(al.items || []).slice(0, 4).map(i => `<div class="stat"><span>${esc(i.customer_id)}</span><span class="mut">${i.score}</span></div>`).join("")}</div>
      <div class="card"><h3>⚡ Speed</h3>${pf ? `<div class="stat"><span>Total time</span><b>${pf.seconds} s</b></div><div class="stat"><span>Customers per second</span><b>${pf.customers_per_second}</b></div><div class="stat"><span>Per customer</span><b>${pf.ms_per_customer} ms</b></div>` : `<p class="mut">Not recorded.</p>`}</div>
      <div class="card"><h3>🤖 Automation</h3>${Object.keys(au).length ? `${au.offers ? `<div class="stat"><span>Email drafts</span><b>${esc(au.offers.state)}</b></div>` : ""}${au.crm ? `<div class="stat"><span>CRM push</span><b>${esc(au.crm.status || au.crm.state || "started")}</b></div>` : ""}${au.retrain ? `<div class="stat"><span>Retraining</span><b>${au.retrain.started ? "started" : "not needed"}</b></div><p class="note">${esc(au.retrain.reason || "")}</p>` : ""}${au.error ? `<p class="err">${esc(au.error)}</p>` : ""}` : `<p class="mut">No automatic steps ran. Switch them on in Settings.</p>`}</div></div>`;
};

/* ---------- uploader, samples ---------- */
const uploader = (kind, label) => `<div class="drop" id="dz"><div style="font-size:40px">📄</div><b>${label}</b><div class="mut">Drag a CSV here or choose a file</div><input type="file" id="file" accept=".csv,text/csv" aria-label="${esc(label)}"><div id="fn" class="ok"></div></div>
  <div class="row" style="margin:14px 0"><button class="btn" data-act="upload" data-kind="${kind}">${kind === "train" ? "Train model" : "Predict churn"}</button><span id="st" aria-live="polite"></span></div><div id="samples" class="mut" style="font-size:13px"></div>`;
const status = (h, c = "") => { const s = $("#st"); if (s) s.innerHTML = `<span class="${c}">${h}</span>`; };
async function loadSamples(use) {
  const L = (await api("/samples").catch(() => [])).filter(s => s.use === use), el = $("#samples");
  if (el) el.innerHTML = L.length ? `Try a sample: ${L.map(s => `<a href="#" data-act="useSample" data-name="${esc(s.name)}" title="${esc(s.about)}">${esc(s.name.replace(".csv", ""))}</a>`).join(" · ")}` : "";
}
ACT.useSample = guard(async el => {
  const r = await api("/samples/" + el.dataset.name, { raw: true }), b = await r.blob(), dt = new DataTransfer();
  dt.items.add(new File([b], el.dataset.name, { type: "text/csv" })); $("#file").files = dt.files; $("#fn").textContent = el.dataset.name;
});
document.addEventListener("dragover", e => { const z = e.target.closest(".drop"); if (z) { e.preventDefault(); z.classList.add("hv"); } });
document.addEventListener("dragleave", e => { const z = e.target.closest(".drop"); if (z) z.classList.remove("hv"); });
document.addEventListener("drop", e => { const z = e.target.closest(".drop"); if (!z) return; e.preventDefault(); z.classList.remove("hv"); $("#file").files = e.dataTransfer.files; $("#fn").textContent = e.dataTransfer.files[0] ? e.dataTransfer.files[0].name : ""; });
document.addEventListener("change", e => { if (e.target.id === "file") $("#fn").textContent = e.target.files[0] ? e.target.files[0].name : ""; });

/* ---------- train ---------- */
function modelTable(mt) {
  if (!mt.held_out) return `<p class="warn">${esc(mt.note || "")}</p>`;
  const f = v => v == null ? "–" : v;
  return `<div class="tw"><table style="min-width:760px"><tr><th>Model</th><th>Accuracy</th><th>Balanced acc.</th><th>Recall</th><th>Precision</th><th>F1</th><th>ROC-AUC</th><th>CV AUC</th></tr>${Object.entries(mt.held_out).sort((a, b) => b[1].roc_auc - a[1].roc_auc).map(([k, v]) => `<tr style="${k === mt.selected ? "background:#19c6b722;font-weight:700" : ""}"><td>${esc(k.replace(/_/g, " "))}${k === mt.selected ? " ✓ best" : ""}</td><td>${v.accuracy}</td><td>${f(v.balanced_accuracy)}</td><td>${v.recall}</td><td>${v.precision}</td><td>${v.f1}</td><td>${v.roc_auc}</td><td>${f(v.cv_auc)}</td></tr>`).join("")}</table></div>
    <p class="mut" style="font-size:13px">Measured on ${n0(mt.n_test)} customers the models never saw during training. The best model is chosen by ROC-AUC on those customers, then retrained on all ${n0(mt.n_train + mt.n_test)} labelled customers. CV AUC is a second check on the other ${n0(mt.n_train)}.</p>`;
}
function trainResult(m) {
  const s = m.summary || {}, mt = m.metrics || {}, q = s.quality || {}, w = s.top_features_weights || (s.top_features || []).map(f => [f, 1]), mx = (w[0] && w[0][1]) || 1, rv = s.ai_review;
  return `<div class="card"><h3>✅ Latest training · version ${esc(m.name)}</h3><p class="mut" style="margin-top:0">Domain detected: <b>${esc(s.domain || "")}</b> · ${n0(s.trained_on_rows || 0)} customers${mt.churn_rate != null ? ` · churn rate ${(mt.churn_rate * 100).toFixed(0)}%` : ""} · ${esc(when(m.created))}</p>
    ${m.mode === "rule_based_fallback" ? `<div class="callout warn"><p><b>Basic mode.</b> The file had no usable "who left" column, so simple common-sense rules are used instead of learning. Upload past customers with a churn column for reliable results.</p></div>` : ""}${modelTable(mt)}</div>
    <div class="grid g2"><div class="card"><h3>What drives churn in your data</h3>${w.map(f => bar(nice(f[0]), (f[1] * 100).toFixed(0) + "%", f[1] / mx * 90, "linear-gradient(90deg,var(--teal),var(--vio))")).join("")}</div>
      <div class="card"><h3>How your file was understood</h3><p>${Object.entries(q.roles || {}).map(([c, r]) => `<span class="chip">${esc(c)}: ${esc(r)}</span>`).join("") || `<span class="mut">Columns were used as numbers and categories.</span>`}</p><p class="mut" style="margin-bottom:0">${esc((q.log || []).join("; ") || "No issues found.")} ${n0(q.missing_values || 0)} missing values were filled.</p></div></div>
    ${rv ? `<div class="card"><h3>🧾 Model review <span class="mut" style="font-weight:400">· ${esc(rv.provider)}</span></h3><p style="margin-top:0">${esc(rv.summary)}</p>${(rv.cautions || []).map(c => `<p class="note" style="margin:2px 0">⚠ ${esc(c)}</p>`).join("")}</div>` : ""}`;
}
PAGES.train = async () => {
  const m = activeModel();
  $("#pg").innerHTML = `<div class="grid g2"><div class="card"><h3>🧠 Train a model on your history</h3><p class="mut" style="margin-top:0">Upload past customers <b>including the churn column</b> (yes/no, true/false or 1/0, named for example <i>churn</i>, <i>left</i> or <i>cancelled</i>). The app compares Random Forest, Extra Trees, Gradient Boosting, Logistic Regression, Naive Bayes, SVM and two ensembles, then saves the most accurate one to <b>${esc(ME.name)}</b> only. Optional name and email columns let each email draft address the right person.</p>${uploader("train", "Training data WITH churn column")}</div>
    <div class="card"><h3>What happens</h3><div class="steps"><div class="stp"><div><b>Understand columns</b><br><span class="mut">Finds ID, plan, revenue, contact and behaviour columns. Groq helps read the column names (never the customer values); without a key, built-in rules do it.</span></div></div><div class="stp"><div><b>Test 8 candidates</b><br><span class="mut">Accuracy is reported on customers the models have not seen.</span></div></div><div class="stp"><div><b>Save a versioned model</b><br><span class="mut">Used for every future prediction. Retrain any time with fresh history, or switch on automatic retraining in Settings.</span></div></div></div></div></div>
    <details class="dr"><summary>Import subscriptions from Stripe instead of a file</summary><p class="note">Uses a restricted read-only key. Leave the key empty if your server already has one.</p>
      <div class="row"><div class="grow"><label class="f" for="skey">Stripe key (optional)</label><input type="password" id="skey" autocomplete="off" placeholder="rk_live_…"></div><div style="width:150px"><label class="f" for="srows">Max customers</label><input type="number" id="srows" min="1" max="50000" value="5000"></div></div>
      <p><button class="btn ghost" data-act="stripe">Import and train</button></p></details>
    <div id="res">${m ? trainResult(m) : ""}</div>`;
  loadSamples("Training");
};
async function trainOn(datasetId) {
  const box = $("#st"), r = await api("/train", { json: { dataset_id: datasetId } });
  const run = await waitRun(r.run_id, box, "Learning from your customers…");
  if (run.state !== "Completed") return status("❌ " + esc(run.reason || "Training failed. Check the file and try again."), "err");
  await refresh(); drawShell("train"); status("✅ Model trained and saved as the active model", "ok");
  const m = activeModel(); $("#res").innerHTML = m ? trainResult(m) : "";
}
ACT.stripe = guard(async el => {
  el.disabled = true; $("#st") || $("#res").insertAdjacentHTML("beforebegin", `<p id="st"></p>`);
  try { status('<span class="spin"></span> Importing from Stripe…'); const d = await api("/datasets/stripe", { json: { api_key: $("#skey").value.trim() || null, max_rows: +$("#srows").value || 5000 } }); await trainOn(d.id); }
  catch (e) { status(esc(e.message), "err"); } finally { el.disabled = false; }
});

/* ---------- predict + the schema-mismatch popup ---------- */
PAGES.predict = async () => {
  const m = activeModel();
  if (!m) return $("#pg").innerHTML = needModel();
  const mt = m.metrics || {}, h = mt.held_out && mt.held_out[mt.selected];
  $("#pg").innerHTML = `<div class="grid g2"><div class="card"><h3>🔮 Predict churn for current customers</h3>
    <p class="${h ? "ok" : "warn"}" style="margin-top:0">${h ? `Using your trained model ${esc(m.name)} (${esc(mt.selected.replace(/_/g, " "))}, AUC ${h.roc_auc}).` : `Your model uses simple rules, so scores are estimates.`}</p>
    <p class="mut">Upload customers <b>without</b> the churn column, using the same columns as your training file. The app checks the columns first. If they differ, it shows what is different and lets you continue with the <b>general AI</b>.</p>${uploader("predict", "Current customers (no churn column)")}</div>
    <div class="card"><h3>Recent runs</h3>${ST.runs.slice(0, 8).map(r => `<div class="stat"><span>🔮 ${esc((ST.datasets.find(d => d.id === r.dataset_id) || {}).name || "file")}${r.result && r.result.general_ai ? " ✨" : ""}</span><span class="${r.state === "Failed" ? "err" : "mut"}">${esc(r.state)}</span></div>`).join("") || '<span class="mut">No runs yet.</span>'}</div></div><div id="res"></div>`;
  loadSamples("Predict");
  if (S.pred) { const run = scored().find(r => r.id === S.pred); if (run) showScored(await api("/runs/" + run.id)); }
};
function showScored(run) {
  const res = run.result || {}, d = res.dashboard; if (!d || !$("#res")) return;
  $("#res").innerHTML = generalNote(res.general_ai) + `<div class="card"><h3>Scored with model ${esc(d.model.version)}</h3><p>${n0(d.customers_scored)} customers: <b style="color:var(--red)">${n0(d.high)}</b> high risk, <b style="color:var(--amb)">${n0(d.medium)}</b> medium risk, <b style="color:var(--grn)">${n0(d.low)}</b> low risk. An email draft was written for each customer at risk and is waiting for your review.</p>
    <div class="row"><button class="btn" data-go="review">Review & approve →</button><button class="btn ghost" data-go="dash">Open dashboard</button></div></div>`;
}
ACT.upload = guard(async el => {
  const f = $("#file").files[0], kind = el.dataset.kind;
  if (!f) return status("Choose a CSV file first.", "warn");
  el.disabled = true;
  try {
    status('<span class="spin"></span> Uploading…');
    const fd = new FormData(); fd.append("file", f); fd.append("purpose", kind === "train" ? "train" : "test");
    const d = await api("/datasets", { method: "POST", body: fd });
    if (kind === "train") return await trainOn(d.id);
    const mid = activeModel().id, c = await api(`/models/${mid}/check/${d.id}`);
    S.last = { ds: d.id, mid };
    if (c.status === "match") { status("✅ The columns match your model."); return await startPredict(d.id, mid, "normal"); }
    status(""); schemaDialog(c, d.id, mid);
  } catch (e) { status(esc(e.message), "err"); } finally { el.disabled = false; }
});
function schemaDialog(c, ds, mid) {
  const partial = c.status === "partial", miss = new Set(c.missing), tp = new Set((c.type_problems || []).map(x => x.column));
  const chip = col => miss.has(col) ? `<span class="chip bad">${esc(col)} · missing</span>` : tp.has(col) ? `<span class="chip bad">${esc(col)} · wrong type</span>` : `<span class="chip good">${esc(col)}${c.matched[col] && c.matched[col] !== col ? " ← " + esc(c.matched[col]) : ""}</span>`;
  const groq = ST.ai && ST.ai.configured;
  openDlg(`<div class="dh"><div class="big-ic">${partial ? "⚠️" : "⛔"}</div><div><h3>${partial ? "Some columns do not match your model" : "This file does not match your trained model"}</h3><p class="mut" style="margin:4px 0 0">${esc(c.message)} ${n0(c.rows)} customers were found in the file.</p></div></div>
    <div class="db"><h4>Columns the model expects</h4><div>${c.expected_columns.map(chip).join("")}</div>
      ${(c.type_problems || []).length ? `<h4>Wrong type</h4>${c.type_problems.map(t => `<p class="note" style="margin:3px 0">“${esc(t.found_as)}” should contain ${esc(t.expected)} but most values are not.</p>`).join("")}` : ""}
      <h4>Columns found in your file</h4><div>${c.found_columns.map(x => `<span class="chip mut">${esc(x)}</span>`).join("")}</div>
      ${c.extra_columns.length ? `<h4>Not used by the model</h4><div>${c.extra_columns.map(x => `<span class="chip mut">${esc(x)}</span>`).join("")}</div>` : ""}
      ${Object.keys(c.unseen_levels || {}).length ? `<p class="note">New category values will be treated as “other”: ${Object.entries(c.unseen_levels).map(([k, v]) => esc(k) + " (" + v.map(esc).join(", ") + ")").join("; ")}.</p>` : ""}
      <div class="callout"><p><b>✨ Continue with the general AI</b></p><p class="note">${groq ? "Groq reads only the column names, types and averages (never customer values or contact details) and matches your columns to the model's." : "No Groq key is set, so built-in matching is used."} If they can be matched, your trained model scores the file. If not, the file is scored on its own columns with transparent rules and clearly marked as an estimate.</p></div></div>
    <div class="df"><button class="btn ghost" data-dlg-close>Choose another file</button>${partial ? `<button class="btn ghost" data-act="predictGo" data-ds="${esc(ds)}" data-mid="${esc(mid)}" data-mode="partial">Continue anyway (typical values)</button>` : ""}<button class="btn" data-act="predictGo" data-ds="${esc(ds)}" data-mid="${esc(mid)}" data-mode="general">Continue with general AI</button></div>`);
}
ACT.predictGo = guard(async el => { closeDlg(); await startPredict(el.dataset.ds, el.dataset.mid, el.dataset.mode); });
async function startPredict(ds, mid, mode) {
  const box = $("#st"), btn = document.querySelector('[data-act="upload"]'); if (btn) btn.disabled = true;
  try {
    const r = mode === "general" ? await api("/predict/general", { json: { dataset_id: ds, model_id: mid } })
      : await api("/predict", { json: { dataset_id: ds, model_id: mid, allow_partial: mode === "partial" } });
    const run = await waitRun(r.run_id, box, mode === "general" ? "The general AI is matching your columns and scoring…" : "Checking your customers…");
    if (run.state !== "Completed") return status("❌ " + esc(run.reason || "Something went wrong. Please check the file and try again."), "err");
    S.pred = run.id; store("churn_pred", S.pred);
    box.innerHTML = `<p><span class="spin"></span> Writing an email draft for each customer at risk…</p>`;
    const dr = await api(`/predictions/${run.id}/offers/generate`, { method: "POST" }); await waitRun(dr.run_id, null, "");
    await refresh(); drawShell("predict"); status(`✅ Scored ${n0(run.result.dashboard.customers_scored)} customers`, "ok"); showScored(await api("/runs/" + run.id));
  } finally { if (btn) btn.disabled = false; }
}

/* ---------- review & approve ---------- */
const hay = r => `${r.customer_id} ${r.plan} ${r.offer.offer_type} ${r.offer.name || ""} ${r.offer.email || ""}`.toLowerCase();
const filtered = () => S.rows.filter(r => r.offer && (S.fl.level === "All" || r.risk_level === S.fl.level) && (S.fl.plan === "All" || r.plan === S.fl.plan) && (!S.fl.q || hay(r).includes(S.fl.q.toLowerCase())));
const pending = () => filtered().filter(r => r.offer.status === "Pending");
PAGES.review = async () => {
  if (!activeModel()) return $("#pg").innerHTML = needModel();
  if (!S.pred) return $("#pg").innerHTML = needRun();
  await loadRows(); S.sel = new Set();
  const plans = [...new Set(S.rows.map(r => r.plan))], crm = await api("/crm").catch(() => ({ configured: false }));
  $("#pg").innerHTML = picker() + `<div class="split"><div><div class="card" style="padding:14px;display:flex;gap:10px;flex-wrap:wrap;align-items:center">
    <input type="search" id="rq" style="max-width:280px" aria-label="Search" placeholder="Search name, email, id, plan or offer" value="${esc(S.fl.q)}">
    <select id="rlv" aria-label="Risk" style="max-width:150px">${["All", "High", "Medium"].map(x => `<option ${S.fl.level === x ? "selected" : ""}>${x}</option>`).join("")}</select>
    <select id="rpl" aria-label="Plan" style="max-width:180px"><option>All</option>${plans.map(x => `<option ${S.fl.plan === x ? "selected" : ""}>${esc(x)}</option>`).join("")}</select></div><div class="tw" id="tbl"></div></div>
    <aside class="side card" id="side" data-crm="${crm.configured ? 1 : 0}"></aside></div>`;
  rv();
};
function rv() {
  const F = filtered(), P = pending();
  $("#tbl").innerHTML = F.length ? `<table><tr><th></th><th>Customer</th><th>Plan</th><th>Risk</th><th>Score</th><th>Proposed offer</th><th>Status</th><th></th></tr>${F.slice(0, 400).map(r => `<tr><td><input type="checkbox" data-sel="${esc(r.customer_id)}" aria-label="Select ${esc(r.customer_id)}" ${S.sel.has(r.customer_id) ? "checked" : ""} ${r.offer.status !== "Pending" ? "disabled" : ""}></td><td><b>${esc(r.offer.name || r.customer_id)}</b>${r.offer.name ? ` <span class="mut">${esc(r.customer_id)}</span>` : ""}</td><td>${esc(r.plan)}</td><td>${risk(r.risk_level)}</td><td>${r.churn_score}</td><td>${esc(r.offer.offer_type)}</td><td><span class="tag ${esc(r.offer.status)}">${esc(r.offer.status)}</span></td><td><a href="#" data-act="openOne" data-cid="${esc(r.customer_id)}">Reasons & email</a></td></tr>`).join("")}</table>${F.length > 400 ? `<p class="mut" style="padding:8px 12px">Showing 400 of ${n0(F.length)}. Use the filters to narrow; Select all covers all ${n0(P.length)} pending.</p>` : ""}` : `<p class="note" style="padding:14px">${S.rows.some(r => r.offer) ? "No customers match your search." : "No email drafts were needed. None of your customers are at risk right now."}</p>`;
  const c = {}; S.rows.forEach(r => r.offer && (c[r.offer.status] = (c[r.offer.status] || 0) + 1));
  const all = P.length > 0 && P.every(r => S.sel.has(r.customer_id)), crm = $("#side").dataset.crm === "1";
  $("#side").innerHTML = `<h3>Actions</h3><label class="chk"><input type="checkbox" data-selall ${all ? "checked" : ""} ${P.length ? "" : "disabled"}> Select all (${n0(P.length)} pending)</label><div class="big">${S.sel.size}</div><div class="mut">offers selected</div>
    <button class="btn full" data-act="approve" ${S.sel.size ? "" : "disabled"}>✔ Approve selected</button><button class="btn ghost full" data-act="viewSel" ${S.sel.size ? "" : "disabled"}>Reasons & emails for selected</button>
    <button class="btn ghost full" data-act="dlResults">Export results (CSV)</button><button class="btn ghost full" data-act="dlDrafts">Export email drafts (CSV)</button>
    ${crm ? `<button class="btn ghost full" data-act="crmPush">Push to my CRM</button>` : ""}<button class="btn ghost full" data-act="testMail">Email me a test</button>
    <div style="margin:16px 0 4px"><b>Offer status</b></div>${Object.entries(c).map(([k, v]) => `<div class="stat"><span>${esc(k)}</span><b>${v}</b></div>`).join("") || '<span class="mut">None</span>'}
    <p class="note">Approving marks an offer as ready. <b>Nothing is sent to customers from this app</b>: you copy each email or open it in your own email app.</p>`;
}
ACT.openOne = el => { S.sel = new Set([el.dataset.cid]); go("offers"); };
ACT.viewSel = () => go("offers");
ACT.approve = guard(async () => {
  const ids = [...S.sel]; if (!ids.length) return;
  const r = await api(`/predictions/${S.pred}/offers/approve`, { json: { customer_ids: ids } });
  await loadRows(); S.page === "offers" ? oRender() : (S.sel = new Set(), rv()); toast(`Approved ${r.approved} offer(s).`);
});
ACT.dlResults = guard(() => download(`/predictions/${S.pred}/export.csv`, `churn_${S.pred}.csv`));
ACT.dlDrafts = guard(() => download(`/predictions/${S.pred}/offers/export.csv`, `email_drafts_${S.pred}.csv`));
ACT.testMail = guard(async el => { el.disabled = true; try { const r = await api("/email/me", { json: {} }); toast(r.mode === "smtp" ? `Test email sent to ${r.to}.` : "No SMTP password is set, so the test email was saved to the outbox instead."); } finally { el.disabled = false; } });
ACT.crmPush = guard(async () => {
  const ok = await confirmDlg("Push to your CRM?", `<p>Scores, risk levels, main factors and offer status (never names, emails or phone numbers) for customers at <b>Medium</b> risk or higher will be sent to your connected CRM.</p>`, "Push now");
  if (!ok) return;
  await api(`/predictions/${S.pred}/crm/push`, { json: { min_level: "Medium" } }); await sleep(1500);
  const L = await api(`/predictions/${S.pred}/crm`); toast(L[0] ? `CRM push: ${L[0].status}${L[0].detail ? " (" + L[0].detail + ")" : ""}` : "CRM push started.");
});

/* ---------- offers & reasons (editable email drafts) ---------- */
PAGES.offers = async () => {
  if (!activeModel()) return $("#pg").innerHTML = needModel();
  if (!S.pred) return $("#pg").innerHTML = needRun();
  await loadRows();
  $("#pg").innerHTML = picker() + `<div class="two"><div class="card" style="padding:14px"><h3>Customers</h3><input type="search" id="oq" aria-label="Search customers" placeholder="Search name, email, id or plan" value="${esc(S.oq)}">
    <div style="margin:10px 0;display:flex;gap:8px;flex-wrap:wrap;align-items:center"><label class="chk"><input type="checkbox" id="oa" data-oall> Select all</label><button class="btn sm ghost" data-act="oTop">Top 5 high risk</button><button class="btn sm ghost" data-act="oClear">Clear</button></div><div class="list" id="ol"></div></div><div id="oc"></div></div>`;
  oRender();
};
const oRows = () => S.rows.filter(r => r.offer && (!S.oq || hay(r).includes(S.oq.toLowerCase())));
function oList() {
  const R = oRows();
  $("#ol").innerHTML = R.slice(0, 500).map(r => `<label class="li"><input type="checkbox" data-osel="${esc(r.customer_id)}" ${S.sel.has(r.customer_id) ? "checked" : ""}><span style="flex:1"><b>${esc(r.offer.name || r.customer_id)}</b> <span class="mut">${esc(r.plan)}</span></span>${risk(r.risk_level)}<span class="mut">${r.churn_score}</span></label>`).join("") || `<p class="note" style="padding:12px">No drafts to show.</p>`;
  const a = $("#oa"); if (a) a.checked = R.length > 0 && R.every(r => S.sel.has(r.customer_id));
}
function oRender() { oList(); oCards(); }
function oCards() {
  const R = S.rows.filter(r => S.sel.has(r.customer_id) && r.offer), pend = R.filter(r => r.offer.status === "Pending").length;
  $("#oc").innerHTML = R.length ? `<div class="card" style="padding:14px;display:flex;gap:12px;align-items:center;flex-wrap:wrap"><b>${R.length} customer${R.length > 1 ? "s" : ""} selected</b><button class="btn" data-act="approve" ${pend ? "" : "disabled"}>✔ Approve ${pend} pending</button><span class="note">Nothing is sent to customers from here.</span></div><div class="grid g2">${R.slice(0, 30).map(card).join("")}</div>${R.length > 30 ? `<p class="mut">Showing the first 30 of ${R.length}.</p>` : ""}` : `<div class="card mut">Tick one or more customers on the left to read why they may leave and edit the email draft written for them.</div>`;
}
const card = r => { const o = r.offer, k = esc(r.customer_id); return `<div class="card cc ${esc(r.risk_level)}" style="margin:0" data-card="${k}"><div style="display:flex;justify-content:space-between;align-items:center;gap:8px"><h3 style="margin:0">${esc(o.name || r.customer_id)}</h3>${risk(r.risk_level)}</div>
  <div class="mut">${o.name ? esc(r.customer_id) + " · " : ""}${esc(r.plan)} plan · value band ${esc(r.clv_band)}${r.monthly_charges ? " · " + r.monthly_charges : ""}<br>To: ${o.has_email ? esc(o.email) : "no email address in your file"}</div>
  <div class="meter"><i style="width:${r.churn_score * 100}%"></i></div><b>Churn score ${r.churn_score}</b>
  <div style="margin:8px 0"><span class="mut" style="font-size:12px">WHY (top factors)</span><br>${factorChips(r.top_factors)}</div>
  <div><span class="mut" style="font-size:12px">RECOMMENDED OFFER</span><br><b>${esc(o.offer_type)}</b> <span class="tag ${esc(o.status)}">${esc(o.status)}</span><br><span class="mut" style="font-size:13px">${esc(plain(o.rationale))}</span></div>
  <label class="f" for="sj_${k}">Subject</label><input type="text" id="sj_${k}" maxlength="120" value="${esc(o.subject)}"><label class="f" for="bd_${k}">Email</label><textarea id="bd_${k}" rows="8" maxlength="2000">${esc(o.body)}</textarea>
  <div class="row" style="margin-top:10px"><button class="btn sm" data-act="copyDraft" data-cid="${k}">Copy</button>${o.has_email ? `<button class="btn sm ghost" data-act="mailDraft" data-cid="${k}">Open in my email app</button>` : ""}<button class="btn sm ghost" data-act="mailMe" data-cid="${k}">Email it to me</button><button class="btn sm ghost" data-act="saveDraft" data-cid="${k}">Save changes</button></div></div>`; };
const rowOf = cid => S.rows.find(r => r.customer_id === cid);
const draft = cid => ({ subject: $(`[id="sj_${cid}"]`).value, body: $(`[id="bd_${cid}"]`).value });
ACT.oTop = () => { S.sel = new Set(S.rows.filter(r => r.offer && r.risk_level === "High").slice(0, 5).map(r => r.customer_id)); oRender(); };
ACT.oClear = () => { S.sel = new Set(); oRender(); };
ACT.copyDraft = guard(async el => {
  const d = draft(el.dataset.cid), t = `Subject: ${d.subject}\n\n${d.body}`;
  try { await navigator.clipboard.writeText(t); } catch (e) { const a = document.createElement("textarea"); a.value = t; document.body.appendChild(a); a.select(); document.execCommand("copy"); a.remove(); }
  toast("Copied. Paste it into your email.");
});
ACT.mailDraft = el => { const r = rowOf(el.dataset.cid), d = draft(el.dataset.cid); location.href = `mailto:${r.offer.email}?subject=${encodeURIComponent(d.subject)}&body=${encodeURIComponent(d.body)}`; };
ACT.mailMe = guard(async el => { el.disabled = true; try { const r = await api("/email/me", { json: draft(el.dataset.cid) }); toast(r.mode === "smtp" ? `Sent to your own address (${r.to}).` : "No SMTP password is set, so it was saved to the outbox instead."); } finally { el.disabled = false; } });
ACT.saveDraft = guard(async el => {
  const r = rowOf(el.dataset.cid), d = draft(el.dataset.cid);
  await api(`/predictions/${S.pred}/offers/${encodeURIComponent(r.customer_id)}/message`, { method: "PUT", json: d }); Object.assign(r.offer, d); toast("Saved.");
});

/* ---------- ask the AI ---------- */
PAGES.ask = async () => {
  if (!activeModel()) return $("#pg").innerHTML = needModel();
  if (!S.pred) return $("#pg").innerHTML = needRun();
  const on = ST.ai && ST.ai.configured, qs = ["Which plan has the most customers at risk?", "What are the main reasons customers may leave?", "Which 5 customers should we contact first?", "How reliable is the model?"];
  $("#pg").innerHTML = picker() + `<div class="card"><h3>💬 Ask a question about your results</h3>
    ${on ? "" : `<div class="callout warn"><p><b>The AI assistant is switched off.</b> Add your Groq key (<code>GROQ_API_KEY</code>) on the server to turn it on. Everything else in the app keeps working without it.</p></div>`}
    <div class="row" style="margin-bottom:10px">${qs.map(q => `<button class="btn sm ghost" data-act="askChip" data-q="${esc(q)}" ${on ? "" : "disabled"}>${esc(q)}</button>`).join("")}</div>
    <label class="f" for="aq">Your question</label><textarea id="aq" rows="3" maxlength="500" ${on ? "" : "disabled"} placeholder="For example: Why might customer C00042 leave?"></textarea>
    <p><button class="btn" data-act="ask" ${on ? "" : "disabled"}>Ask</button></p><div id="aans" aria-live="polite"></div></div>`;
};
ACT.askChip = el => { $("#aq").value = el.dataset.q; ACT.ask($("[data-act=ask]")); };
ACT.ask = guard(async el => {
  const q = $("#aq").value.trim(); if (!q) return toast("Type a question first.", true);
  el.disabled = true; $("#aans").innerHTML = `<p class="note"><span class="spin"></span> Thinking…</p>`;
  try { const r = await api(`/predictions/${S.pred}/analyst`, { json: { question: q } }); $("#aans").innerHTML = `<div class="callout good"><p style="white-space:pre-wrap">${esc(r.answer)}</p>${(r.tools_used || []).length ? `<p class="note">Looked at: ${[...new Set(r.tools_used)].map(t => esc(t.replace(/_/g, " "))).join(", ")}</p>` : ""}</div>`; }
  catch (e) { $("#aans").innerHTML = `<div class="callout bad"><p>I could not answer that right now. Please try again in a moment.</p></div>`; }
  finally { el.disabled = false; }
});

/* ---------- models ---------- */
PAGES.models = async () => {
  const M = ST.models;
  $("#pg").innerHTML = `<div class="card"><h3>📦 Model versions for ${esc(ME.name)}</h3><p class="mut" style="margin-top:0">Every training run saves a new version. The active one is used for new predictions. Models are private to your account. A rules-only model never replaces a trained one automatically.</p>
    ${M.length ? `<div class="tw"><table style="min-width:820px"><tr><th>Version</th><th></th><th>Best algorithm</th><th>Domain</th><th>Rows</th><th>Accuracy</th><th>Recall</th><th>ROC-AUC</th><th>Trained</th><th></th></tr>${M.map(m => { const mt = m.metrics || {}, h = mt.held_out && mt.held_out[mt.selected], s = m.summary || {}; return `<tr><td><b>${esc(m.name)}</b></td><td>${m.active ? '<span class="badge Low">active</span>' : ""}</td><td>${h ? esc(mt.selected.replace(/_/g, " ")) : "rules only"}</td><td>${esc(s.domain || "")}</td><td>${n0(s.trained_on_rows || 0)}</td><td>${h ? h.accuracy : "–"}</td><td>${h ? h.recall : "–"}</td><td>${h ? h.roc_auc : "–"}</td><td>${esc(when(m.created))}</td><td>${m.active ? "" : `<button class="btn sm ghost" data-act="activate" data-id="${esc(m.id)}">Make active</button>`}</td></tr>`; }).join("")}</table></div>` : '<p class="warn">No models yet. Train one first.</p>'}</div>`;
};
ACT.activate = guard(async el => { await api(`/models/${el.dataset.id}/activate`, { method: "POST" }); toast("Model activated."); go("models"); });

/* ---------- audit log ---------- */
let AD = [], AQ = "";
PAGES.audit = async () => {
  const dn = id => (ST.datasets.find(d => d.id === id) || {}).name || "file";
  const runs = await api("/runs");
  $("#pg").innerHTML = `<div class="card"><h3>📜 Audit log: what the system did, and why</h3><p class="mut" style="margin-top:0">Every step of every run in your workspace, explained in plain language. Use it to check that data was handled correctly, models were trained properly and nothing was sent without you. It is private to your account.</p>
    <div class="row"><select id="aj" aria-label="Run" style="max-width:440px"><option value="">All activity</option>${runs.map(r => `<option value="${esc(r.id)}">${esc({ train: "Training", predict: "Prediction", offers: "Email drafts" }[r.kind] || r.kind)}: ${esc(dn(r.dataset_id))} (${esc(String(r.created).slice(0, 16).replace("T", " "))})</option>`).join("")}</select>
    <input type="search" id="aqf" style="max-width:260px" aria-label="Filter events" placeholder="Filter events"></div></div><div class="card"><div class="tl" id="al"></div></div>`;
  AQ = ""; await aLoad();
};
async function aLoad() { AD = await api("/audit" + ($("#aj").value ? "?run_id=" + encodeURIComponent($("#aj").value) : "")); aRender(); }
function aRender() {
  const q = AQ.toLowerCase(), L = AD.filter(e => !q || (e.title + e.explanation + e.kind).toLowerCase().includes(q));
  $("#al").innerHTML = L.map(e => `<div class="ev ${/failed|cancel|error/.test(e.event) ? "bad" : /approved|scored|model_saved|general/.test(e.event) ? "go" : ""}"><b>${esc(e.title)}</b> <span class="mut" style="font-size:12px">· ${esc(String(e.ts || "").slice(0, 19).replace("T", " "))} UTC · ${esc(e.kind)}</span><div class="mut">${esc(e.explanation)}</div></div>`).join("") || '<span class="mut">No events yet.</span>';
}

/* ---------- settings ---------- */
PAGES.settings = async () => {
  const c = ST.cfg = await api("/config"), crm = await api("/crm").catch(() => ({ configured: false })), users = ME.role === "admin" ? await api("/admin/users").catch(() => null) : null;
  const F = (k, l, h) => `<label class="f" for="c_${k}">${l}</label><input type="number" id="c_${k}" step="0.05" min="0.05" max="0.99" value="${c[k]}"><p class="hint">${h}</p>`;
  const T = (k, t, h) => `<label class="toggle"><input type="checkbox" id="c_${k}" ${c[k] ? "checked" : ""}><span><b>${t}</b><span class="note">${h}</span></span></label>`;
  $("#pg").innerHTML = `<div class="grid g2"><div class="card"><h3>⚙️ Risk thresholds</h3><p class="mut" style="margin-top:0">A score is the estimated chance of leaving. These levels apply to new prediction runs.</p>
    ${F("high_threshold", "High risk at or above", "Must be higher than the medium level.")}${F("medium_threshold", "Medium risk at or above", "")}${F("alert_threshold", "Alert and draft an email at or above", "Customers at or above this chance are flagged and get an email draft.")}
    <button class="btn full" data-act="saveCfg">Save thresholds</button></div>
    <div class="card"><h3>🤖 Automation</h3><p class="mut" style="margin-top:0">Optional. Nothing is ever emailed to customers.</p>
    ${T("auto_offers", "Draft emails automatically", "Also when a prediction runs in the background (the Predict page always drafts them).")}
    ${T("auto_retrain", "Retrain automatically", "On a schedule or when your customers change (drift), but only when you have uploaded a newer training file.")}
    <label class="f" for="c_retrain_days">Check for retraining every (days, 0 = only on drift)</label><input type="number" id="c_retrain_days" min="0" max="365" step="1" value="${c.retrain_days}">
    ${T("crm_auto_push", "Push to my CRM after each prediction", crm.configured ? "Sends scores and alerts to the CRM below." : "Connect a CRM first (next card).")}
    <button class="btn full" data-act="saveCfg">Save automation</button></div></div>
    <div class="grid g2"><div class="card"><h3>🔌 CRM connection</h3><p class="mut" style="margin-top:0">A signed JSON webhook. Only ids, scores, risk, factors and offer status are sent: never names, emails or phone numbers.</p>
      ${crm.configured ? `<p class="ok">Connected to <b>${esc(crm.host)}</b>${crm.has_secret ? " (signed)" : ""}.</p><div class="row"><button class="btn ghost sm" data-act="crmTest">Send a test</button><button class="btn danger sm" data-act="crmRemove">Disconnect</button></div><hr style="border-color:var(--line);margin:16px 0">` : ""}
      <label class="f" for="crm_url">Webhook URL (https)</label><input type="url" id="crm_url" placeholder="https://your-crm.example.com/hooks/churn"><label class="f" for="crm_secret">Signing secret (optional)</label><input type="password" id="crm_secret" autocomplete="off">
      <button class="btn full" data-act="crmSave">${crm.configured ? "Update connection" : "Connect"}</button></div>
    <div class="card"><h3>✉️ Email and AI status</h3><div class="stat"><span>Groq AI</span><b class="${ST.ai.configured ? "ok" : "warn"}">${ST.ai.configured ? "on · " + esc(ST.ai.model || "") : "off (built-in fallbacks are used)"}</b></div>
      <div class="stat"><span>Email</span><b class="${ST.ai.email === "smtp" ? "ok" : "warn"}">${ST.ai.email === "smtp" ? "on · " + esc(ST.ai.email_from || "") : "off (saved to the outbox)"}</b></div>
      <p class="note">Email is used for sign-up confirmation, password reset, your alert summaries and emails you send to yourself.</p><button class="btn ghost" data-act="testMail">Send me a test email</button>
      <h3 style="margin-top:22px">Workspace</h3><div class="stat"><span>Company</span><b>${esc(ME.name)}</b></div><div class="stat"><span>Signed in as</span><b>${esc(ME.email)}</b></div><div class="stat"><span>Role</span><b>${esc(ME.role)}</b></div>
      <div class="row" style="margin-top:14px"><button class="btn ghost sm" data-act="signOut">Sign out</button><button class="btn danger sm" data-act="deleteAccount">Delete my account and everything in it</button></div></div></div>
    ${users ? `<div class="card"><h3>👥 People using this site</h3><p class="mut" style="margin-top:0">You can pause an account. You cannot see anyone else's customers.</p><div class="tw"><table><tr><th>Email</th><th>Datasets</th><th>Models</th><th>Last sign-in</th><th>Status</th><th></th></tr>${users.map(x => `<tr><td>${esc(x.email)}${x.role === "admin" ? ` <span class="tag on">Admin</span>` : ""}</td><td>${x.datasets}</td><td>${x.models}</td><td>${x.last_login ? esc(when(x.last_login)) : ""}</td><td>${x.disabled ? "Paused" : "Active"}</td><td>${x.id === ME.id ? "" : `<button class="btn sm ghost" data-act="adminToggle" data-id="${esc(x.id)}" data-to="${x.disabled ? "enable" : "disable"}">${x.disabled ? "Turn on" : "Pause"}</button>`}</td></tr>`).join("")}</table></div></div>` : ""}`;
};
ACT.saveCfg = guard(async () => {
  const body = {}; document.querySelectorAll("[id^=c_]").forEach(i => { body[i.id.slice(2)] = i.type === "checkbox" ? (i.checked ? 1 : 0) : (parseFloat(i.value) || 0); });
  await api("/config", { json: body }); toast("Saved."); PAGES.settings();
});
ACT.crmSave = guard(async () => { await api("/crm", { method: "PUT", json: { url: $("#crm_url").value.trim(), secret: $("#crm_secret").value } }); toast("CRM connected."); PAGES.settings(); });
ACT.crmTest = guard(async () => { await api("/crm/test", { method: "POST" }); toast("The CRM answered the test."); });
ACT.crmRemove = guard(async () => { await api("/crm", { method: "DELETE" }); toast("CRM disconnected."); PAGES.settings(); });
ACT.adminToggle = guard(async el => { await api(`/admin/users/${el.dataset.id}/${el.dataset.to}`, { method: "POST" }); PAGES.settings(); });
ACT.deleteAccount = guard(async () => {
  if (!await confirmDlg("Delete your account?", "<p>This permanently deletes your account, uploaded files, trained models, results and email drafts. It cannot be undone.</p>", "Delete everything")) return;
  await api("/auth/account", { method: "DELETE" }); signedOut("Your account has been deleted.");
});

/* ---------- events ---------- */
document.addEventListener("click", e => {
  const el = e.target.closest("[data-act]"); if (el && ACT[el.dataset.act]) { e.preventDefault(); ACT[el.dataset.act](el, e); return; }
  const g = e.target.closest("[data-go]"); if (g) { e.preventDefault(); closeDlg(); go(g.dataset.go); return; }
  if (e.target.closest("[data-dlg-close]")) closeDlg();
});
document.addEventListener("submit", e => { if (e.target.id === "authform") { e.preventDefault(); doAuth(e.target.dataset.mode); } });
document.addEventListener("change", e => {
  const t = e.target;
  if (t.id === "runpick") { S.pred = t.value; store("churn_pred", S.pred); S.sel = new Set(); go(S.page); }
  else if (t.dataset.sel !== undefined) { t.checked ? S.sel.add(t.dataset.sel) : S.sel.delete(t.dataset.sel); rv(); }
  else if (t.dataset.selall !== undefined) { pending().forEach(r => t.checked ? S.sel.add(r.customer_id) : S.sel.delete(r.customer_id)); rv(); }
  else if (t.dataset.osel !== undefined) { t.checked ? S.sel.add(t.dataset.osel) : S.sel.delete(t.dataset.osel); oCards(); }
  else if (t.dataset.oall !== undefined) { oRows().forEach(r => t.checked ? S.sel.add(r.customer_id) : S.sel.delete(r.customer_id)); oRender(); }
  else if (t.id === "rlv") { S.fl.level = t.value; rv(); } else if (t.id === "rpl") { S.fl.plan = t.value; rv(); }
  else if (t.id === "aj") aLoad();
});
document.addEventListener("input", e => {
  const t = e.target;
  if (t.id === "rq") { S.fl.q = t.value; rv(); } else if (t.id === "oq") { S.oq = t.value; oList(); } else if (t.id === "aqf") { AQ = t.value; aRender(); }
});
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});

/* ---------- start ---------- */
(async () => {
  AUTHCFG = await fetch(API + "/auth/config").then(r => r.json()).catch(() => ({}));
  const h = location.hash.slice(1); if (PAGES[h]) S.page = h;
  if (!TOKEN) return authScreen("login");
  await boot();
})();

