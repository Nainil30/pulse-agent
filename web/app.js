// Pulse Agent dashboard - plain JS, no build step.
// One rejoinable SSE stream (/api/stream) drives everything live.
const $ = (s) => document.querySelector(s);
const api = async (path, opts = {}) => {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.detail || r.statusText);
  return body;
};
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const md = (s) => esc(s).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/\*(.+?)\*/g, "<i>$1</i>");

let current = null;
let lastEventId = 0;
let streamingBubble = null;

// ------------------------------------------------------------------ threads
async function loadThreads() {
  const threads = await api("/api/threads");
  const ul = $("#threadList");
  ul.innerHTML = "";
  for (const t of threads) {
    const li = document.createElement("li");
    li.className = t.id === current ? "active" : "";
    li.innerHTML = `${esc(t.title)}<small>${esc(t.channel)} · ${esc(t.id)}</small>`;
    li.onclick = () => openThread(t.id, t.title);
    ul.appendChild(li);
  }
  if (!current && threads.length) openThread(threads[0].id, threads[0].title);
}

async function openThread(id, title) {
  current = id;
  $("#threadTitle").textContent = title || id;
  localStorage.setItem("pulse.thread", id);
  const { messages, interrupts } = await api(`/api/threads/${id}/messages`);
  const box = $("#messages");
  box.innerHTML = "";
  streamingBubble = null;
  for (const m of messages) {
    if (m.role === "user") addMsg("user", m.content);
    else if (m.role === "assistant") addMsg("assistant", m.content);
    else if (m.role === "tool_call") addStep(`→ calls ${m.content}`);
    else if (m.role === "tool") addStep(`← ${m.name}: ${m.status}`, m.status === "error" ? "block" : "");
  }
  renderApprovalBar(interrupts);
  loadThreads();
}

function addMsg(role, text) {
  const d = document.createElement("div");
  d.className = `msg ${role}`;
  d.innerHTML = md(text);
  $("#messages").appendChild(d);
  $("#messages").scrollTop = 1e9;
  return d;
}
function addStep(text, cls = "") {
  const d = document.createElement("div");
  d.className = `msg step ${cls}`;
  d.textContent = text;
  $("#messages").appendChild(d);
  $("#messages").scrollTop = 1e9;
}

// ------------------------------------------------------------------ approvals
function renderApprovalBar(interrupts) {
  const bar = $("#approvalBar");
  if (!interrupts || !interrupts.length) { bar.classList.add("hidden"); return; }
  bar.classList.remove("hidden");
  bar.innerHTML = interrupts.map((i) => approvalCard(current, i)).join("");
}
function approvalCard(threadId, i) {
  return `<div><b>Approval needed:</b> ${esc(i.name)}
    <pre>${esc(JSON.stringify(i.args, null, 1))}</pre>
    <div class="row">
      <button onclick="decide('${threadId}','${i.id}','approve')">Approve</button>
      <button onclick="decide('${threadId}','${i.id}','reject')">Reject…</button>
      <button onclick="decide('${threadId}','${i.id}','edit')">Edit fee…</button>
    </div></div>`;
}
window.decide = async (threadId, iid, type) => {
  let decision = { type };
  if (type === "reject") decision.message = prompt("Why? (the agent will learn from this when it dreams)", "Too expensive - try a cheaper option first") || "Rejected";
  if (type === "edit") {
    const item = (await api(`/api/threads/${threadId}/messages`)).interrupts.find((x) => x.id === iid);
    const fee = parseFloat(prompt("New expedite fee (USD)", item.args.expedite_fee_usd));
    decision = { type: "edit", edited_action: { name: item.name, args: { ...item.args, expedite_fee_usd: fee } } };
  }
  try { await api(`/api/approvals/${threadId}`, { method: "POST", body: JSON.stringify({ decisions: { [iid]: decision } }) }); }
  catch (e) { alert(e.message); }
  $("#approvalBar").classList.add("hidden");
  refreshSide();
};

