// Tasks with their evidence, projects, history and the state of the system.
import { $, el, icon } from "./dom.js";
import { FINAL, api, clock, coding, day, label, loadJob, mine, newKey, projectName, running, state } from "./store.js";
import { attempt, inline, jobCard, prose, rail, section, simulated, stateTag } from "./pieces.js";
import { approvalCard, approvalRow, permissionRow } from "./approvals.js";

let redraw = () => {};
export const onWork = (action) => { redraw = action; };

export function activityView() {
  const jobs = mine(state.jobs), waiting = mine(state.approvals), given = mine(state.permissions);
  const of = (...names) => jobs.filter((j) => names.includes(j.state));
  return el("div", { class: "page" }, el("h1", {}, "Activity"),
    waiting.length > 0 && el("section", { class: "section", "data-key": "ask" }, el("h2", {}, "Needs your decision"), el("div", { class: "list" }, waiting.map(approvalRow))),
    section("Running", running().map(jobCard)), section("Needs your attention", of("needs_attention").map(jobCard)),
    given.length > 0 && el("section", { class: "section", "data-key": "given" }, el("h2", {}, "Allowed right now"), el("div", { class: "list" }, given.map(permissionRow))),
    section("Verified results", of("succeeded").map(jobCard)), section("Not finished", of("failed", "cancelled").map(jobCard)),
    !jobs.length && el("p", { class: "lead" }, "No tasks yet. Ask JARVIS to build something, or start a coding task here."), taskForm());
}
function taskForm() {
  const projects = mine(state.projects);
  if (!projects.length) return el("p", { class: "meta" }, "No project is approved in this context. Add one on your computer with ", el("code", {}, "jarvis project add"), ".");
  const draft = (state.task ??= { key: newKey(), title: "", instructions: "", project: projects[0].slug });
  if (!projects.some((p) => p.slug === draft.project)) draft.project = projects[0].slug;
  const bind = (id, name) => ({ id, oninput: () => { draft[name] = $(id).value; draft.key = newKey(); } });
  return el("details", { class: "start", "data-key": "start" }, el("summary", {}, icon("plus"), "Start a coding task yourself"),
    el("form", { class: "task", onsubmit: attempt(async () => {
      const job = await api("POST", "/jobs", { ...draft });
      state.task = null;
      location.hash = `#/job/${job.id}`;
    }) },
    el("div", {}, el("label", { for: "t-project" }, "Project"), el("select", bind("t-project", "project"), projects.map((p) => el("option", { value: p.slug }, p.name)))),
    el("div", {}, el("label", { for: "t-title" }, "Title"), el("input", { ...bind("t-title", "title"), required: true, maxlength: 120 })),
    el("div", {}, el("label", { for: "t-text" }, "What should be done, and how do you know it works?"), el("textarea", { ...bind("t-text", "instructions"), rows: 4, required: true })),
    el("div", { class: "actions" }, el("button", { class: "primary" }, "Start task")),
    el("p", { class: "meta" }, "This starts at once, because you wrote it yourself.")));
}

