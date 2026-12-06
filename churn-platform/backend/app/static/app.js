"use strict";
const API = (window.CHURN_API || "") + "/api";
const S = JSON.parse(localStorage.getItem("churn_state") || "{}");          // remembered: latest result id
const saveS = () => localStorage.setItem("churn_state", JSON.stringify(S));
let TOKEN = localStorage.getItem("churn_token") || "", ME = null, AUTHCFG = {}, A = { mode: "login" };
const ST = { models: [], datasets: [], runs: [], ai: null, cfg: null };
const $ = (s, r = document) => r.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const sleep = ms => new Promise(r => setTimeout(r, ms));
const n0 = v => Number(v).toLocaleString();
const when = t => t ? new Date(t).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "";
const main = html => { $("#main").innerHTML = html; };
const IN_APP = !!window.AndroidBridge;
const NICE = { tenure_months: "How long they have been a customer", payment_issues: "Payment problems", logins_30d: "How often they use the service", support_contacts: "Contacts with support" };
const nice = f => NICE[f] || String(f).replace(/^plan=/, "Plan: ").replace(/_/g, " ").replace(/^./, c => c.toUpperCase());
const dirText = d => (d === "high" ? "higher than usual" : d === "low" ? "lower than usual" : "");
const ACT = {}, VIEWS = {};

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
  if (r.status === 401 && !opts.noauth) { signedOut(); throw new Error("Please sign in to continue."); }
  if (!r.ok) {
    let d = r.statusText;
    try { const j = await r.json(); d = typeof j.detail === "string" ? j.detail : "Something went wrong. Please try again."; } catch (e) { /* keep status text */ }
    throw new Error(d);
  }
  return opts.raw ? r : r.json();
}
const guard = fn => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message || String(e), true); } };
function confirmDlg(title, html, ok = "OK") {
  return new Promise(res => {
    const d = $("#dlg");
    d.innerHTML = `<div class="dh"><h3>${esc(title)}</h3></div><div class="db">${html}</div><div class="df"><button class="ghost" data-dlg="0">Cancel</button><button class="danger" data-dlg="1">${esc(ok)}</button></div>`;
    d.onclick = e => { const b = e.target.closest("[data-dlg]"); if (!b) return; d.onclick = null; d.close(); res(b.dataset.dlg === "1"); };
    d.oncancel = () => res(false);
    d.showModal();
  });
}
function choiceDlg(title, html, buttons) {
  return new Promise(res => {
    const d = $("#dlg");
    d.innerHTML = `<div class="dh"><h3>${esc(title)}</h3></div><div class="db">${html}</div><div class="df" style="flex-wrap:wrap">${buttons.map(b => `<button class="${b.cls || ""}" data-dlg="${esc(b.value)}">${esc(b.label)}</button>`).join("")}</div>`;
    d.onclick = e => { const b = e.target.closest("[data-dlg]"); if (!b) return; d.onclick = null; d.close(); res(b.dataset.dlg); };
    d.oncancel = () => res("cancel");
    d.showModal();
  });
}
async function download(path, name) {
  const r = await api(path, { raw: true });
  if (window.AndroidBridge) { window.AndroidBridge.saveFile(name, await r.text()); return; }      // Android app: saves to Downloads
  const b = await r.blob(), a = document.createElement("a"); a.href = URL.createObjectURL(b); a.download = name; a.click(); URL.revokeObjectURL(a.href);
}
async function runJob(path, body, box, label) {
  const r = await api(path, body === undefined ? { method: "POST" } : { json: body }), t0 = Date.now();
  for (;;) {
    const run = await api("/runs/" + r.run_id);
    if (!["Queued", "Running"].includes(run.state)) return run;
    box.innerHTML = `<div class="callout"><p><b>${esc(label)}</b> This usually takes less than a minute (${Math.round((Date.now() - t0) / 1000)} s so far).</p></div>`;
    await sleep(1200);
  }
}
const failBox = (run, fallback) => `<div class="callout bad"><p><b>That did not work.</b> ${esc(run.reason || fallback)}</p></div>`;