// ------------------------------------------------------------------ composer
$("#composer").onsubmit = async (e) => {
  e.preventDefault();
  const text = $("#input").value.trim();
  if (!text || !current) return;
  $("#input").value = "";
  try {
    await api(`/api/threads/${current}/runs`, { method: "POST", body: JSON.stringify({ message: text, multitask: $("#multitask").value }) });
  } catch (err) { addStep(`✖ ${err.message}`, "block"); }
};
document.querySelectorAll(".chip").forEach((c) => (c.onclick = () => { $("#input").value = c.textContent; $("#composer").requestSubmit(); }));
$("#btnNewThread").onclick = async () => {
  const t = await api("/api/threads", { method: "POST", body: JSON.stringify({ title: prompt("Thread title", "New conversation") || "New conversation" }) });
  openThread(t.id, t.title);
};

// ------------------------------------------------------------------ header actions
$("#btnAdvance").onclick = async () => { const r = await api("/api/world/advance", { method: "POST" }); log(`advanced to day ${r.sim_day}; ${r.events.length} supplier notice(s)`); refreshSide(); };
$("#btnDelay").onclick = async () => { await api("/api/webhooks/supplier", { method: "POST", body: JSON.stringify({ po: "PO-1001", delay_days: 6 }) }); log("webhook: PO-1001 delayed 6 days -> run queued on Supplier inbox"); };
$("#btnDream").onclick = async () => { const r = await api("/api/dream", { method: "POST" }); alert(r.learned.length ? "Learned:\n- " + r.learned.join("\n- ") : "Nothing new to learn since the last dream."); refreshSide(); };
$("#btnKill").onclick = async () => {
  const on = !$("#btnKill").classList.contains("on");
  await api(`/api/kill?on=${on}`, { method: "POST" });
  refreshSide();
};

// ------------------------------------------------------------------ side panels
document.querySelectorAll(".tabs button").forEach((b) => (b.onclick = () => {
  document.querySelectorAll(".tabs button").forEach((x) => x.classList.toggle("active", x === b));
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("hidden", t.id !== `tab-${b.dataset.tab}`));
  refreshSide();
}));

