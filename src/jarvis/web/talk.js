// The conversation: messages, live progress, tasks and decisions in one stream, and the voice control.
import { $, el, icon, sign } from "./dom.js";
import { ApiError, api, day, loadConversation, loadStatus, mine, newKey, outbox, projectName, running, saveOutbox, span, state } from "./store.js";
import { attempt, confirmed, jobCard, prose, stateText, toast } from "./pieces.js";
import { approvalCard } from "./approvals.js";
import { Call } from "./voice.js";

let redraw = () => {};
export const onTalk = (action) => { redraw = action; };

// The last line of a job report is for the gateway, not for the person.
export const liveText = (mid) => state.live[mid]?.replace(/\n+\W*VERDICT\b[^\n]*$/, "");
const TOOLS = {
  web_search: "Searching the web", web_extract: "Reading a website", browser_exec: "Using its browser", computer_use: "Using your computer",
  open_on_screen: "Opening something on your screen", terminal: "Running a command", read_file: "Reading a file", write_file: "Writing a file",
  patch: "Changing a file", search_files: "Searching files", memory: "Remembering", fact_store: "Using its memory", jarvis_follow_up: "Planning a follow-up", session_search: "Looking through earlier conversations",
  jarvis_start_job: "Preparing a task", jarvis_start_task: "Preparing a task", jarvis_job_status: "Checking a task", jarvis_list_projects: "Looking at your projects",
};
export const toolText = (name) => TOOLS[name] ?? `Using ${String(name).replaceAll("_", " ")}`;

function progress(message) {
  const steps = state.tools[message.id] ?? [], waits = mine(state.approvals).some((a) => a.conversation_id === message.conversation_id && a.kind === "hermes");
  const last = steps.at(-1), now = waits ? "Waiting for your decision" : message.error ? `Waiting. ${message.error}`
    : last && !last.done ? (last.tool === "computer_use" && state.step ? `Using your computer: ${state.step}` : toolText(last.tool))
    : message.kind === "job_report" ? "Judging the evidence" : message.kind === "follow_up" ? "Following up" : "Thinking";
  const stop = attempt(async () => { await api("POST", `/messages/${message.id}/stop`); });
  return el("div", { class: `progress ${waits ? "waits" : ""}`, "data-key": "progress" },
    steps.length > 1 && el("details", { class: "steps", "data-key": "steps" }, el("summary", {}, `${steps.length} steps`),
      el("ol", {}, steps.map((s) => el("li", { class: s.error ? "bad" : "" }, toolText(s.tool), s.error && ", failed")))),
    el("div", { class: "now" }, el("span", { class: "beat", "aria-hidden": "true" }), el("span", { class: "now-text" }, now),
      el("time", { class: "meta", "data-since": message.created_at }, span(Date.now() / 1000 - message.created_at)),
      el("button", { class: "small", onclick: stop }, "Stop")));
}

function turnView(message, jobs) {
  const open = ["accepted", "running"].includes(message.state), text = message.reply ?? liveText(message.id);
  return el("div", { class: "turn", "data-turn": message.id, "data-key": message.id },
    message.kind === "user" && el("div", { class: "mine" }, el("span", { class: "quiet-text" }, "You: "), message.text),
    message.kind === "follow_up" && el("p", { class: "meta spoken" }, icon("clock"), "Follow-up"),
    message.source === "voice" && el("p", { class: "meta spoken" }, icon("mic"), "Spoken"),
    el("div", { class: "answer", "data-key": "answer" }, text ? prose(text) : null),
    open && progress(message),
    message.state === "failed" && el("p", { class: "problem" }, message.error),
    message.state === "cancelled" && el("p", { class: "meta" }, "Stopped"),
    jobs.map(jobCard));
}
export function paintLive(mid, fill) {
  const node = document.querySelector(`[data-turn="${mid}"] .answer`), stream = document.querySelector(".stream");
  if (!node) return;
  const pinned = stream.scrollHeight - stream.scrollTop - stream.clientHeight < 80;
  fill(node, prose(liveText(mid)));
  if (pinned) stream.scrollTop = stream.scrollHeight;
}