/* ---------- sign in and sign up (username + password, stored by the server) ---------- */
function signedOut() { TOKEN = ""; ME = null; localStorage.removeItem("churn_token"); for (const k of Object.keys(S)) delete S[k]; saveS(); showAuth(); }
function showAuth(mode = "login") {
  A = { mode }; document.body.classList.add("authing");
  const el = $("#auth"); el.hidden = false; el.innerHTML = authHtml();
  const f = el.querySelector("input"); if (f) f.focus();
}
function tempNote() {
  if (!AUTHCFG.ephemeral_storage) return "";
  return AUTHCFG.accounts_kept
    ? `<div class="callout warn"><p><b>Heads up.</b> Files and drafts on this site may be erased when it restarts. Your account is kept.</p></div>`
    : `<div class="callout warn"><p><b>Heads up.</b> This site is running on temporary storage and may forget accounts when it restarts. If sign-in says your account is not found, create it again.</p></div>`;
}
function authHtml() {
  const su = A.mode === "signup";
  return `<div class="authbox"><h1>Churn Platform</h1><p class="lead">Find the customers who may leave, and get a ready-to-send email for each one. Your files stay private to your account.</p>${tempNote()}
    <div class="seg"><button data-act="authMode" data-mode="login" class="${su ? "" : "on"}">Sign in</button><button data-act="authMode" data-mode="signup" class="${su ? "on" : ""}">Create account</button></div>
    <form data-form="auth" data-mode="${A.mode}">${su ? `<div class="field"><label for="a_name">Your name (optional)</label><input id="a_name" autocomplete="name" maxlength="80"></div>` : ""}
    <div class="field"><label for="a_user">Username</label><input id="a_user" autocomplete="username" autocapitalize="none" spellcheck="false" required minlength="3" maxlength="40">${su ? `<p class="hint">3 to 40 characters: letters, numbers and . _ - @</p>` : ""}</div>
    <div class="field"><label for="a_pw">Password</label><input id="a_pw" type="password" autocomplete="${su ? "new-password" : "current-password"}" minlength="8" required>${su ? `<p class="hint">At least 8 characters.</p>` : ""}</div>
    <button type="submit" class="wide">${su ? "Create account" : "Sign in"}</button><p id="a_err" class="err" role="alert"></p></form>
    ${su ? "" : `<p class="note">Forgot your password? Ask the person who runs this site to set a new one for you.</p>`}</div>`;
}
async function signedIn(r) {
  TOKEN = r.token; ME = r.user; localStorage.setItem("churn_token", TOKEN);
  for (const k of Object.keys(S)) delete S[k]; saveS();
  $("#auth").hidden = true; document.body.classList.remove("authing"); location.hash = "#train"; await route();
}
async function doAuth(mode) {
  const v = id => ($(id) ? $(id).value : "");
  try { await signedIn(await api("/auth/" + mode, { json: { username: v("#a_user").trim(), password: v("#a_pw"), name: v("#a_name").trim() }, noauth: true })); }
  catch (e) {
    const el = $("#a_err");
    if (el) el.textContent = e.message + (mode === "login" && AUTHCFG.ephemeral_storage && !AUTHCFG.accounts_kept && /wrong username/i.test(e.message) ? " If you signed up before, this site may have restarted and lost its saved accounts. Please create your account again." : "");
  }
}
ACT.authMode = el => showAuth(el.dataset.mode);
ACT.signOut = () => signedOut();
ACT.reload = () => (ME ? route() : location.reload());

/* ---------- navigation ---------- */
async function refresh() {
  [ST.models, ST.datasets, ST.runs] = await Promise.all([api("/models"), api("/datasets"), api("/runs?kind=predict")]);
  if (!ST.ai) ST.ai = await api("/ai/status").catch(() => ({ configured: false }));
  if (!S.pred || !ST.runs.some(r => r.id === S.pred)) S.pred = (ST.runs.find(r => r.state === "Completed") || {}).id || null;
  saveS();
}
function drawNav(cur) {
  const has = ST.models.length > 0;
  const items = [["train", "Teach the app", "Upload your past customers"], ["predict", "Check customers", "Find who may leave"], ["offers", "Email drafts", "One for each customer"]];
  if (ST.ai?.configured) items.push(["ask", "Ask a question", "Get answers about your results"]);
  items.push(["settings", "Settings", "Your account and alert levels"]);
  $("#rail").innerHTML = `<div class="brand">Churn Platform<small>Keep the customers you have</small></div>
  <nav aria-label="Main"><ol class="spine">${items.map(([k, t, s]) => `<li><a href="#${k}" ${cur === k ? 'aria-current="page"' : ""}><span class="dot ${cur === k ? "now" : ""}"></span><span><b>${t}</b><span class="sub">${!has && !["train", "settings"].includes(k) ? "Finish step 1 first" : s}</span></span></a></li>`).join("")}</ol></nav>
  <div class="acct"><b>${esc(ME.name)}</b><span>${esc(ME.username)}</span><button class="sm quiet" data-act="signOut">Sign out</button></div>`;
  $("#tabbar").innerHTML = items.map(([k, t]) => `<a href="#${k}" ${cur === k ? 'aria-current="page"' : ""}>${t.split(" ")[0]}</a>`).join("");
}
async function route() {
  if (!ME) return;
  let k = (location.hash || "#train").slice(1); if (!VIEWS[k]) k = "train";
  try {
    await refresh();
    if (!ST.models.length && !["train", "settings"].includes(k)) { location.hash = "#train"; return; }
    drawNav(k); document.title = "Churn Platform"; window.scrollTo(0, 0); await VIEWS[k]();
  } catch (e) { main(`<h1>Something went wrong</h1><p>${esc(e.message)}</p><p><button data-act="reload">Try again</button></p>`); }
}
window.addEventListener("hashchange", route);