async function refreshSide() {
  const s = await api("/api/state");
  $("#provider").textContent = `LLM: ${s.provider}`;
  $("#simday").textContent = `sim day ${s.sim_day}`;
  $("#budget").textContent = `model calls/h ${s.model_calls_last_hour}/${s.model_calls_cap}`;
  $("#queue").textContent = `queued ${s.counts.queued || 0} · running ${s.counts.running || 0}`;
  $("#btnKill").classList.toggle("on", s.kill_switch === "on");
  $("#btnKill").textContent = s.kill_switch === "on" ? "Kill switch: ON" : "Kill switch";
  const ld = s.risks.filter((r) => r.tier === "A" && r.level === "line_down").length;
  $("#goalBox").innerHTML = s.goal ? `<div><b>Goal:</b> ${esc(s.goal.statement)}</div>
     <div>Tier-A line-down parts now: <b class="${ld <= s.goal.target ? "ok" : "bad"}">${ld}</b> (target ${s.goal.target})</div>` : "";
  drawChart(s.goal_history);
  $("#riskBody").innerHTML = s.risks.map((r) => `<tr><td title="${esc(r.name)}">${r.part_id}</td><td>${r.tier}</td>
     <td><span class="lvl ${r.level}">${r.level}</span></td><td>${r.stockout_day ? r.stockout_day + "d" : "-"}</td>
     <td>${r.next_po || "-"} ${r.next_po_eta != null ? "(" + r.next_po_eta + "d)" : ""}</td></tr>`).join("");
  const ob = await api("/api/outbox");
  $("#outbox").innerHTML = ob.map((o) => `<li><b>${esc(o.subject)}</b><br>${esc(o.to_supplier)} · fee $${o.expedite_fee_usd}</li>`).join("") || "<li>empty</li>";

  const appr = await api("/api/approvals");
  $("#apprCount").textContent = appr.length;
  $("#apprCount").classList.toggle("hidden", !appr.length);
  $("#approvalList").innerHTML = appr.map((a) => `<div class="card"><h5>${esc(a.title)}</h5>${a.interrupts.map((i) => approvalCard(a.thread_id, i)).join("")}</div>`).join("")
    || `<p class="hint">No pending approvals. Risky tools (supplier emails) pause here; the run holds no compute while it waits.</p>`;

  const mem = await api("/api/memory");
  const memList = (items, scope) => items.map((m) => `<div class="mem"><span>${esc(m.text)}</span>${scope ? `<button class="small" onclick="forget('${scope}','${m.key}')">forget</button>` : ""}</div>`).join("") || `<p class="hint">empty</p>`;
  $("#memoryBox").innerHTML = `<div class="card"><h5>User memory (${esc(s.user)})</h5>${memList(mem.user, "user")}</div>
    <div class="card"><h5>Agent memory (learned by dreaming)</h5>${memList(mem.agent, "agent")}</div>
    <div class="card"><h5>Org policies (read-only)</h5>${memList(mem.org)}</div>`;

  const sch = await api("/api/schedules");
  $("#scheduleList").innerHTML = sch.map((x) => `<div class="card"><h5>${esc(x.name)} ${x.active ? "" : "(paused)"}</h5>
    <div class="meta">${esc(x.spec)} · by ${esc(x.created_by)} · next ${esc(x.next_run_at || "-")}</div>
    <div class="meta">${esc(x.prompt || x.job)}</div>
    <div class="row"><button class="small" onclick="runSched('${x.id}')">Run now</button>
    <button class="small" onclick="toggleSched('${x.id}')">${x.active ? "Pause" : "Resume"}</button></div></div>`).join("");

  const runs = await api("/api/runs?limit=25");
  $("#runList").innerHTML = runs.map((r) => `<div class="run-row mem" onclick="showTrace('${r.id}')"><span>${esc(r.kind)} · ${esc(r.title || r.thread_id)}</span><span>${esc(r.status)}</span></div>`).join("");
}
window.forget = async (scope, key) => { await api(`/api/memory/${scope}/${key}`, { method: "DELETE" }); refreshSide(); };
window.runSched = async (id) => { await api(`/api/schedules/${id}/run`, { method: "POST" }); refreshSide(); };
window.toggleSched = async (id) => { await api(`/api/schedules/${id}/toggle`, { method: "POST" }); refreshSide(); };
window.showTrace = async (id) => {
  const rows = await api(`/api/runs/${id}/trace`);
  $("#traceBox").innerHTML = `<h4>Trajectory of ${id}</h4>` + (rows.map((r) => `<div class="tr ${r.kind}"><b>${r.kind}</b> ${esc(r.name)} ${r.latency_ms != null ? `· ${r.latency_ms} ms` : ""}
     <pre>${esc(JSON.stringify(r.detail, null, 1)).slice(0, 700)}</pre></div>`).join("") || "<p class='hint'>no steps</p>");
};
$("#schedForm").onsubmit = async (e) => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  try { await api("/api/schedules", { method: "POST", body: JSON.stringify({ ...f, thread_id: current }) }); refreshSide(); }
  catch (err) { alert(err.message); }
};