const EVENT_TEXT = {
  "job.accepted": () => "Accepted", "job.approved": (d) => `Approved on ${d.by}`, "job.started": (d) => `Attempt ${d.attempt} started`,
  "job.tool": (d) => `${d.tool} ${d.target}`, "job.note": (d) => d.text, "job.testing": () => "Testing a clean clone", "job.reviewing": () => "Independent review started",
  "job.evaluating": () => "Hermes judges the evidence", "job.fixing": (d) => `Tests failed, repair round ${d.round}`, "job.requeued": (d) => d.reason,
  "job.evidence": (d) => d.title, "job.steer_accepted": (d) => `Guidance: ${d.text}`, "job.steer_delivered": () => "Guidance delivered", "job.steer_undelivered": () => "Guidance came too late",
  "job.cancel_requested": () => "Stopping",
};
export function jobView() {
  const job = state.job;
  if (!job) return el("div", { class: "page" }, el("p", { class: "meta" }, "Loading"));
  const act = (path, body) => attempt(async () => { await api("POST", `/jobs/${job.id}/${path}`, body); await loadJob(job.id); redraw(); });
  const again = attempt(async () => { const next = await api("POST", `/jobs/${job.id}/retry`, { key: state.retryKey ??= newKey() }); state.retryKey = null; location.hash = `#/job/${next.id}`; });
  const waiting = state.approvals.find((a) => a.ref === job.id), events = job.events.filter((e) => EVENT_TEXT[e.kind] || e.data.outcome);
  const fact = (name, value, kind) => value && el("div", {}, el("dt", {}, name), el("dd", { class: kind }, value));
  return el("div", { class: "page", "data-key": job.id },
    el("header", {}, el("div", { class: "actions" }, stateTag(job), simulated(job)), el("h1", {}, job.title), job.outcome && el("p", { class: "lead" }, job.outcome), rail(job)),
    waiting && approvalCard(waiting),
    el("dl", { class: "facts" }, fact("Project", projectName(job.project)), fact("Context", label(job.context)), fact("Commit", job.result_commit, "mono"), fact("Branch", job.result_commit && job.branch, "mono"),
      fact("Built by", job.worker), coding(job) && fact("Reviewed by", job.reviewer || "Nobody. No review was asked for."), fact("Hermes card", job.kanban_id, "mono")),
    el("div", { class: "actions" },
      !FINAL.includes(job.state) && !job.cancel_requested && el("button", { onclick: act("cancel") }, "Cancel task"),
      FINAL.includes(job.state) && el("button", { onclick: again }, "Run again"),
      job.conversation_id && el("a", { class: "button", href: `#/c/${job.conversation_id}` }, "Open conversation")),
    ["queued", "implementing"].includes(job.state) && steerForm(act),
    el("section", { class: "section" }, el("h2", {}, "Task"), el("div", { class: "answer" }, prose(job.instructions))),
    job.evidence.length > 0 && el("section", { class: "section" }, el("h2", {}, "Evidence"), [...job.evidence].sort((a, b) => (a.kind === "worker_log") - (b.kind === "worker_log")).map(proof)),
    el("section", { class: "section" }, el("h2", {}, "What happened"), el("ol", { class: "log" }, events.slice(-60).reverse().map((e) =>
      el("li", { "data-key": `e${e.id}` }, el("time", {}, clock(e.created_at)), el("span", {}, e.data.outcome ?? EVENT_TEXT[e.kind](e.data)))))));
}
function steerForm(act) {
  const send = (event) => { event.preventDefault(); const text = $("steer").value.trim(); if (text) { $("steer").value = ""; act("steer", { text })(event); } };
  return el("form", { class: "actions grow", onsubmit: send }, el("input", { id: "steer", "aria-label": "Guidance", placeholder: "Add guidance while it is being built" }), el("button", {}, "Send guidance"));
}
const evidence = new Map(); // full evidence texts never change, so each is fetched once
function proof(item) {
  const text = evidence.get(item.id) ?? item.preview;
  const lines = item.kind === "commit" ? text.split("\n").map((line) => el("span", { class: /^\+(?!\+\+)/.test(line) ? "add" : /^-(?!--)/.test(line) ? "del" : null }, `${line}\n`)) : [text];
  const load = attempt(async (event) => {
    if (!event.target.open || evidence.has(item.id)) return;
    evidence.set(item.id, (await api("GET", `/evidence/${item.id}`)).content);
    redraw();
  });
  return el("details", { class: "proof", "data-key": item.id, ontoggle: load },
    el("summary", {}, el("span", {}, item.kind === "commit" && item.meta.test_files?.length ? `${item.title}, ${item.meta.test_files.length} of them tests` : item.title),
      item.exit_code === null ? el("span", { class: "meta" }, clock(item.created_at)) : el("span", { class: item.exit_code ? "fail" : "pass" }, `exit code ${item.exit_code}`)),
    item.command && el("div", { class: "cmd mono" }, `$ ${item.command}`), el("pre", { tabindex: 0 }, lines));
}

const talkRow = (c) => el("a", { class: "row", href: `#/c/${c.id}`, "data-key": c.id }, el("span", { class: "row-title" }, c.title || "New conversation"), el("span", { class: "meta" }, day(c.updated_at)));
export function historyView() {
  const rows = mine(state.conversations);
  return el("div", { class: "page" }, el("h1", {}, "Conversations"), rows.length ? el("div", { class: "list" }, rows.map(talkRow)) : el("p", { class: "lead" }, "No conversations in this context yet."));
}
export function projectView(slug, talk) {
  const project = state.projects.find((p) => p.slug === slug);
  if (!project) return el("div", { class: "page" }, el("p", {}, "This project is not approved."));
  const jobs = state.jobs.filter((j) => j.project === slug), talks = state.conversations.filter((c) => c.project === slug);
  const fact = (name, value, kind) => el("div", {}, el("dt", {}, name), el("dd", { class: kind }, value));
  return el("div", { class: "page", "data-key": slug }, el("header", {}, el("h1", {}, project.name), project.description && el("p", { class: "lead" }, project.description)),
    el("div", { class: "actions" }, el("button", { class: "primary", onclick: () => talk(slug) }, "Talk about this project")),
    el("dl", { class: "facts" }, fact("Repository", `${project.repo}, from ${project.base}`), fact("Tests", project.test_command.join(" ") || "None. Changes cannot be verified.", "mono"),
      fact("Built by", project.worker), fact("Reviewed by", project.reviewer ?? "Nobody"), fact("Proposed work", project.approval === "ask" ? "Waits for your approval" : "Starts without asking")),
    section("Tasks", jobs.map(jobCard)),
    talks.length > 0 && el("section", { class: "section" }, el("h2", {}, "Conversations"), el("div", { class: "list" }, talks.map(talkRow))));
}