/* ---------- 1. teach the app ---------- */
function modelCard(m) {
  const mt = m.metrics || {}, h = mt.held_out && mt.held_out[mt.selected];
  if (m.mode === "rule_based_fallback" || !h) return `<div class="callout"><p><b>Basic mode.</b> The last file did not show who left, so the app is using simple common-sense rules instead of learning. Upload past customers with a "who left" column for better results.</p></div>`;
  const q = h.roc_auc >= 0.8 ? ["Good", "good"] : h.roc_auc >= 0.7 ? ["Fair", ""] : ["Limited", "warn"];
  return `<div class="callout ${q[1]}"><p><b>How reliable is it? ${q[0]}.</b> It learned from ${n0((m.summary || {}).trained_on_rows || 0)} customers on ${when(m.created)}. Tested on customers it had not seen, it found about ${Math.round(h.recall * 100)} out of every 100 who left, and about ${Math.round(h.precision * 100)} out of every 100 people it flagged really did leave.</p></div>`;
}
VIEWS.train = async () => {
  const m = ST.models.find(x => x.active) || ST.models[0], first = !m;
  main(`<h1>Teach the app about your customers</h1>
  <p class="lead">${first ? "<b>Step 1.</b> Choose a spreadsheet (CSV file) of your past customers. It needs a column that shows who left, such as <i>churn</i>, <i>left</i> or <i>cancelled</i>. The app learns from it and keeps what it learned in your account only." : "The app has already learned from your customers. You can teach it again with newer data whenever you like."}</p>
  ${m ? modelCard(m) : ""}
  <section class="panelbox" aria-labelledby="trh"><h2 class="s" id="trh" style="margin-top:0">${first ? "Your customer file" : "Teach it again with a new file"}</h2>
    <div class="field" style="max-width:480px"><label for="trfile">Spreadsheet (CSV file)</label><input type="file" id="trfile" accept=".csv,text/csv">
    <p class="hint">Include a customer id, a few numbers about each customer (for example months as a customer, payments, how often they use the service) and the column showing who left. Optional: name and email columns, so each email draft is addressed to the right person.</p></div>
    <p><button data-act="train">${first ? "Start learning" : "Learn from this file"}</button></p>
    <details><summary>Or import your subscribers from Stripe</summary><div class="field" style="max-width:480px;margin-top:10px"><label for="stkey">Your Stripe key (read-only)</label><input id="stkey" type="password" autocomplete="off" placeholder="rk_live_… or rk_test_…"><p class="hint">Create a restricted key in Stripe with read access to Customers and Subscriptions. It is used for this import only and is not saved.</p></div><p><button class="ghost" data-act="stripe">Import from Stripe and learn</button></p></details>
    <div id="box" aria-live="polite"></div></section>
  ${m ? `<p><a class="btn" href="#predict">Next: check your current customers</a></p>` : ""}`);
};
ACT.train = guard(async el => {
  const f = $("#trfile").files[0]; if (!f) return toast("Choose your customer file first.", true);
  el.disabled = true; const box = $("#box");
  try {
    box.innerHTML = `<p>Uploading your file…</p>`;
    const fd = new FormData(); fd.append("file", f); fd.append("purpose", "train");
    const d = await api("/datasets", { method: "POST", body: fd });
    const run = await runJob("/train", { dataset_id: d.id }, box, "Learning from your customers…");
    if (run.state !== "Completed") { box.innerHTML = failBox(run, "Please check the file and try again."); return; }
    toast("Done. The app has learned from your customers."); await refresh(); drawNav("train"); await VIEWS.train();
  } catch (e) { box.innerHTML = ""; throw e; } finally { el.disabled = false; }
});

ACT.stripe = guard(async el => {
  const key = $("#stkey").value.trim(); if (!key) return toast("Paste your Stripe key first.", true);
  el.disabled = true; const box = $("#box");
  try {
    box.innerHTML = `<p>Importing from Stripe…</p>`;
    const d = await api("/datasets/stripe", { json: { api_key: key } });
    const run = await runJob("/train", { dataset_id: d.id }, box, "Learning from your customers…");
    if (run.state !== "Completed") { box.innerHTML = failBox(run, "Please check the key and try again."); return; }
    toast("Done. The app has learned from your Stripe customers."); await refresh(); drawNav("train"); await VIEWS.train();
  } catch (e) { box.innerHTML = ""; throw e; } finally { el.disabled = false; }
});