function drawChart(hist) {
  const c = $("#goalChart"), ctx = c.getContext("2d");
  c.width = c.clientWidth * devicePixelRatio; c.height = 90 * devicePixelRatio;
  ctx.scale(devicePixelRatio, devicePixelRatio);
  const w = c.clientWidth, h = 90;
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = "#8b93a7"; ctx.font = "11px sans-serif";
  ctx.fillText("Goal metric over time (Tier-A line-down parts, lower is better)", 8, 14);
  if (!hist || hist.length < 1) { ctx.fillText("no data yet - ask for a pulse brief", 8, 50); return; }
  const max = Math.max(3, ...hist.map((x) => x.line_down_parts));
  ctx.strokeStyle = "#ff5c6c"; ctx.lineWidth = 2; ctx.beginPath();
  hist.forEach((p, i) => {
    const x = 10 + (i * (w - 20)) / Math.max(1, hist.length - 1);
    const y = h - 10 - (p.line_down_parts / max) * (h - 30);
    i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
    ctx.fillStyle = "#ff5c6c"; ctx.fillRect(x - 2, y - 2, 4, 4);
  });
  ctx.stroke();
}

// ------------------------------------------------------------------ live stream (rejoinable)
function log(text) {
  const li = document.createElement("li");
  li.textContent = `${new Date().toLocaleTimeString()}  ${text}`;
  $("#activity").prepend(li);
}
let refreshTimer = null;
const refreshSoon = () => { clearTimeout(refreshTimer); refreshTimer = setTimeout(refreshSide, 300); };

function connect() {
  const es = new EventSource(`/api/stream?after=${lastEventId}`);
  es.onopen = () => $("#liveDot").classList.add("live");
  es.onerror = () => $("#liveDot").classList.remove("live"); // browser auto-reconnects with Last-Event-ID
  es.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    lastEventId = ev.id;
    log(`[${ev.thread_id}] ${ev.type}${ev.data && ev.data.name ? " " + ev.data.name : ""}`);
    if (ev.thread_id === current) renderEvent(ev);
    if (["run_done", "run_awaiting_approval", "run_error", "run_cancelled", "schedule_fired", "run_queued"].includes(ev.type)) { refreshSoon(); loadThreads(); }
  };
}
function renderEvent(ev) {
  const d = ev.data || {};
  switch (ev.type) {
    case "user_message": addMsg("user", d.content); break;
    case "run_started": addStep(`▶ run started (${d.kind}, attempt ${d.attempt})`); break;
    case "model_call": addStep(`🧠 model (${d.model}, ${d.latency_ms} ms)${d.tool_calls.length ? " → " + d.tool_calls.join(", ") : ""}`); break;
    case "tool_end": addStep(`🔧 ${d.name} · ${d.status} · ${d.latency_ms} ms`, d.status === "error" ? "block" : ""); break;
    case "policy_block": addStep(`⛔ policy blocked ${d.name}: ${d.reason}`, "block"); break;
    case "token": if (!streamingBubble) streamingBubble = addMsg("assistant", ""); streamingBubble.textContent += d.text; break;
    case "assistant_message": if (streamingBubble) { streamingBubble.innerHTML = md(d.content); streamingBubble = null; } else addMsg("assistant", d.content); break;
    case "approval_required": addStep("⏸ paused for human approval (no compute used while waiting)", "wait"); renderApprovalBar(d.interrupts); break;
    case "run_recovered": addStep("♻ recovered after restart - resuming from last checkpoint", "wait"); break;
    case "run_retry": addStep(`↻ retrying after error: ${d.error}`, "wait"); break;
    case "run_error": addStep(`✖ ${d.error}`, "block"); break;
    case "run_cancelled": addStep(`■ run cancelled: ${d.reason || ""}`, "block"); break;
    case "run_queued": if (d.queue_position) addStep(`⧗ queued behind ${d.queue_position} active run(s) (double-texting: enqueue)`); break;
  }
}

(async function init() {
  const threads = await api("/api/threads");
  const saved = threads.find((t) => t.id === localStorage.getItem("pulse.thread")) || threads[0];
  if (saved) await openThread(saved.id, saved.title);
  else await loadThreads();
  // start the live stream from "now" so old events aren't replayed into the chat
  lastEventId = (await api("/api/state")).last_event_id;
  connect();
  refreshSide();
  setInterval(refreshSide, 15000);
})();
