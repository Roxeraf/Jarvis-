// The frame around the views: sign-in, routes, live events and what stays visible everywhere.
import { $, el, fill, icon, sign } from "./dom.js";
import { api, day, elsewhere, label, loadAll, loadConversation, loadJob, loadStatus, mine, projectName, route, running, signedOut, span, state } from "./store.js";
import { attempt, say, toast } from "./pieces.js";
import { flush, onTalk, paintLive, startCall, talkView } from "./talk.js";
import { approvalsView, onDecision } from "./approvals.js";
import { leaveMemory, memoryView, onMemory } from "./memory.js";
import { activityView, historyView, jobView, onWork, panel, projectView, systemView } from "./work.js";

const wide = matchMedia("(min-width: 60rem)");
/** The activity panel opens by itself once it has something to show. The person's own choice comes first. */
const shown = (name) => {
  const chosen = localStorage.getItem(`jarvis.${name}`);
  return chosen ? chosen === "open" : name === "side" || [state.approvals, state.permissions, state.jobs].some((rows) => mine(rows).length > 0);
};
const PANEL = ["talk", "job", "project"]; // the other pages show the same things themselves
const toggle = (name) => () => { localStorage.setItem(`jarvis.${name}`, shown(name) ? "closed" : "open"); render(); };

// -- live events ------------------------------------------------------------------------------------------------

let source, cursor = 0, refreshTimer, again;
function connect() {
  source?.close();
  clearTimeout(again);
  source = new EventSource(`/api/v1/events?after=${cursor}`);
  source.onopen = () => { state.online = true; render(); flush().then(render, () => {}); loadStatus().then(() => render(), () => {}); };
  source.onerror = () => {
    state.online = false; render();
    if (source.readyState === EventSource.CLOSED) again = setTimeout(() => state.me && connect(), 3000);
  };
  source.onmessage = ({ data }) => take(JSON.parse(data));
}
function take(event) {
  if (event.id) cursor = event.id;
  const { data, kind } = event, mid = data.message_id, here = event.context === state.context;
  if (kind === "message.delta") {
    state.live[mid] = (state.live[mid] ?? "") + data.delta;
    if (event.conversation_id === state.conv?.id) paintLive(mid, fill);
    return;
  }
  if (kind === "tool.started") { (state.tools[mid] ??= []).push({ tool: data.tool }); state.step = null; }
  if (kind === "tool.completed") {
    const step = state.tools[mid]?.findLast((s) => s.tool === data.tool && !s.done);
    if (step) Object.assign(step, { done: true, error: data.error });
  }
  if (kind === "computer.step" && event.conversation_id === state.conv?.id) state.step = data.app ? `${data.step} in ${data.app}` : data.step;
  if (/^message\.(completed|failed|cancelled)$/.test(kind)) {
    delete state.live[mid]; delete state.tools[mid]; state.step = null;
    if (event.conversation_id === state.conv?.id && kind === "message.completed") say("JARVIS answered.");
  }
  if (kind === "approval.requested") say(here ? `JARVIS needs your decision: ${data.title}` : `A decision waits in ${label(event.context)}`);
  scheduleRefresh();
}
function scheduleRefresh() {
  refreshTimer ??= setTimeout(async () => {
    refreshTimer = null;
    try {
      const { name, id } = route();
      await Promise.all([loadAll(), state.conv && loadConversation(state.conv.id), name === "job" && loadJob(id)]);
      render();
    } catch { /* the next event or reconnect tries again */ }
  }, 120);
}

// -- routes ----------------------------------------------------------------------------------------------------------