const WORKER = { "claude-code": "Claude Code", codex: "Codex", hermes: "Hermes", simulated: "Simulated worker" };
const ROLE = { implements: "Builds", reviews: "Reviews" };
export function systemView(signOut) {
  const s = state.status, theme = localStorage.getItem("jarvis.theme") ?? "auto";
  const row = (ok, name, text) => el("div", { class: "row" }, el("span", { class: `dot ${ok ? "ok" : "bad"}`, role: "img", "aria-label": ok ? "Ready" : "Not ready" }),
    el("span", { class: "row-main" }, el("span", { class: "row-title" }, name), el("span", { class: "meta" }, inline(text))));
  const choose = (name) => () => {
    if (name === "auto") { localStorage.removeItem("jarvis.theme"); delete document.documentElement.dataset.theme; }
    else { localStorage.setItem("jarvis.theme", name); document.documentElement.dataset.theme = name; }
    redraw();
  };
  const fact = (name, value) => el("div", {}, el("dt", {}, name), el("dd", {}, value));
  const SCREEN = { off: "Off. Hermes cannot see or use your programs.", on: "On, after your approval", bounded: "On, after your approval, and limited by your capability manifest (Hermes Bounded Mode)" };
  return el("div", { class: "page" }, el("h1", {}, "System"),
    el("section", { class: "section" }, el("h2", { id: "look" }, "Appearance"), el("div", { class: "switch", role: "radiogroup", "aria-labelledby": "look" }, [["auto", "Automatic"], ["light", "Light"], ["dark", "Dark"]].map(([name, text]) =>
      el("button", { role: "radio", "aria-checked": String(theme === name), "data-key": name, onclick: choose(name) }, text)))),
    el("section", { class: "section" }, el("h2", {}, "Memory"), el("div", { class: "list" }, el("a", { class: "row", href: "#/memory" }, el("span", { class: "row-title" }, "What JARVIS knows and has planned"), icon("go")))),
    !s ? el("p", { class: "meta" }, "Checking connections") : [
      el("section", { class: "section" }, el("h2", {}, "Hermes"), el("div", { class: "list" }, Object.entries(s.hermes).map(([name, h]) => row(h.connected && !h.kanban_error, label(name),
        !h.connected ? h.error : `Version ${h.version}${h.version === s.hermes_expected ? "" : `, tested with ${s.hermes_expected}`}${h.kanban_error ? `. Task board: ${h.kanban_error}` : ""}`)))),
      el("section", { class: "section" }, el("h2", {}, "Your computer"), el("dl", { class: "facts" }, Object.entries(s.computer_use).map(([name, mode]) => fact(label(name), SCREEN[mode])))),
      el("section", { class: "section" }, el("h2", {}, "Workers"), el("div", { class: "list" }, s.workers.map((w) => row(w.available, WORKER[w.name] ?? w.name, [ROLE[w.role], w.detail].filter(Boolean).join(". "))))),
      el("section", { class: "section" }, el("h2", {}, "Voice"), el("div", { class: "list" }, row(s.voice.available, s.voice.provider === "mock" ? "Simulated voice" : s.voice.provider, s.voice.reason ?? (s.voice.billable ? "Ready. Calls cost money." : "Ready. No cost.")))),
      el("section", { class: "section" }, el("h2", {}, "Use so far"), el("dl", { class: "facts" },
        fact("Answers", String(s.usage.messages)), fact("Model tokens", `${s.usage.input_tokens.toLocaleString()} in, ${s.usage.output_tokens.toLocaleString()} out`),
        fact("Worker runs", `${s.usage.worker_runs}, about $${s.usage.worker_cost_estimate_usd.toFixed(2)} covered by a subscription, $${s.usage.worker_api_cost_usd.toFixed(2)} billed`),
        Object.entries(s.usage.by_provider).map(([name, u]) => fact(`Account ${name}`, `${u.runs} runs, ${(u.input_tokens + u.output_tokens).toLocaleString()} tokens`))))],
    el("div", { class: "actions" }, el("button", { onclick: signOut }, `Sign out ${state.me.client}`)));
}

/** The panel beside the conversation: what runs, what waits, what was proven. */
export function panel() {
  const waiting = mine(state.approvals), active = running(), given = mine(state.permissions), attention = mine(state.jobs).filter((j) => j.state === "needs_attention").slice(0, 3);
  const proven = mine(state.jobs).filter((j) => j.state === "succeeded").slice(0, 5);
  const part = (title, rows) => rows.length > 0 && el("section", { "data-key": title }, el("h2", {}, title), el("div", { class: "list" }, rows));
  return [part("Needs you", waiting.map(approvalRow)), part("Running", active.map(jobCard)), part("Needs attention", attention.map(jobCard)), part("Allowed right now", given.map(permissionRow)),
    part("Verified results", proven.map(jobCard)),
    !waiting.length && !active.length && !given.length && !proven.length && !attention.length && el("p", { class: "meta" }, "Running tasks, decisions and verified results appear here."),
    el("a", { class: "more", href: "#/activity", "data-key": "more" }, "All activity", icon("go"))];
}
