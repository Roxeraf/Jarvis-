import { Call } from "./voice.js";

const $ = (id) => document.getElementById(id);
const evidence = new Map(); // full evidence texts never change, so each is fetched once
const FINAL = ["succeeded", "needs_attention", "failed", "cancelled"];
const STATE = {
  awaiting_approval: "Waiting for you", queued: "Queued", implementing: "Building", testing: "Testing",
  reviewing: "Reviewing", evaluating: "Judging", succeeded: "Verified", needs_attention: "Needs you",
  failed: "Failed", cancelled: "Cancelled",
};
const state = { me: null, context: null, projects: [], conversations: [], jobs: [], approvals: [], status: null, conv: null, live: {}, tools: {}, call: null, drafts: {} };

// -- helpers -------------------------------------------------------------------------------------------------

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "class") node.className = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

class ApiError extends Error { constructor(message, status) { super(message); this.status = status; } }

async function api(method, path, body) {
  let response;
  try {
    response = await fetch(`/api/v1${path}`, { method, headers: body ? { "Content-Type": "application/json" } : {}, body: body && JSON.stringify(body) });
  } catch { throw new ApiError("JARVIS cannot be reached. Is it running on your computer?", 0); }
  const data = await response.json().catch(() => ({}));
  if (response.status === 401 && path !== "/login") { showLogin(); throw new ApiError("Sign in again", 401); }
  if (!response.ok) throw new ApiError(typeof data.detail === "string" ? data.detail : "Check what you entered", response.status);
  return data;
}