async function go() {
  const { name, id } = route();
  $("drawer").open && $("drawer").close();
  if (name === "talk") {
    state.wanted = id;
    if (!id) state.conv = null;
    else if (state.conv?.id !== id) {
      state.conv = null;
      try { await loadConversation(id); } catch (error) { toast(error.message); location.hash = "#/"; return; }
    }
    if (state.conv && state.conv.context !== state.context) setContext(state.conv.context);
  } else if (state.call) { /* a call goes on while the person looks at something else */ }
  if (name === "job") {
    if (state.job?.id !== id) state.job = null;
    try { await loadJob(id); } catch (error) { toast(error.message); location.hash = "#/activity"; return; }
    if (state.job && state.job.context !== state.context) setContext(state.job.context);
  } else state.job = null;
  leaveMemory(); // the page reads it anew each time, because JARVIS may have learned something
  if (name === "system") loadStatus().then(render, () => {});
  render(true);
}
function setContext(name) {
  state.context = name;
  localStorage.setItem("jarvis.context", name);
}
function switchTo(name) {
  if (name === state.context) return;
  state.call?.link.end();
  setContext(name);
  state.conv = null; state.project = null; state.task = null;
  if (["talk", "job", "project"].includes(route().name) && location.hash !== "#/") location.hash = "#/";
  else render(true);
}
const fresh = (project = null) => {
  state.project = project; state.conv = null;
  if (location.hash === "#/" || !location.hash) go(); else location.hash = "#/";
};

// -- frame ---------------------------------------------------------------------------------------------------------------