function stream(conv) {
  const list = [], seen = new Set();
  for (const message of conv.messages) {
    // A job stands below the request that started it.
    const later = conv.messages.find((m) => m.kind === "user" && m.created_at > message.created_at);
    const jobs = message.kind === "user" ? conv.jobs.filter((j) => !seen.has(j.id) && j.created_at >= message.created_at && (!later || j.created_at < later.created_at)) : [];
    jobs.forEach((j) => seen.add(j.id));
    if (message.kind !== "user") {
      const own = conv.jobs.find((j) => j.id === message.job_id && !seen.has(j.id));
      if (own) { seen.add(own.id); list.push(jobCard(own)); }
    }
    if (message.kind === "follow_up" && message.state === "completed" && !message.reply) continue; // it found nothing to tell
    list.push(turnView(message, jobs));
  }
  conv.jobs.filter((j) => !seen.has(j.id)).forEach((j) => list.push(jobCard(j)));
  for (const item of outbox().filter((o) => o.conversation === conv.id))
    list.push(el("div", { class: "turn", "data-key": item.key }, el("div", { class: "mine" }, item.text), el("p", { class: "meta" }, "Saved on this device. It is sent as soon as JARVIS can be reached.")));
  mine(state.approvals).filter((a) => a.conversation_id === conv.id).forEach((a) => list.push(approvalCard(a)));
  return list;
}

function welcome(project) {
  const hour = new Date().getHours(), hello = hour < 5 || hour >= 18 ? "Good evening" : hour < 12 ? "Good morning" : "Good afternoon";
  const recent = mine(state.conversations).filter((c) => !project || c.project === project).slice(0, 3);
  return el("div", { class: "welcome", "data-key": "welcome" },
    el("h1", {}, project ? projectName(project) : hello),
    el("p", { class: "lead" }, project ? "Describe what should change. JARVIS plans it, has it built and shows you the evidence." : "Ask, think out loud, or hand over a task."),
    !state.call && el("button", { class: "voice-big", onclick: startCall, "aria-describedby": "voice-note" }, icon("mic"), el("span", {}, "Talk to JARVIS")),
    !state.call && el("p", { class: "meta", id: "voice-note" }, voiceNote()),
    recent.length > 0 && el("nav", { class: "recent", "aria-label": "Recent conversations" }, el("h2", {}, "Continue"),
      recent.map((c) => el("a", { href: `#/c/${c.id}`, "data-key": c.id }, el("span", {}, c.title || "New conversation"), el("span", { class: "meta" }, day(c.updated_at))))));
}
function voiceNote() {
  const voice = state.status?.voice;
  if (!voice) return "Checking voice";
  return !voice.available ? `Voice is not ready: ${voice.reason}.` : voice.provider === "mock" ? "Simulated voice, without audio and without cost." : voice.billable ? "Calls use your paid voice account." : "Voice is ready.";
}

/** What JARVIS does in the background, in one line above the input. */
function strip() {
  const shown = state.conv?.id, active = running().filter((job) => !shown || job.conversation_id !== shown); // those stand in the conversation
  const waiting = mine(state.approvals).filter((a) => a.conversation_id !== shown);
  if (!waiting.length && !active.length) return null;
  const [job] = active;
  return el("div", { class: "strip", "data-key": "strip" },
    waiting.length > 0 && el("a", { class: "care", href: "#/approvals", "data-key": "waiting" }, icon("shield"), `${waiting.length} waiting for you`),
    job && el("a", { href: active.length > 1 ? "#/activity" : `#/job/${job.id}`, "data-key": "running" }, el("span", { class: "beat", "aria-hidden": "true" }),
      active.length > 1 ? `${active.length} tasks running` : el("span", { class: "strip-text" }, `${stateText(job)}: ${job.title}`)));
}