/* ---------- 2. check customers ---------- */
VIEWS.predict = async () => {
  main(`<h1>Check your current customers</h1>
  <p class="lead">Choose a spreadsheet of the customers you have now, with the same columns as before (it does not need the "who left" column). The app shows who may leave soon and why, and writes an email draft for each customer at risk.</p>
  <section class="panelbox" aria-labelledby="peh"><h2 class="s" id="peh" style="margin-top:0">Your current customers</h2>
    <div class="field" style="max-width:480px"><label for="tefile">Spreadsheet (CSV file)</label><input type="file" id="tefile" accept=".csv,text/csv"></div>
    <p><button data-act="checkFile">Check this file</button></p><div id="check" aria-live="polite"></div><div id="box" aria-live="polite"></div></section>
  <div id="result"></div>`);
  if (S.pred) await showResult(S.pred);
};
ACT.checkFile = guard(async el => {
  const f = $("#tefile").files[0]; if (!f) return toast("Choose your customer file first.", true);
  el.disabled = true; const out = $("#check"); $("#box").innerHTML = ""; out.innerHTML = "";
  try {
    const fd = new FormData(); fd.append("file", f); fd.append("purpose", "test");
    const d = await api("/datasets", { method: "POST", body: fd }), mid = (ST.models.find(m => m.active) || ST.models[0]).id;
    const c = await api(`/models/${mid}/check/${d.id}`);
    if (c.status === "match") {
      out.innerHTML = `<div class="callout good" role="status"><p><b>This file looks right.</b> ${n0(c.rows)} customers found, and the columns match what the app learned.</p><p><button data-act="findRisk" data-ds="${d.id}" data-model="${mid}">Find who may leave</button></p></div>`;
      return;
    }
    const partial = c.status === "partial";
    const body = `<p>${esc(c.message)}</p>${c.missing.length ? `<p><b>Missing from your file:</b> ${c.missing.map(esc).join(", ")}</p>` : ""}<p><b>The app learned from these columns:</b> ${c.expected_columns.map(esc).join(", ")}</p>
      <p class="note"><b>General AI</b> reads whatever columns your file has and gives a rough estimate. It has not learned from your own customers, so it is less accurate than your trained model, but it lets you carry on.</p>`;
    const buttons = [{ label: "Choose another file", value: "cancel", cls: "ghost" }];
    if (partial) buttons.push({ label: "Continue with my trained model (less accurate)", value: "partial", cls: "ghost" });
    buttons.push({ label: "Use general AI instead", value: "general" });
    const pick = await choiceDlg(partial ? "Some columns are missing" : "This file does not match", body, buttons);
    if (pick === "cancel") { out.innerHTML = `<div class="callout warn" role="status"><p><b>${partial ? "Some columns are missing." : "This file does not match."}</b> ${esc(c.message)} Choose a file with the same columns, or press the button again and pick <i>Use general AI</i>.</p></div>`; return; }
    await startPrediction(d.id, mid, pick);
  } finally { el.disabled = false; }
});
ACT.findRisk = guard(async el => { el.disabled = true; try { await startPrediction(el.dataset.ds, el.dataset.model, "model"); } finally { el.disabled = false; } });
async function startPrediction(ds, mid, mode) {
  const box = $("#box"); $("#check").innerHTML = "";
  const body = { dataset_id: ds, allow_partial: mode === "partial", general: mode === "general" };
  if (mode !== "general") body.model_id = mid;
  const run = await runJob("/predict", body, box, mode === "general" ? "Reading your file with general AI…" : "Checking your customers…");
  if (run.state !== "Completed") { box.innerHTML = failBox(run, "Please check the file and try again."); return; }
  S.pred = run.id; saveS();
  const dr = await runJob(`/predictions/${run.id}/offers/generate`, undefined, box, "Writing an email draft for each customer at risk…");
  box.innerHTML = dr.state === "Completed" ? "" : `<div class="callout"><p>No email drafts were needed, or they could not be written this time.</p></div>`;
  await refresh(); await showResult(run.id);
}
async function showResult(pid) {
  const run = await api("/runs/" + pid); if (run.state !== "Completed" || !$("#result")) return;
  const d = run.result.dashboard, rev = /^[\d,]+/.exec(d.revenue_at_risk || "");
  const crmc = await api("/crm").catch(() => ({ configured: false })), pf = run.result.performance, al = run.result.alerts || {};
  $("#result").innerHTML = `<h2 class="s">Results</h2>
  ${run.result.general ? `<div class="callout warn"><p><b>General AI estimate.</b> This file did not match what the app learned, so these results come from a general model, not from your own customer history. Treat them as a rough guide.</p></div>` : ""}
  <div class="facts"><div><b>${n0(d.customers_scored)}</b><span>customers checked</span></div><div><b style="color:var(--hi)">${n0(d.high)}</b><span>likely to leave</span></div><div><b style="color:var(--med)">${n0(d.medium)}</b><span>may leave</span></div><div><b style="color:var(--lo)">${n0(d.low)}</b><span>probably staying</span></div></div>
  <p class="note">${pf ? `Checked ${n0(d.customers_scored)} customers in ${pf.seconds} seconds. ` : ""}${n0(al.at_risk_count || 0)} customers are at or above your alert level (${Math.round((al.threshold || 0) * 100)}%).</p>
  ${automationHtml(run.result.automation || {})}
  ${rev ? `<p class="note">About ${esc(rev[0])} of monthly income belongs to customers who are likely to leave (an estimate).</p>` : ""}
  ${(d.top_factors || []).length ? `<h2 class="s">Why customers may leave</h2><ul class="clean">${d.top_factors.slice(0, 4).map(([f, c]) => `<li>${esc(nice(f))} <span class="note">(the main reason for ${n0(c)} customers)</span></li>`).join("")}</ul>` : ""}
  ${(d.insights || []).slice(0, 2).map(i => `<p>${esc(i)}</p>`).join("")}
  ${d.drift && d.drift.status !== "stable" ? `<div class="callout warn"><p><b>Your customers now look different from the ones the app learned from.</b> The results may be less reliable. Teach the app again with newer data (step 1).</p></div>` : ""}
  <p class="row"><a class="btn" href="#offers">See the email drafts</a><button class="ghost" data-act="dlResults">Download results (CSV)</button></p>
  <section class="panelbox" aria-labelledby="crmh"><h2 class="s" id="crmh" style="margin-top:0">Send these results to your CRM</h2>
  ${crmc.configured ? `<p class="note">Sends each customer's id, chance of leaving, main reasons and email-draft status to <b>${esc(crmc.host)}</b>. Names, emails and phone numbers are never sent.</p>
    <div class="row" style="align-items:flex-end"><div><label for="crmlvl">Send customers at or above</label><select id="crmlvl"><option>Medium</option><option>High</option><option>Low</option></select></div><button class="ghost" data-act="crmPush" data-id="${run.id}">Send to my CRM</button></div><div id="crmlog" aria-live="polite"></div>`
    : `<p class="note">You have not connected a CRM yet. You can do that in <a href="#settings">Settings</a>.</p>`}</section>
  <h2 class="s">Your customers</h2>
  <div class="row" style="align-items:flex-end"><div class="grow"><label for="cq">Find a customer</label><input id="cq" type="search" placeholder="Customer id, name or email" autocomplete="off"></div>
  <div><label for="clv">Show</label><select id="clv"><option value="">Everyone</option><option value="High">Likely to leave</option><option value="Medium">May leave</option><option value="Low">Probably staying</option></select></div></div>
  <div id="clist" aria-live="polite"></div>`;
  await custLoad(); if (crmc.configured) crmLog(run.id).catch(() => {});
}
function automationHtml(au) {
  const out = [];
  if (au.crm) out.push(`Results were sent to your CRM automatically: ${esc(au.crm.status)}.`);
  if (au.retrain) out.push(au.retrain.started ? `The app started learning again by itself (${esc(au.retrain.reason)}).` : `Your customers now look different from before. ${esc(au.retrain.reason)}.`);
  if (au.error) out.push("One automatic step did not finish. Your results are not affected.");
  return out.length ? `<div class="callout"><p><b>Automatic steps</b></p><ul class="clean">${out.map(x => `<li>${x}</li>`).join("")}</ul></div>` : "";
}
async function crmLog(id) {
  const l = await api(`/predictions/${id}/crm`), el = $("#crmlog"); if (!el) return;
  el.innerHTML = l.length ? `<div class="tw"><table><thead><tr><th>When</th><th>Result</th><th>Customers</th><th>Details</th></tr></thead><tbody>${l.map(x => `<tr><td>${when(x.created)}</td><td>${x.status === "Completed" ? "Sent" : x.status === "Running" ? "Sending…" : "Not sent"}</td><td>${n0(x.records)}</td><td>${esc(x.detail)}</td></tr>`).join("")}</tbody></table></div>` : "";
  if (l[0] && l[0].status === "Running") setTimeout(() => crmLog(id).catch(() => {}), 1500);
}
ACT.crmPush = guard(async el => {
  el.disabled = true;
  try { await api(`/predictions/${el.dataset.id}/crm/push`, { json: { min_level: $("#crmlvl").value } }); toast("Sending to your CRM…"); await crmLog(el.dataset.id); } finally { el.disabled = false; }
});
const RISK = { High: "Likely to leave", Medium: "May leave", Low: "Probably staying" };
async function custLoad() {
  const el = $("#clist"); if (!el || !S.pred) return;
  const r = await api(`/predictions/${S.pred}/customers?limit=50&level=${encodeURIComponent($("#clv").value)}&q=${encodeURIComponent($("#cq").value.trim())}`);
  el.innerHTML = r.items.length ? `<p class="note">Showing ${n0(r.items.length)} of ${n0(r.total)}, highest chance of leaving first.</p><div class="tw"><table><thead><tr><th>Customer</th><th>Plan</th><th>Chance of leaving</th><th>Main reasons</th></tr></thead><tbody>${r.items.map(c => `<tr><td>${esc(c.customer_id)}</td><td>${esc(c.plan || "")}</td><td><span class="tag ${c.risk_level}">${RISK[c.risk_level] || c.risk_level}</span> ${Math.round(c.churn_score * 100)}%</td><td>${c.top_factors.slice(0, 2).map(f => esc(nice(f.feature) + (dirText(f.direction) ? ": " + dirText(f.direction) : ""))).join("<br>")}</td></tr>`).join("")}</tbody></table></div>` : `<p class="note">No customers match.</p>`;
}
ACT.dlResults = guard(() => download(`/predictions/${S.pred}/export.csv`, `customers_${S.pred}.csv`));