function groups(rows) {
  const start = new Date().setHours(0, 0, 0, 0) / 1000, out = [["Today", []], ["Last 7 days", []], ["Earlier", []]];
  for (const row of rows) out[row.updated_at >= start ? 0 : row.updated_at >= start - 6 * 86400 ? 1 : 2][1].push(row);
  return out.filter(([, list]) => list.length);
}
function presence() {
  const hermes = state.status?.hermes[state.context];
  return !state.online ? ["bad", "Offline"] : !hermes ? ["", "Connecting"] : hermes.connected ? ["ok", "Online"] : ["bad", "Hermes offline"];
}
function sidebar(place) {
  const { name, id } = route(), [mark, text] = presence();
  const contexts = state.me.contexts.length > 1 && el("div", { class: "switch", role: "radiogroup", "aria-label": "Context" }, state.me.contexts.map((c) =>
    el("button", { role: "radio", "aria-checked": String(c.name === state.context), "data-key": c.name, onclick: () => switchTo(c.name) }, c.label,
      elsewhere().some((a) => a.context === c.name) && el("span", { class: "spot", role: "img", "aria-label": ", a decision waits" }))));
  return [
    el("div", { class: "side-top" }, el("a", { class: "mark", href: "#/", onclick: (event) => { event.preventDefault(); fresh(); } }, sign(), "JARVIS"),
      place === "drawer" ? el("button", { class: "round bare", "aria-label": "Close", onclick: () => $("drawer").close() }, icon("end"))
        : el("button", { class: "round bare", "aria-label": "Hide the sidebar", title: "Hide the sidebar", onclick: toggle("side") }, icon("left"))),
    contexts,
    el("button", { class: "new", onclick: () => { $("drawer").open && $("drawer").close(); fresh(); } }, icon("plus"), "New conversation"),
    el("div", { class: "side-list", tabindex: -1 },
      mine(state.projects).length > 0 && el("section", { "data-key": "projects" }, el("h2", {}, "Projects"), mine(state.projects).map((p) =>
        el("a", { href: `#/project/${p.slug}`, "data-key": p.slug, "aria-current": name === "project" && id === p.slug && "page" }, p.name))),
      groups(mine(state.conversations)).map(([title, rows]) => el("section", { "data-key": title }, el("h2", {}, title), rows.map((c) =>
        el("a", { href: `#/c/${c.id}`, "data-key": c.id, "aria-current": name === "talk" && state.conv?.id === c.id && "page" }, c.title || "New conversation"))))),
    el("a", { class: "side-end", href: "#/memory", "aria-current": name === "memory" && "page" }, "Memory", icon("memory")),
    el("a", { class: "side-end", href: "#/system", "aria-current": name === "system" && "page" }, el("span", { class: `dot ${mark}` }), text, icon("gear"))];
}
function heading(name) {
  const conv = state.conv, project = conv?.project ?? (name === "talk" ? state.project : null);
  const title = name === "talk" ? conv?.title || (conv ? "New conversation" : "") : ""; // the other pages carry their own title
  const waiting = state.approvals.length, open = shown("side");
  return [
    el("button", { class: "round bare only-small", "aria-label": "Conversations and projects", "data-key": "menu", onclick: () => { fillDrawer(); $("drawer").showModal(); } }, icon("menu")),
    !open && el("button", { class: "round bare only-wide", "aria-label": "Show the sidebar", title: "Show the sidebar", "data-key": "side", onclick: toggle("side") }, icon("left")),
    el("div", { class: "title", "data-key": "title" }, title ? el("h1", { class: "title-text", "data-key": "h1" }, title) : el("span", { class: "title-text" }, el("span", { class: "only-small mark" }, sign(), "JARVIS")),
      el("span", { class: "meta" }, label(state.context), project && `, ${projectName(project)}`)),
    el("a", { class: "round bare only-wide", href: "#/approvals", "data-key": "ask", "aria-label": waiting ? `Approvals, ${waiting} waiting` : "Approvals", title: "Approvals" }, icon("shield"), waiting > 0 && el("span", { class: "badge" }, String(waiting))),
    PANEL.includes(name) && el("button", { class: "round bare only-wide", "aria-label": shown("panel") ? "Hide the activity panel" : "Show the activity panel", title: "Activity panel", "aria-expanded": String(shown("panel")), "aria-controls": "panel", "data-key": "panel", onclick: toggle("panel") }, icon("right")),
    el("span", { class: `dot only-small ${presence()[0]}`, role: "img", "aria-label": presence()[1], "data-key": "dot" })];
}
function tabs(name) {
  const waiting = state.approvals.length, active = running().length;
  return [["talk", "#/", "Talk", "talk"], ["approvals", "#/approvals", "Approvals", "shield", waiting], ["activity", "#/activity", "Activity", "pulse", active]].map(([tab, href, text, sketch, count]) =>
    el("a", { href: tab === "talk" && state.wanted && name !== "talk" ? `#/c/${state.wanted}` : href, "data-tab": tab, "data-key": tab, "aria-current": tab === ({ job: "activity", project: "activity", history: "talk" }[name] ?? name) && "page" },
      el("span", { class: "tab-icon" }, icon(sketch), count > 0 && el("span", { class: `badge ${tab === "activity" ? "calm" : ""}` }, String(count))), text));
}
let lastAsk;
const fillDrawer = () => fill($("drawer"), sidebar("drawer"));

function render(moved = false) {
  if (!state.me) return;
  const { name, id } = route(), view = $("view");
  const side = shown("side"), extra = shown("panel") && PANEL.includes(name);
  $("app").className = `${side ? "has-side" : ""} ${extra ? "has-panel" : ""}`;
  $("app").dataset.presence = state.call ? "call" : !state.online ? "off" : state.approvals.length ? "ask" : running().length || state.conv?.messages.some((m) => ["accepted", "running"].includes(m.state)) ? "work" : "calm";
  fill($("side"), side ? sidebar("side") : []);
  if ($("drawer").open) fillDrawer();
  fill($("top"), heading(name));
  fill($("panel"), extra ? panel() : []);
  fill($("tabs"), tabs(name));
  const old = view.querySelector(".stream"), pinned = !old || old.scrollHeight - old.scrollTop - old.clientHeight < 80;
  const views = { talk: talkView, approvals: () => approvalsView(switchTo), activity: activityView, job: jobView, history: historyView, memory: memoryView, system: () => systemView(signOut), project: () => projectView(id, fresh) };
  view.dataset.view = name;
  fill(view, views[name]?.() ?? talkView());
  const stream = view.querySelector(".stream");
  if (stream && (moved || pinned || stream !== old)) {
    // The newest words are at the end. A new decision starts at its top, so that nobody meets the button before the action.
    const ask = stream.querySelector(".ask"), top = ask && ask.getBoundingClientRect().top - stream.getBoundingClientRect().top + stream.scrollTop - 12;
    if (!ask) stream.scrollTop = stream.querySelector(".welcome") ? 0 : stream.scrollHeight;
    else if (moved || stream !== old || ask.dataset.key !== lastAsk) stream.scrollTop = Math.min(top, stream.scrollHeight);
    lastAsk = ask?.dataset.key;
  }
  if (moved && !stream) view.querySelector(".page")?.scrollTo(0, 0);
  const waiting = state.approvals.length;
  document.title = `${waiting ? `(${waiting}) ` : ""}JARVIS`;
}
onTalk(render); onDecision(render); onWork(render); onMemory(render);

