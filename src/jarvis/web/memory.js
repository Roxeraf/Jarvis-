// What JARVIS remembers and what it will come back to. The person sees, corrects and deletes all of it here.
import { $, el } from "./dom.js";
import { api, label, state } from "./store.js";
import { attempt, confirmed, say, section, toast } from "./pieces.js";

let redraw = () => {}, data = null, asking = null, editing = null, problem = null;
export const onMemory = (action) => { redraw = action; };

const SOURCE = { said: "You said so", confirmed: "You confirmed it", inferred: "A guess of JARVIS" };
const date = (text) => new Date(text).toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" });
const moment = (text) => new Date(text).toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });

export async function loadMemory() {
  const context = asking = state.context;
  try {
    const [memory, planned] = await Promise.all(["/memory", "/follow-ups"].map((path) => api("GET", `${path}?context=${context}`)));
    if (context === state.context) { data = { ...memory, planned }; problem = null; }
  } catch (error) { if (context === state.context) { data = null; problem = { context, text: error.message }; } }
  asking = null;
  redraw();
}

/** Both send the ID of the version that is on the screen. If it changed since, the gateway refuses. */
const change = (method, entry, text) => attempt(async () => {
  const path = `/memory/${encodeURIComponent(entry.id)}`;
  if (method === "DELETE" && !await confirmed("Forget this?", `“${entry.text}” is deleted from the memory. Old conversations still contain what was said in them.`, "Forget")) return;
  try {
    const now = await (method === "DELETE" ? api("DELETE", `${path}?context=${data.context}`) : api("PATCH", path, { context: data.context, text }));
    data = { ...data, ...now }; editing = null;
    say(method === "DELETE" ? "Forgotten." : "Saved.");
    redraw();
  } catch (error) {
    if (error.status !== 409) throw error;
    toast(error.message); editing = null;
    await loadMemory();
  }
});

function entryRow(entry) {
  if (editing === entry.id) return el("form", { class: "row", "data-key": `edit ${entry.id}`, onsubmit: (event) => { event.preventDefault(); change("PATCH", entry, $("m-text").value.trim())(); } },
    el("div", { class: "row-main remember" }, el("textarea", { id: "m-text", "aria-label": "Correct this entry", rows: 3, required: true, maxlength: 2000, "data-own": true }, entry.text),
      el("div", { class: "actions" }, el("button", { type: "button", onclick: () => { editing = null; redraw(); } }, "Cancel"), el("button", { class: "primary" }, "Save"))));
  return el("div", { class: "row entry", "data-key": entry.id },
    el("span", { class: "row-main" }, el("span", { class: "row-title" }, entry.text), entry.source && el("span", { class: "meta" }, `${SOURCE[entry.source] ?? entry.source}, ${date(entry.recorded_at)}`)),
    el("button", { "aria-label": `Correct: ${entry.text}`, onclick: () => { editing = entry.id; redraw(); $("m-text").focus(); } }, "Correct"),
    el("button", { "aria-label": `Forget: ${entry.text}`, onclick: change("DELETE", entry) }, "Forget"));
}
function plannedRow(item) {
  const cancel = attempt(async () => { await api("DELETE", `/follow-ups/${item.id}?context=${data.context}`); await loadMemory(); });
  return el("div", { class: "row entry", "data-key": item.id },
    el("a", { class: "row-main", href: `#/c/${item.conversation_id}` }, el("span", { class: "row-title" }, item.text),
      el("span", { class: "meta" }, moment(item.next_at), item.repeats && `, repeats, ${item.times_left} left`)),
    el("button", { "aria-label": `Cancel: ${item.text}`, onclick: cancel }, "Cancel"));
}

export function memoryView() {
  const page = (...parts) => el("div", { class: "page", "data-key": `memory ${state.context}` }, el("h1", {}, "Memory"), ...parts);
  if (data?.context !== state.context && problem?.context !== state.context) {
    if (asking !== state.context) loadMemory();
    return page(el("p", { class: "meta" }, "Opening the memory"));
  }
  const again = el("div", { class: "actions" }, el("button", { onclick: () => { problem = null; data = null; redraw(); } }, "Try again"));
  if (data?.context !== state.context) return page(el("p", { class: "lead" }, problem.text), again);
  const of = (kind) => data.entries.filter((entry) => entry.kind === kind).map(entryRow), used = data.limits.profile;
  const list = (rows) => rows.length ? [el("div", { class: "list" }, rows)] : [];
  return page(
    el("p", { class: "lead" }, `What JARVIS knows in ${label(state.context)}. Tell JARVIS what to remember, and correct or delete it here.`),
    section("Planned", list(data.planned.map(plannedRow))),
    section("Always known", list(of("profile")), used && el("p", { class: "meta" }, `Part of every conversation. ${used.used} of ${used.limit} characters.`)),
    section("Remembered when it matters", list(of("fact")), data.more && el("p", { class: "meta" }, "There are more than this page can show.")),
    section("Notes of JARVIS", list(of("note"))),
    !data.entries.length && el("p", { class: "meta" }, "Nothing yet."));
}
export const leaveMemory = () => { data = null; problem = null; editing = null; };