/* ---------- 3. email drafts ---------- */
const OF = { q: "", level: "", status: "", items: [], total: 0 };
VIEWS.offers = async () => {
  if (!S.pred) return main(`<h1>Email drafts</h1><p class="lead">There is nothing here yet. Check your customers first and the drafts will appear.</p><p><a class="btn" href="#predict">Check customers</a></p>`);
  Object.assign(OF, { q: "", level: "", status: "", items: [], total: 0 });
  main(`<h1>Email drafts</h1><p class="lead">One email draft for each customer who may leave. Read it, change it if you like, then copy it or open it in your own email app. <b>Nothing is sent from this page</b>, so you stay in control of who gets an email.</p>
  <div class="row" style="align-items:flex-end"><div class="grow"><label for="ofq">Find a customer</label><input id="ofq" type="search" placeholder="Name, email, customer id, plan or offer" autocomplete="off"></div>
  <div><label for="oflv">Risk</label><select id="oflv"><option value="">All</option><option value="High">Likely to leave</option><option value="Medium">May leave</option></select></div>
  <div><label for="ofst">Show</label><select id="ofst"><option value="">All drafts</option><option value="Pending">Not done yet</option><option value="Approved">Done</option></select></div></div>
  <p class="row"><button class="ghost" data-act="dlDrafts">Download all drafts (CSV)</button></p><div id="oflist" aria-live="polite"></div>`);
  await offersLoad(true);
};
async function offersLoad(reset) {
  if (reset) OF.items = [];
  const p = new URLSearchParams({ q: OF.q, level: OF.level, status: OF.status, limit: 25, offset: OF.items.length });
  const r = await api(`/predictions/${S.pred}/offers?${p}`); OF.items = OF.items.concat(r.items); OF.total = r.total; drawOffers();
}
function drawOffers() {
  const el = $("#oflist"); if (!el) return;
  if (!OF.items.length) { el.innerHTML = `<p class="note">${OF.q || OF.level || OF.status ? "No drafts match your search." : "No drafts were needed. None of your customers are at risk right now."}</p>`; return; }
  el.innerHTML = `<p class="note">Showing ${n0(OF.items.length)} of ${n0(OF.total)} drafts, customers most likely to leave first.</p>` + OF.items.map((o, i) => {
    const who = o.name || o.customer_id, done = o.status === "Approved";
    return `<details class="panelbox" style="padding:12px 16px"><summary style="cursor:pointer"><b>${esc(who)}</b> ${o.name ? `<span class="note">(${esc(o.customer_id)})</span>` : ""} <span class="tag ${o.level}">${RISK[o.level] || o.level}</span> <span class="note">${esc(o.offer_type)}</span> ${done ? `<span class="tag Approved">Done</span>` : ""}</summary>
      <p class="note">To: ${o.has_email ? esc(o.email) : "no email address in your file"}</p>
      <div class="field"><label for="sj${i}">Subject</label><input id="sj${i}" type="text" maxlength="120" value="${esc(o.subject)}"></div>
      <div class="field"><label for="bd${i}">Email</label><textarea id="bd${i}" rows="9" maxlength="2000">${esc(o.body)}</textarea></div>
      <p class="row"><button data-act="copyDraft" data-i="${i}">Copy email</button>${o.has_email ? `<button class="ghost" data-act="mailDraft" data-i="${i}">Open in my email app</button>` : ""}<button class="ghost" data-act="saveDraft" data-i="${i}">Save my changes</button>${done ? "" : `<button class="quiet" data-act="doneDraft" data-i="${i}">Mark as done</button>`}</p>
      <p class="note">Why this offer: ${esc(plain(o.rationale))}</p></details>`;
  }).join("") + (OF.items.length < OF.total ? `<p><button class="ghost" data-act="moreDrafts">Show more</button></p>` : "");
}
const plain = s => String(s || "").replace(/\s*\(score [\d.]+\)/g, "").replace(/_/g, " ");
const draftText = i => ({ subject: $(`#sj${i}`).value, body: $(`#bd${i}`).value });
ACT.moreDrafts = guard(() => offersLoad(false));
ACT.dlDrafts = guard(() => download(`/predictions/${S.pred}/offers/export.csv`, `email_drafts_${S.pred}.csv`));
ACT.copyDraft = guard(async el => {
  const d = draftText(+el.dataset.i), t = `Subject: ${d.subject}\n\n${d.body}`;
  try { await navigator.clipboard.writeText(t); } catch (e) { const a = document.createElement("textarea"); a.value = t; document.body.appendChild(a); a.select(); document.execCommand("copy"); a.remove(); }
  toast("Copied. Paste it into your email.");
});
ACT.mailDraft = el => { const o = OF.items[+el.dataset.i], d = draftText(+el.dataset.i); location.href = `mailto:${o.email}?subject=${encodeURIComponent(d.subject)}&body=${encodeURIComponent(d.body)}`; };
ACT.saveDraft = guard(async el => {
  const o = OF.items[+el.dataset.i], d = draftText(+el.dataset.i);
  await api(`/predictions/${S.pred}/offers/${encodeURIComponent(o.customer_id)}/message`, { method: "PUT", json: d }); Object.assign(o, d); toast("Saved.");
});
ACT.doneDraft = guard(async el => {
  const o = OF.items[+el.dataset.i];
  await api(`/predictions/${S.pred}/offers/approve`, { json: { customer_ids: [o.customer_id] } }); o.status = "Approved"; drawOffers(); toast("Marked as done.");
});