// -- start -----------------------------------------------------------------------------------------------------------------

const signOut = attempt(async () => { await api("POST", "/logout"); showLogin(); });
function showLogin() {
  state.me = null; source?.close(); state.call?.link.end();
  for (const part of ["side", "top", "panel", "tabs", "view", "drawer"]) fill($(part), []);
  Object.assign(state, { conv: null, job: null, projects: [], conversations: [], jobs: [], approvals: [], decided: [], permissions: [], live: {}, tools: {} });
  $("drawer").open && $("drawer").close();
  document.title = "JARVIS";
  $("app").hidden = true; $("login").hidden = false; $("token").focus();
}
signedOut.then = showLogin;

async function start() {
  try { state.me = await api("GET", "/me"); }
  catch (error) { if (error.status === 401) return; $("login").hidden = false; $("login-problem").textContent = error.message; setTimeout(start, 5000); return; }
  $("login").hidden = true; $("login-problem").textContent = ""; $("app").hidden = false;
  const saved = localStorage.getItem("jarvis.context");
  state.context = state.me.contexts.some((c) => c.name === saved) ? saved : state.me.contexts[0].name;
  cursor = state.me.cursor; // read before the lists, so the stream replays whatever changes in between
  await loadAll();
  connect();
  await go();
}
$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("login-problem").textContent = "";
  try { await api("POST", "/login", { token: $("token").value.trim() }); $("token").value = ""; await start(); }
  catch (error) { $("login-problem").textContent = error.message; }
});
$("drawer").addEventListener("click", (event) => { if (event.target === $("drawer") || event.target.closest("a")) $("drawer").close(); });
wide.addEventListener("change", () => { if (wide.matches && $("drawer").open) $("drawer").close(); });
addEventListener("hashchange", () => state.me && go());
addEventListener("online", () => { if (state.me) { connect(); flush().then(() => render(), () => {}); } });
document.addEventListener("visibilitychange", () => { if (!document.hidden && state.me) { scheduleRefresh(); loadStatus().then(() => render(), () => {}); } });
document.addEventListener("keydown", (event) => {
  // Arrow keys move inside of a choice, as they do in every other program.
  const chosen = event.target.closest?.('[role="radio"]'), step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
  if (!chosen || !step) return;
  const all = [...chosen.parentElement.children], next = all[(all.indexOf(chosen) + step + all.length) % all.length];
  event.preventDefault(); next.focus(); next.click();
});
setInterval(() => {
  const now = Date.now() / 1000;
  let over = false;
  document.querySelectorAll("[data-since]").forEach((node) => { node.textContent = span(now - node.dataset.since); });
  document.querySelectorAll("[data-left]").forEach((node) => { over ||= now >= node.dataset.left; node.textContent = span(node.dataset.left - now); });
  if (over) scheduleRefresh();
}, 1000);
setInterval(() => state.me && !document.hidden && loadStatus().then(() => render(), () => {}), 30000);
start();