let toastTimer;
function toast(text) {
  $("toast").textContent = text;
  $("toast").classList.add("on");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").classList.remove("on"), 4500);
}
const attempt = (action) => async (event) => {
  event?.preventDefault?.();
  try { await action(event); } catch (error) { if (error.status !== 401) toast(error.message); }
};
const newKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
const clock = (seconds) => new Date(seconds * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const day = (seconds) => {
  const date = new Date(seconds * 1000);
  return date.toDateString() === new Date().toDateString() ? clock(seconds) : date.toLocaleDateString([], { day: "numeric", month: "short" });
};
const mine = (rows) => rows.filter((row) => row.context === state.context);
const projectName = (slug) => state.projects.find((p) => p.slug === slug)?.name ?? (slug.startsWith("task:") ? "Hermes' own work" : slug);

function inline(text) {
  return text.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/).map((part) =>
    /^`[^`]+`$/.test(part) ? el("code", {}, part.slice(1, -1)) : /^\*\*[^*]+\*\*$/.test(part) ? el("strong", {}, part.slice(2, -2)) : part);
}
function prose(text) {
  const out = [];
  for (const [index, block] of text.split(/^```.*$/m).entries()) {
    if (index % 2) { out.push(el("pre", {}, el("code", {}, block.replace(/^\n|\n$/g, "")))); continue; }
    for (const part of block.split(/\n{2,}/)) {
      if (!part.trim()) continue;
      const lines = part.trim().split("\n");
      const list = lines.every((l) => /^\s*[-*] /.test(l)) ? "ul" : lines.every((l) => /^\s*\d+\. /.test(l)) ? "ol" : null;
      out.push(list ? el(list, {}, lines.map((l) => el("li", {}, inline(l.replace(/^\s*([-*]|\d+\.) /, "")))))
        : el("p", {}, lines.flatMap((l, i) => [i ? el("br") : null, ...inline(l.replace(/^#+ /, ""))])));
    }
  }
  return out;
}

// -- unsent messages stay on this device until the gateway has confirmed them ---------------------------------

const outbox = () => JSON.parse(localStorage.getItem("jarvis.outbox") ?? "[]");
const saveOutbox = (rows) => localStorage.setItem("jarvis.outbox", JSON.stringify(rows));
let flushing = false;
async function flush() {
  if (flushing) return;
  flushing = true;
  try {
    for (const item of outbox()) {
      try { await api("POST", `/conversations/${item.conversation}/messages`, { text: item.text, key: item.key }); }
      catch (error) {
        if (!error.status || error.status === 401 || error.status >= 500) return;
        toast(error.message);
      }
      saveOutbox(outbox().filter((row) => row.key !== item.key));
    }
  } finally { flushing = false; }
  if (state.conv) await loadConversation(state.conv.id);
}

// -- data -----------------------------------------------------------------------------------------------------

async function loadAll() {
  [state.projects, state.conversations, state.jobs, state.approvals] = await Promise.all(["/projects", "/conversations", "/jobs", "/approvals"].map((p) => api("GET", p)));
}
async function loadStatus() { state.status = await api("GET", "/status"); }
async function loadConversation(id) {
  const conv = await api("GET", `/conversations/${id}`);
  if (route().name === "talk" && (!state.conv || state.conv.id === id || state.wanted === id)) state.conv = conv;
}

let source, cursor = 0, refreshTimer;
function connect() {
  source?.close();
  source = new EventSource(`/api/v1/events?after=${cursor}`);
  source.onopen = () => { setLink(); flush(); };
  source.onerror = () => {
    setLink(false);
    if (source.readyState === EventSource.CLOSED) setTimeout(() => state.me && connect(), 3000);
  };
  source.onmessage = ({ data }) => {
    const event = JSON.parse(data);
    if (event.id) cursor = event.id;
    const mid = event.data.message_id;
    if (event.kind === "message.delta") {
      state.live[mid] = (state.live[mid] ?? "") + event.data.delta;
      if (event.conversation_id === state.conv?.id) paintLive(mid);
      return;
    }
    if (event.kind === "tool.started") state.tools[mid] = event.data.tool;
    if (/^message\.(completed|failed|cancelled)$/.test(event.kind)) { delete state.live[mid]; delete state.tools[mid]; }
    scheduleRefresh();
  };
}
function scheduleRefresh() {
  refreshTimer ??= setTimeout(async () => {
    refreshTimer = null;
    try {
      const { name, id } = route();
      await Promise.all([loadAll(), state.conv && loadConversation(state.conv.id), name === "job" && loadJob(id)]);
      render(true);
    } catch { /* the next event or reconnect tries again */ }
  }, 120);
}

// -- routes ---------------------------------------------------------------------------------------------------

function route() {
  const [, name = "", id] = location.hash.split("/");
  return { name: { "": "talk", c: "talk" }[name] ?? name, id };
}
async function go() {
  const { name, id } = route();
  if (name === "talk") {
    state.wanted = id;
    if (!id) state.conv = null;
    else if (state.conv?.id !== id) {
      state.conv = null;
      try { await loadConversation(id); } catch (error) { toast(error.message); location.hash = "#/"; return; }
    }
    if (state.conv && state.conv.context !== state.context) setContext(state.conv.context);
  }
  if (name === "job") { state.job = null; try { await loadJob(id); } catch (error) { toast(error.message); location.hash = "#/work"; return; } }
  if (name === "system") loadStatus().then(() => render(true), () => {});
  render();
}
async function loadJob(id) { state.job = await api("GET", `/jobs/${id}`); }
function setContext(name) {
  state.context = name;
  localStorage.setItem("jarvis.context", name);
}

// -- shared pieces ----------------------------------------------------------------------------------------------

const coding = (job) => !job.project.includes(":"); // other runners name their work like "task:…"
function rail(job) {
  if (!coding(job)) return null;
  const order = ["implementing", "testing", "reviewing", "evaluating"];
  const at = order.indexOf(job.state);
  const review = { approve: "yes", request_changes: "no", unavailable: "no" }[job.review_verdict];
  const steps = [
    ["Built", job.result_commit ? "yes" : job.state === "failed" ? "no" : ""],
    ["Tested", job.tests_passed === true ? "yes" : job.tests_passed === false ? "no" : ""],
    [job.reviewer ? "Reviewed" : "No review", job.reviewer ? review ?? "" : "skip"],
    ["Judged", { accept: "yes", reject: "no" }[job.verdict] ?? ""],
  ];
  return el("ul", { class: "rail", "aria-label": "Evidence" }, steps.map(([label, mark], i) =>
    el("li", { class: i === at ? "now" : mark }, label)));
}
const stateTag = (job) => el("span", { class: `state ${job.state}` }, job.cancel_requested && !FINAL.includes(job.state) ? "Stopping" : job.state === "succeeded" && !coding(job) ? "Finished" : STATE[job.state]);
const simulated = (job) => job.simulated && el("span", { class: "simulated" }, "Simulated");
function jobCard(job) {
  return el("a", { class: "job", href: `#/job/${job.id}` },
    el("div", { class: "head" }, el("strong", {}, job.title), stateTag(job)),
    el("div", { class: "head meta" }, `${projectName(job.project)}, ${day(job.created_at)}`, simulated(job)), rail(job));
}
function approvalCard(approval) {
  const decide = (approve, whole_chat = false) => attempt(async () => {
    await api("POST", `/approvals/${approval.id}`, { approve, whole_chat });
    await loadAll(); render(true);
  });
  return el("div", { class: "approval" },
    el("strong", {}, approval.kind === "job" ? `Start this work? ${approval.title}` : approval.title),
    approval.kind === "job" && el("p", { class: "meta" }, `${projectName(approval.payload.project)}, by ${approval.payload.worker}${approval.payload.reason ? `: ${approval.payload.reason}` : ""}`),
    el("div", { class: "detail" }, approval.detail),
    approval.payload.whole_chat && el("p", { class: "meta" }, "Approving all of this kind covers every program, also buttons such as Send or Buy."),
    el("div", { class: "actions" }, el("button", { class: "primary", onclick: decide(true) }, "Approve"), approval.payload.whole_chat && el("button", { class: "quiet", onclick: decide(true, true) }, "Approve all of this kind in this chat"), el("button", { class: "quiet", onclick: decide(false) }, "Decline")));
}

// The last line of a job report is for the gateway, not for the person.
const liveText = (mid) => state.live[mid]?.replace(/\n+\W*VERDICT\b[^\n]*$/, "");

// -- views --------------------------------------------------------------------------------------------------------

function turnView(message, jobs) {
  const running = ["accepted", "running"].includes(message.state);
  const text = message.reply ?? liveText(message.id);
  const act = (path, body) => attempt(() => api("POST", `/messages/${message.id}/${path}`, body));
  return el("div", { class: "turn", "data-turn": message.id },
    message.kind === "user" && el("div", { class: "mine" }, message.text),
    el("div", { class: "answer" }, text ? prose(text) : null),
    running && el("div", { class: "meta" },
      el("span", {}, message.error ? `Waiting. ${message.error}` : state.tools[message.id] ? `Using ${state.tools[message.id].replaceAll("_", " ")}` : message.kind === "job_report" ? "Judging the evidence" : "Thinking"),
      el("button", { onclick: act("stop") }, "Stop")),
    message.state === "failed" && el("p", { class: "problem" }, message.error),
    message.state === "cancelled" && el("p", { class: "meta" }, "Stopped"),
    message.source === "voice" && el("p", { class: "meta" }, "Spoken"),
    jobs.map(jobCard));
}
function paintLive(mid) {
  const node = document.querySelector(`[data-turn="${mid}"] .answer`);
  if (!node) return;
  const stream = document.querySelector(".stream");
  const pinned = stream.scrollHeight - stream.scrollTop - stream.clientHeight < 80;
  node.replaceChildren(...prose(liveText(mid)));
  if (pinned) stream.scrollTop = stream.scrollHeight;
}

function talkView() {
  const conv = state.conv;
  const project = conv ? conv.project : state.project;
  const list = el("div");
  if (conv) {
    const seen = new Set();
    for (const message of conv.messages) {
      // A job stands below the request that started it.
      const later = conv.messages.find((m) => m.kind === "user" && m.created_at > message.created_at);
      const jobs = message.kind === "user" ? conv.jobs.filter((j) => !seen.has(j.id) && j.created_at >= message.created_at && (!later || j.created_at < later.created_at)) : [];
      jobs.forEach((j) => seen.add(j.id));
      if (message.kind !== "user") {
        const own = conv.jobs.find((j) => j.id === message.job_id && !seen.has(j.id));
        if (own) { seen.add(own.id); list.append(jobCard(own)); }
      }
      list.append(turnView(message, jobs));
    }
    conv.jobs.filter((j) => !seen.has(j.id)).forEach((j) => list.append(jobCard(j)));
    for (const item of outbox().filter((o) => o.conversation === conv.id))
      list.append(el("div", { class: "turn" }, el("div", { class: "mine" }, item.text), el("p", { class: "meta" }, "Saved on this device. It is sent as soon as JARVIS can be reached.")));
    mine(state.approvals).filter((a) => a.conversation_id === conv.id).forEach((a) => list.append(approvalCard(a)));
  }
  if (!list.children.length) list.append(el("div", { class: "empty" },
    el("h1", {}, project ? projectName(project) : "What should we do?"),
    el("p", { class: "hint" }, project ? "Describe what should change. JARVIS plans it, has it built and shows you the evidence." : "Ask, think out loud, or hand over a task.")));
  const input = el("textarea", { rows: 1, "aria-label": "Message", placeholder: "Message JARVIS", id: "message" });
  input.value = state.drafts[conv?.id ?? ""] ?? "";
  const grow = () => { input.style.height = "auto"; input.style.height = `${input.scrollHeight}px`; };
  input.addEventListener("input", () => { state.drafts[conv?.id ?? ""] = input.value; grow(); });
  const send = attempt(async () => {
    const text = input.value.trim();
    if (!text || input.disabled) return;
    input.disabled = true;
    try {
      const target = state.conv ?? await openConversation();
      saveOutbox([...outbox(), { conversation: target.id, text, key: newKey() }]);
      state.drafts = {}; input.value = "";
    } finally { input.disabled = false; }
    render();
    await flush();
    render();
    $("message")?.focus();
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing && matchMedia("(pointer: fine)").matches) send(event);
  });
  const voice = state.status?.voice;
  const stream = el("div", { class: "stream" }, list);
  requestAnimationFrame(() => { grow(); });
  return [stream, el("div", { class: "composer" }, state.call && callView(),
    el("form", { onsubmit: send }, input,
      !state.call && el("button", { type: "button", class: "quiet", onclick: startCall, title: voice?.available === false ? voice.reason : undefined }, "Call"),
      el("button", { class: "primary" }, "Send")))];
}
async function openConversation() {
  const conv = await api("POST", "/conversations", { context: state.context, project: state.project ?? null });
  state.conv = { ...conv, messages: [], jobs: [] };
  state.wanted = conv.id;
  history.replaceState(null, "", `#/c/${conv.id}`);
  return state.conv;
}

function callView() {
  const { status, text, provider } = state.call;
  const field = el("input", { "aria-label": "What you say", placeholder: "Type what you would say", id: "say" });
  return el("div", { class: "call" },
    el("header", {}, el("div", {}, el("strong", {}, status), text && el("p", { class: "meta" }, text)), el("button", { onclick: () => state.call.link.end() }, "Hang up")),
    provider === "mock" && el("p", { class: "meta" }, "Simulated call without audio and without cost."),
    provider === "mock" && el("form", { onsubmit: (event) => { event.preventDefault(); if (field.value.trim()) state.call.link.say(field.value.trim()); field.value = ""; } }, field, el("button", {}, "Say")));
}
const startCall = attempt(async () => {
  if (!state.status) await loadStatus();
  const voice = state.status.voice;
  if (!voice.available) throw new ApiError(voice.reason);
  if (voice.billable && !confirm("This call uses your paid Fish Audio account. Start it?")) return;
  const conv = state.conv ?? await openConversation();
  const link = new Call(conv.id, (event) => {
    const call = state.call;
    if (!call || call.link !== link) return;
    if (event.type === "started") Object.assign(call, { status: "Listening", provider: event.provider });
    if (event.type === "interim" || event.type === "turn") call.text = event.text;
    if (event.type === "speaking") Object.assign(call, { status: "Speaking", text: event.text });
    if (event.type === "spoken" || event.type === "interrupted") call.status = "Listening";
    if (event.type === "reconnecting") Object.assign(call, { status: "Reconnecting", text: event.reason });
    if (event.type === "ending") toast(`This call ends in ${event.seconds} seconds. Your tasks continue.`);
    if (event.type === "ended") toast(event.reason);
    if (event.type === "closed") state.call = null;
    render(true);
  });
  state.call = { link, status: "Connecting", text: "", provider: null };
  render();
});

function workView() {
  const jobs = mine(state.jobs), waiting = mine(state.approvals);
  const active = jobs.filter((j) => !FINAL.includes(j.state) && j.state !== "awaiting_approval");
  const attention = jobs.filter((j) => j.state === "needs_attention"), done = jobs.filter((j) => ["succeeded", "failed", "cancelled"].includes(j.state));
  const section = (title, rows) => rows.length > 0 && el("section", { class: "section" }, el("h2", {}, title), rows);
  return el("div", { class: "page" }, el("h1", {}, "Work"),
    section("Waiting for your approval", waiting.map(approvalCard)), section("In progress", active.map(jobCard)),
    section("Needs your attention", attention.map(jobCard)), section("Finished", done.map(jobCard)),
    !jobs.length && !waiting.length && el("p", { class: "hint" }, "Nothing here yet. Ask JARVIS to build something, or start a task yourself."),
    taskForm());
}
function taskForm() {
  const projects = mine(state.projects);
  if (!projects.length) return el("p", { class: "hint" }, "No project is approved in this context. Add one on your computer with ", el("code", {}, "jarvis project add"), ".");
  const draft = (state.task ??= { key: newKey(), title: "", instructions: "", project: projects[0].slug });
  if (!projects.some((p) => p.slug === draft.project)) draft.project = projects[0].slug;
  const bind = (node, name) => { node.value = draft[name]; node.addEventListener("input", () => { draft[name] = node.value; draft.key = newKey(); }); return node; };
  return el("section", { class: "section" }, el("h2", {}, "Start a task directly"), el("form", { class: "task", onsubmit: attempt(async () => {
    const job = await api("POST", "/jobs", { ...draft });
    state.task = null;
    location.hash = `#/job/${job.id}`;
  }) },
    el("div", {}, el("label", { for: "t-project" }, "Project"), bind(el("select", { id: "t-project" }, projects.map((p) => el("option", { value: p.slug }, p.name))), "project")),
    el("div", {}, el("label", { for: "t-title" }, "Title"), bind(el("input", { id: "t-title", required: true, maxlength: 120 }), "title")),
    el("div", {}, el("label", { for: "t-text" }, "What should be done, and how do you know it works?"), bind(el("textarea", { id: "t-text", rows: 4, required: true }), "instructions")),
    el("div", { class: "actions" }, el("button", { class: "primary" }, "Start task"))));
}

const EVENT_TEXT = {
  "job.accepted": () => "Accepted", "job.approved": (d) => `Approved by ${d.by}`, "job.started": (d) => `Attempt ${d.attempt} started`,
  "job.tool": (d) => `${d.tool} ${d.target}`, "job.note": (d) => d.text, "job.testing": () => "Testing a clean clone", "job.reviewing": () => "Independent review started",
  "job.evaluating": () => "Hermes judges the evidence", "job.fixing": (d) => `Tests failed, repair round ${d.round}`, "job.requeued": (d) => d.reason,
  "job.evidence": (d) => d.title, "job.steer_accepted": (d) => `Guidance: ${d.text}`, "job.steer_delivered": () => "Guidance delivered", "job.steer_undelivered": () => "Guidance came too late",
  "job.cancel_requested": () => "Stopping",
};
function jobView() {
  const job = state.job;
  if (!job) return el("div", { class: "page" }, el("p", { class: "hint" }, "Loading"));
  const act = (path, body) => attempt(async () => { await api("POST", `/jobs/${job.id}/${path}`, body); await loadJob(job.id); render(true); });
  const waiting = state.approvals.find((a) => a.ref === job.id);
  const events = job.events.filter((e) => EVENT_TEXT[e.kind] || e.data.outcome);
  return el("div", { class: "page" },
    el("header", { class: "section" }, el("div", { class: "head actions" }, stateTag(job), simulated(job)), el("h1", {}, job.title), job.outcome && el("p", {}, job.outcome), rail(job)),
    waiting && approvalCard(waiting),
    el("dl", { class: "facts" },
      el("dt", {}, "Project"), el("dd", {}, projectName(job.project)),
      job.result_commit && [el("dt", {}, "Commit"), el("dd", { class: "mono" }, job.result_commit), el("dt", {}, "Branch"), el("dd", { class: "mono" }, job.branch)],
      el("dt", {}, "Built by"), el("dd", {}, job.worker), coding(job) && [el("dt", {}, "Reviewed by"), el("dd", {}, job.reviewer || "Nobody. No review was asked for.")],
      job.kanban_id && [el("dt", {}, "Hermes card"), el("dd", { class: "mono" }, job.kanban_id)]),
    el("div", { class: "actions" },
      !FINAL.includes(job.state) && !job.cancel_requested && el("button", { onclick: act("cancel") }, "Cancel task"),
      FINAL.includes(job.state) && el("button", { onclick: attempt(async () => { const next = await api("POST", `/jobs/${job.id}/retry`, { key: state.retryKey ??= newKey() }); state.retryKey = null; location.hash = `#/job/${next.id}`; }) }, "Run again"),
      job.conversation_id && el("button", { class: "quiet", onclick: () => { location.hash = `#/c/${job.conversation_id}`; } }, "Open conversation")),
    ["queued", "implementing"].includes(job.state) && steerForm(job, act),
    el("section", { class: "section" }, el("h2", {}, "Task"), el("div", { class: "answer" }, prose(job.instructions))),
    job.evidence.length > 0 && el("section", { class: "section" }, el("h2", {}, "Evidence"), [...job.evidence].sort((a, b) => (a.kind === "worker_log") - (b.kind === "worker_log")).map(proof)),
    el("section", { class: "section" }, el("h2", {}, "What happened"), el("ol", { class: "log" }, events.slice(-60).reverse().map((e) =>
      el("li", {}, el("time", {}, clock(e.created_at)), el("span", {}, e.data.outcome ?? EVENT_TEXT[e.kind](e.data)))))));
}
function steerForm(job, act) {
  const field = el("input", { id: "steer", "aria-label": "Guidance", placeholder: "Add guidance while it is being built" });
  field.value = state.drafts.steer ?? "";
  field.addEventListener("input", () => { state.drafts.steer = field.value; });
  return el("form", { class: "actions", onsubmit: (event) => { event.preventDefault(); const text = field.value.trim(); if (text) { state.drafts.steer = ""; act("steer", { text })(event); } } }, field, el("button", {}, "Send guidance"));
}
function proof(item) {
  const mark = item.exit_code === null ? null : el("span", { class: item.exit_code ? "fail" : "pass" }, `exit code ${item.exit_code}`);
  const body = el("pre", { tabindex: 0 });
  const fill = (text) => body.replaceChildren(...(item.kind === "commit" ? text.split("\n").map((line) => el("span", { class: /^\+(?!\+\+)/.test(line) ? "add" : /^-(?!--)/.test(line) ? "del" : undefined }, `${line}\n`)) : [text]));
  fill(evidence.get(item.id) ?? item.preview);
  const box = el("details", { class: "proof", "data-key": item.id, ontoggle: attempt(async () => {
    if (!box.open || evidence.has(item.id)) return;
    evidence.set(item.id, (await api("GET", `/evidence/${item.id}`)).content);
    fill(evidence.get(item.id));
  }) },
    el("summary", {}, el("span", {}, item.kind === "commit" && item.meta.test_files?.length ? `${item.title}, ${item.meta.test_files.length} of them tests` : item.title), mark ?? el("span", { class: "meta" }, clock(item.created_at))),
    item.command && el("div", { class: "cmd mono" }, `$ ${item.command}`), body);
  return box;
}

function historyView() {
  const rows = mine(state.conversations);
  return el("div", { class: "page" }, el("h1", {}, "History"), el("div", { class: "actions" }, el("button", { onclick: fresh }, "New conversation")),
    projectLinks(), el("div", { class: "rows" }, rows.map((c) => el("a", { href: `#/c/${c.id}` }, el("span", {}, c.title || "New conversation"), el("span", { class: "meta" }, day(c.updated_at))))),
    !rows.length && el("p", { class: "hint" }, "No conversations in this context yet."));
}
const fresh = () => { state.project = null; state.conv = null; location.hash === "#/" ? render() : (location.hash = "#/"); };
function projectLinks() {
  return el("div", { class: "rows" }, mine(state.projects).map((p) => el("a", { href: `#/project/${p.slug}` }, el("span", {}, p.name), el("span", { class: "meta" }, `${state.jobs.filter((j) => j.project === p.slug).length} tasks`))));
}
function projectView(slug) {
  const project = state.projects.find((p) => p.slug === slug);
  if (!project) return el("div", { class: "page" }, el("p", {}, "This project is not approved."));
  const jobs = state.jobs.filter((j) => j.project === slug), talks = state.conversations.filter((c) => c.project === slug);
  return el("div", { class: "page" }, el("header", { class: "section" }, el("h1", {}, project.name), project.description && el("p", {}, project.description)),
    el("div", { class: "actions" }, el("button", { class: "primary", onclick: () => { state.project = slug; state.conv = null; location.hash = "#/"; } }, "Talk about this project")),
    el("dl", { class: "facts" }, el("dt", {}, "Repository"), el("dd", {}, `${project.repo}, from ${project.base}`),
      el("dt", {}, "Tests"), el("dd", { class: "mono" }, project.test_command.join(" ") || "None. Changes cannot be verified."),
      el("dt", {}, "Built by"), el("dd", {}, project.worker), el("dt", {}, "Reviewed by"), el("dd", {}, project.reviewer ?? "Nobody"),
      el("dt", {}, "Proposed work"), el("dd", {}, project.approval === "ask" ? "Waits for your approval" : "Starts without asking")),
    jobs.length > 0 && el("section", { class: "section" }, el("h2", {}, "Tasks"), jobs.map(jobCard)),
    talks.length > 0 && el("section", { class: "section" }, el("h2", {}, "Conversations"), el("div", { class: "rows" }, talks.map((c) => el("a", { href: `#/c/${c.id}` }, el("span", {}, c.title || "New conversation"), el("span", { class: "meta" }, day(c.updated_at)))))));
}
function systemView() {
  const s = state.status;
  const row = (ok, name, text) => el("div", {}, el("span", {}, el("span", { class: `dot ${ok ? "ok" : "bad"}`, role: "img", "aria-label": ok ? "Ready" : "Not ready" }), ` ${name}`), el("span", { class: "meta" }, inline(text)));
  if (!s) return el("div", { class: "page" }, el("h1", {}, "System"), el("p", { class: "hint" }, "Checking connections"));
  const label = (name) => state.me.contexts.find((c) => c.name === name)?.label ?? name;
  return el("div", { class: "page" }, el("h1", {}, "System"),
    el("section", { class: "section" }, el("h2", {}, "Hermes"), el("div", { class: "rows" }, Object.entries(s.hermes).map(([name, h]) => row(h.connected && !h.kanban_error, label(name),
      !h.connected ? h.error : `Version ${h.version}${h.version === s.hermes_expected ? "" : `, tested with ${s.hermes_expected}`}${h.kanban_error ? `. Task board: ${h.kanban_error}` : ""}`)))),
    el("section", { class: "section" }, el("h2", {}, "Workers"), el("div", { class: "rows" }, s.workers.map((w) => row(w.available, `${w.name}, ${w.role}`, w.detail)))),
    el("section", { class: "section" }, el("h2", {}, "Voice"), el("div", { class: "rows" }, row(s.voice.available, s.voice.provider === "mock" ? "Simulated voice" : s.voice.provider, s.voice.reason ?? (s.voice.billable ? "Ready. Calls cost money." : "Ready. No cost.")))),
    el("section", { class: "section" }, el("h2", {}, "Use so far"), el("dl", { class: "facts" },
      el("dt", {}, "Answers"), el("dd", {}, String(s.usage.messages)), el("dt", {}, "Model tokens"), el("dd", {}, `${s.usage.input_tokens.toLocaleString()} in, ${s.usage.output_tokens.toLocaleString()} out`),
      el("dt", {}, "Worker runs"), el("dd", {}, `${s.usage.worker_runs}, about $${s.usage.worker_cost_estimate_usd.toFixed(2)} covered by a subscription, $${s.usage.worker_api_cost_usd.toFixed(2)} billed`),
      ...Object.entries(s.usage.by_provider).flatMap(([name, u]) => [el("dt", {}, `Account ${name}`), el("dd", {}, `${u.runs} runs, ${(u.input_tokens + u.output_tokens).toLocaleString()} tokens`)]))),
    el("div", { class: "actions" }, el("button", { onclick: attempt(async () => { await api("POST", "/logout"); showLogin(); }) }, `Sign out ${state.me.client}`)));
}

// -- frame ----------------------------------------------------------------------------------------------------------

function setLink(online = source?.readyState === EventSource.OPEN) {
  const hermes = state.status?.hermes[state.context];
  const good = online && hermes?.connected;
  document.querySelector("#link .dot").className = `dot ${good ? "ok" : online && !hermes ? "" : "bad"}`;
  $("link-text").textContent = !online ? "Offline" : !hermes ? "Connecting" : good ? "Online" : "Hermes offline";
}
function renderFrame(name) {
  $("contexts").replaceChildren(...state.me.contexts.map((c) => el("button", { role: "radio", "aria-checked": String(c.name === state.context), onclick: () => {
    if (c.name === state.context) return;
    state.call?.link.end();
    setContext(c.name); state.conv = null; state.project = null; state.task = null;
    ["talk", "job", "project"].includes(name) && location.hash !== "#/" ? (location.hash = "#/") : render();
  } }, c.label)));
  $("contexts").hidden = state.me.contexts.length < 2;
  $("projects").replaceChildren(el("h2", {}, "Projects"), ...mine(state.projects).map((p) => el("a", { href: `#/project/${p.slug}`, "aria-current": route().id === p.slug && "page" }, p.name)));
  $("conversations").replaceChildren(...mine(state.conversations).map((c) => el("a", { href: `#/c/${c.id}`, "aria-current": state.conv?.id === c.id && "page" }, c.title || "New conversation")));
  const waiting = mine(state.approvals), active = mine(state.jobs).filter((j) => !FINAL.includes(j.state) && j.state !== "awaiting_approval"), recent = mine(state.jobs).filter((j) => FINAL.includes(j.state)).slice(0, 4);
  const shown = state.conv?.id;
  $("now").replaceChildren(el("a", { href: "#/work" }, "All work"), ...waiting.filter((a) => name !== "work" && (a.conversation_id !== shown || name !== "talk") && a.ref !== route().id).map(approvalCard), ...active.map(jobCard),
    ...(recent.length ? [el("h2", {}, "Finished"), ...recent.map(jobCard)] : []), ...(!active.length && !recent.length && !waiting.length ? [el("p", { class: "hint" }, "Running tasks appear here.")] : []));
  $("badge").hidden = !waiting.length;
  $("badge").textContent = waiting.length;
  document.querySelectorAll("#tabs a").forEach((a) => a.dataset.tab === ({ job: "work", project: "history" }[name] ?? name) ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  setLink();
}
function render(keep = false) {
  if (!state.me) return;
  const { name, id } = route();
  renderFrame(name);
  const old = document.querySelector(".stream, .page");
  const top = old?.scrollTop ?? 0, pinned = !old || old.scrollHeight - old.scrollTop - old.clientHeight < 80;
  const focus = keep ? document.activeElement : null, selection = focus?.selectionStart;
  const open = new Set([...document.querySelectorAll("details[open]")].map((d) => d.dataset.key));
  const typed = $("say")?.value;
  const view = { talk: talkView, work: workView, job: jobView, history: historyView, system: systemView, project: () => projectView(id) }[name] ?? talkView;
  const made = [view()].flat();
  made.forEach((node) => node.querySelectorAll?.("details").forEach((d) => { if (keep && open.has(d.dataset.key)) d.open = true; }));
  $("view").replaceChildren(...made);
  if (typed && $("say")) $("say").value = typed;
  const now = document.querySelector(".stream, .page");
  if (now.className === "stream" && (!keep || pinned)) now.scrollTop = now.scrollHeight;
  else if (keep) now.scrollTop = top;
  if (focus?.id && $(focus.id) && document.activeElement !== $(focus.id)) {
    $(focus.id).focus({ preventScroll: true });
    if (selection !== undefined && selection !== null) try { $(focus.id).setSelectionRange(selection, selection); } catch { /* not a text field */ }
  }
}
function showLogin() {
  state.me = null; source?.close();
  $("app").hidden = true; $("login").hidden = false; $("token").focus();
}
async function start() {
  try { state.me = await api("GET", "/me"); }
  catch (error) { if (error.status === 401) return; $("login").hidden = false; $("login-problem").textContent = error.message; setTimeout(start, 5000); return; }
  $("login").hidden = true; $("app").hidden = false;
  const saved = localStorage.getItem("jarvis.context");
  state.context = state.me.contexts.some((c) => c.name === saved) ? saved : state.me.contexts[0].name;
  cursor = state.me.cursor; // read before the lists, so the stream replays whatever changes in between
  await loadAll();
  connect();
  loadStatus().then(() => render(true), () => {});
  await go();
}
$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("login-problem").textContent = "";
  try { await api("POST", "/login", { token: $("token").value.trim() }); $("token").value = ""; await start(); }
  catch (error) { $("login-problem").textContent = error.message; }
});
$("new").addEventListener("click", fresh);
addEventListener("hashchange", () => state.me && go());
addEventListener("online", () => state.me && flush());
document.addEventListener("visibilitychange", () => { if (!document.hidden && state.me) { scheduleRefresh(); loadStatus().then(() => setLink(), () => {}); } });
setInterval(() => state.me && !document.hidden && loadStatus().then(() => setLink(), () => {}), 30000);
start();