/* ---------- ask a question (only when the AI helper is available) ---------- */
VIEWS.ask = async () => {
  if (!S.pred) return main(`<h1>Ask a question</h1><p class="lead">Check your customers first, then you can ask questions about the results.</p><p><a class="btn" href="#predict">Check customers</a></p>`);
  main(`<h1>Ask a question</h1><p class="lead">Ask about your results in plain words, for example "Which plan has the most customers at risk?" or "Why might customer 1042 leave?"</p>
  <div class="field" style="max-width:640px"><label for="aq">Your question</label><textarea id="aq" rows="3" maxlength="500"></textarea></div><p><button data-act="ask">Ask</button></p><div id="aans" aria-live="polite"></div>`);
};
ACT.ask = guard(async el => {
  const q = $("#aq").value.trim(); if (!q) return toast("Type a question first.", true);
  el.disabled = true; $("#aans").innerHTML = `<p class="note">Thinking…</p>`;
  try { const r = await api(`/predictions/${S.pred}/analyst`, { json: { question: q } }); $("#aans").innerHTML = `<div class="callout"><p style="white-space:pre-wrap">${esc(r.answer)}</p></div>`; }
  catch (e) { $("#aans").innerHTML = `<div class="callout bad"><p>I could not answer that right now. Please try again in a moment.</p></div>`; }
  finally { el.disabled = false; }
});