export function talkView() {
  const conv = state.conv, project = conv ? conv.project : state.project, slot = conv?.id ?? "";
  const list = conv ? stream(conv) : [];
  const grow = () => { const field = $("message"); if (field) { field.style.height = "auto"; field.style.height = `${field.scrollHeight}px`; } };
  const switchButton = () => { $("send")?.toggleAttribute("hidden", !$("message").value.trim()); $("talk")?.toggleAttribute("hidden", Boolean($("message").value.trim())); };
  const send = attempt(async () => {
    const field = $("message"), text = field.value.trim();
    if (!text || field.readOnly) return;
    field.readOnly = true;
    try {
      const target = state.conv ?? await openConversation();
      saveOutbox([...outbox(), { conversation: target.id, text, key: newKey() }]);
      state.drafts = {}; field.value = "";
    } finally { field.readOnly = false; }
    redraw(); grow(); switchButton();
    await flush();
    redraw();
    $("message")?.focus();
  });
  const input = el("textarea", { rows: 1, "aria-label": "Message", placeholder: "Message JARVIS", id: "message", enterkeyhint: "send",
    oninput: () => { state.drafts[slot] = $("message").value; grow(); switchButton(); },
    onkeydown: (event) => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing && matchMedia("(pointer: fine)").matches) send(event); } });
  requestAnimationFrame(() => {
    const field = $("message");
    if (field && document.activeElement !== field && field.value !== (state.drafts[slot] ?? "")) field.value = state.drafts[slot] ?? "";
    if (field) { grow(); switchButton(); }
  });
  const typed = Boolean((state.drafts[slot] ?? "").trim());
  return [el("div", { class: "stream", "data-key": `stream-${slot}`, tabindex: -1 }, el("div", { class: "column" }, list.length ? list : welcome(project))),
    el("div", { class: "composer", "data-key": "composer" }, strip(), state.call && callView(),
      el("form", { onsubmit: send, "data-key": "form" }, input,
        el("button", { class: "round primary", id: "send", "aria-label": "Send", title: "Send", hidden: !typed }, icon("up")),
        !state.call && el("button", { type: "button", class: "round voice", id: "talk", "aria-label": "Start a call", title: voiceNote(), hidden: typed, onclick: startCall }, icon("mic"))))];
}

let flushing = false;
export async function flush() {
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

async function openConversation() {
  const conv = await api("POST", "/conversations", { context: state.context, project: state.project ?? null });
  state.conv = { ...conv, messages: [], jobs: [] };
  state.wanted = conv.id;
  history.replaceState(null, "", `#/c/${conv.id}`);
  return state.conv;
}

function callView() {
  const { status, text, provider } = state.call;
  const talk = (event) => { event.preventDefault(); const field = $("say"); if (field.value.trim()) state.call.link.say(field.value.trim()); field.value = ""; };
  return el("section", { class: `call ${status.toLowerCase()}`, "data-key": "call", "aria-label": "Call" },
    el("div", { class: "call-main" }, sign("large"),
      el("div", { class: "call-text" }, el("strong", { role: "status" }, status), el("p", { class: "meta" }, text || (status === "Listening" ? "Speak whenever you like." : ""))),
      el("button", { class: "round hang", "aria-label": "Hang up", title: "Hang up", onclick: () => state.call.link.end() }, icon("end"))),
    provider === "mock" && el("form", { onsubmit: talk }, el("input", { "aria-label": "What you say", placeholder: "Type what you would say", id: "say" }), el("button", {}, "Say")),
    provider === "mock" && el("p", { class: "meta" }, el("span", { class: "simulated" }, "Simulated"), " This call has no audio and no cost."));
}
export const startCall = attempt(async () => {
  if (!state.status) await loadStatus();
  const voice = state.status.voice;
  if (!voice.available) throw new ApiError(`Voice is not ready: ${voice.reason}.`);
  if (voice.billable && !await confirmed("Start a paid call?", "This call uses your paid Fish Audio account for as long as it lasts.", "Start the call")) return;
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
    redraw();
  });
  state.call = { link, status: "Connecting", text: "", provider: null };
  redraw();
});