/* ---------- settings ---------- */
VIEWS.settings = async () => {
  const c = await api("/config"), users = ME.role === "admin" ? await api("/admin/users") : null, crmc = await api("/crm");
  const pct = k => Math.round(c[k] * 100), F = (k, l, h) => `<div class="field"><label for="c_${k}">${l}</label><input id="c_${k}" type="number" min="1" max="99" step="1" value="${pct(k)}"><p class="hint">${h}</p></div>`;
  main(`<h1>Settings</h1>
  <h2 class="s">When should the app warn you?</h2><form data-form="cfg" style="max-width:520px">
    ${F("medium_threshold", "A customer \"may leave\" from this chance (%)", "Customers at or above this chance are shown as \"may leave\".")}
    ${F("high_threshold", "A customer is \"likely to leave\" from this chance (%)", "Must be higher than the number above.")}
    ${F("alert_threshold", "Draft an email when the chance is at least (%)", "Customers at or above this chance get an email draft.")}
    <button type="submit">Save</button></form>
  <h2 class="s">Learn again and share results</h2><form data-form="auto" style="max-width:520px">
    <div class="field"><label for="c_auto_retrain">Let the app learn again by itself</label><select id="c_auto_retrain"><option value="0" ${+c.auto_retrain ? "" : "selected"}>No</option><option value="1" ${+c.auto_retrain ? "selected" : ""}>Yes</option></select><p class="hint">When you have uploaded newer customers with a "who left" column, the app learns from them on the schedule below, or as soon as your customers start to look different.</p></div>
    <div class="field"><label for="c_retrain_days">Check every … days (0 = only when customers look different)</label><input id="c_retrain_days" type="number" min="0" max="365" step="1" value="${c.retrain_days}"></div>
    <div class="field"><label for="c_crm_auto_push">Send results to my CRM after every check</label><select id="c_crm_auto_push"><option value="0" ${+c.crm_auto_push ? "" : "selected"}>No</option><option value="1" ${+c.crm_auto_push ? "selected" : ""}>Yes</option></select><p class="hint">Needs a CRM connection below.</p></div>
    <button type="submit">Save</button></form>
  <h2 class="s">Connect your CRM</h2><div class="callout ${crmc.configured ? "good" : ""}"><p><b>${crmc.configured ? "Connected to " + esc(crmc.host) + "." : "Not connected."}</b> Results are sent as a secure message to a web address you choose (for example one made with Zapier, Make or your own system). Only customer ids, chances, reasons and draft status are sent.</p></div>
  <form data-form="crm" style="max-width:520px"><div class="field"><label for="crm_url">Web address (https://…)</label><input id="crm_url" type="url" placeholder="https://hooks.example.com/churn" autocomplete="off" required></div>
    <div class="field"><label for="crm_secret">Secret word (optional)</label><input id="crm_secret" type="password" autocomplete="off"><p class="hint">If you set one, every message is signed with it so your CRM can check it really came from here.</p></div>
    <p class="row"><button type="submit">${crmc.configured ? "Replace connection" : "Connect"}</button>${crmc.configured ? `<button type="button" class="ghost" data-act="crmTest">Send a test message</button><button type="button" class="sm danger" data-act="crmRemove">Disconnect</button>` : ""}</p></form>
  ${AUTHCFG.ephemeral_storage ? `<div class="callout warn"><p><b>Saved data may be erased.</b> This site is on temporary storage, so files and drafts disappear whenever it restarts${AUTHCFG.accounts_kept ? ", but accounts are kept in the connected database" : ", and accounts can disappear too"}. Ask whoever runs the site to attach a permanent disk (see the setup guide).</p></div>` : ""}
  ${users ? `<h2 class="s">People using this site</h2><p class="note">You can pause an account or set a new password for someone who forgot theirs. You cannot see anyone else's customers.</p><div class="tw"><table><thead><tr><th>Username</th><th>Last sign-in</th><th>Status</th><th></th></tr></thead><tbody>${users.map(x => `<tr><td>${esc(x.username)}${x.role === "admin" ? ` <span class="tag on">Admin</span>` : ""}</td><td>${x.last_login ? when(x.last_login) : ""}</td><td>${x.disabled ? "Paused" : "Active"}</td><td>${x.id === ME.id ? "" : `<button class="sm quiet" data-act="adminPw" data-id="${x.id}" data-u="${esc(x.username)}">Set new password</button> <button class="sm quiet" data-act="adminToggle" data-id="${x.id}" data-to="${x.disabled ? "enable" : "disable"}">${x.disabled ? "Turn on" : "Pause"}</button>`}</td></tr>`).join("")}</tbody></table></div>` : ""}
  <h2 class="s">Your account</h2><p>You are signed in as <b>${esc(ME.name)}</b> (${esc(ME.username)}). Your files, what the app learned and your email drafts are visible only to you.</p>
  <form data-form="pw" style="max-width:520px"><div class="field"><label for="pw_cur">Current password</label><input id="pw_cur" type="password" autocomplete="current-password" required></div>
    <div class="field"><label for="pw_new">New password</label><input id="pw_new" type="password" autocomplete="new-password" minlength="8" required><p class="hint">At least 8 characters.</p></div><button type="submit" class="ghost">Change my password</button></form>
  <p class="row"><button class="sm quiet" data-act="signOut">Sign out</button><button class="sm danger" data-act="deleteAccount">Delete my account and everything in it</button></p>`);
};
ACT.crmTest = guard(async () => { const r = await api("/crm/test", { method: "POST" }); toast(`Your CRM answered (${r.attempts} attempt${r.attempts > 1 ? "s" : ""}).`); });
ACT.crmRemove = guard(async () => { await api("/crm", { method: "DELETE" }); toast("CRM disconnected."); VIEWS.settings(); });
ACT.adminPw = guard(async el => {
  const pick = await choiceDlg("Set a new password", `<p>Choose a new password for <b>${esc(el.dataset.u)}</b>. Tell them the new password; they can change it after signing in.</p><div class="field"><label for="npw">New password</label><input id="npw" type="text" autocomplete="off" minlength="8"></div>`, [{ label: "Cancel", value: "cancel", cls: "ghost" }, { label: "Save password", value: "ok" }]);
  if (pick !== "ok") return;
  await api(`/admin/users/${el.dataset.id}/password`, { json: { password: $("#npw").value } }); toast("New password saved.");
});
ACT.adminToggle = guard(async el => { await api(`/admin/users/${el.dataset.id}/${el.dataset.to}`, { method: "POST" }); VIEWS.settings(); });
ACT.deleteAccount = guard(async () => {
  if (!await confirmDlg("Delete your account?", "<p>This permanently deletes your account, your uploaded files, what the app learned and all your email drafts. It cannot be undone.</p>", "Delete everything")) return;
  await api("/auth/account", { method: "DELETE" }); toast("Your account has been deleted."); signedOut();
});

/* ---------- events ---------- */
document.addEventListener("click", e => { const el = e.target.closest("[data-act]"); if (el && ACT[el.dataset.act]) { e.preventDefault(); ACT[el.dataset.act](el, e); } });
document.addEventListener("submit", guard(async e => {
  const f = e.target.dataset.form; if (!f) return; e.preventDefault();
  if (f === "auth") return doAuth(e.target.dataset.mode);
  if (f === "pw") { await api("/auth/password", { json: { current: $("#pw_cur").value, password: $("#pw_new").value } }); toast("Your password was changed."); return VIEWS.settings(); }
  if (f === "crm") { await api("/crm", { method: "PUT", json: { url: $("#crm_url").value.trim(), secret: $("#crm_secret").value } }); toast("CRM connected."); return VIEWS.settings(); }
  if (f === "auto") {
    await api("/config", { json: { auto_retrain: +$("#c_auto_retrain").value, retrain_days: parseInt($("#c_retrain_days").value || "0", 10), crm_auto_push: +$("#c_crm_auto_push").value } });
    toast("Saved."); return VIEWS.settings();
  }
  if (f === "cfg") {
    const body = {}; e.target.querySelectorAll("input").forEach(i => (body[i.id.slice(2)] = (parseFloat(i.value) || 0) / 100));
    await api("/config", { json: body }); toast("Saved."); VIEWS.settings();
  }
}));
let timer; document.addEventListener("input", e => {
  const id = e.target.id; if (!["ofq", "cq"].includes(id)) return; clearTimeout(timer);
  timer = setTimeout(guard(async () => { if (id === "ofq") { OF.q = e.target.value.trim(); await offersLoad(true); } else await custLoad(); }), 300);
});
document.addEventListener("change", e => {
  if (e.target.id === "oflv") { OF.level = e.target.value; guard(offersLoad)(true); }
  if (e.target.id === "ofst") { OF.status = e.target.value; guard(offersLoad)(true); }
  if (e.target.id === "clv") guard(custLoad)();
});
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});

/* ---------- start ---------- */
(async () => {
  AUTHCFG = await fetch(API + "/auth/config").then(r => r.json()).catch(() => ({}));
  if (!TOKEN) return showAuth();
  try { ME = await api("/auth/me"); } catch (e) { if (TOKEN) main(`<h1>Cannot reach the server</h1><p>${esc(e.message)}</p><p><button data-act="reload">Try again</button></p>`); return; }
  await route();
})();
