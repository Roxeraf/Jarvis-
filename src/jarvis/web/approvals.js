// Decision cards. Every word about risk, effects and possible answers comes from the gateway, and so does the rule
// behind it: this page cannot allow anything that the gateway did not offer.
import { el, icon } from "./dom.js";
import { api, clock, day, elsewhere, label, loadAll, mine, span, state } from "./store.js";
import { attempt, simulated, toast } from "./pieces.js";

const LOOK = { low: "shield", external: "out", irreversible: "warn", unclear: "ask" };
const PAST = { approved: "Approved", declined: "Declined", refused: "Refused by JARVIS", expired: "Expired" };
let redraw = () => {};
export const onDecision = (action) => { redraw = action; };

export const left = (until) => el("time", { "data-left": until, datetime: new Date(until * 1000).toISOString() }, span(until - Date.now() / 1000));

function decide(card, approve, minutes) {
  return attempt(async () => {
    if (state.busy[card.id]) return;
    state.busy[card.id] = approve ? "Approving" : "Declining";
    redraw();
    try {
      const done = await api("POST", `/approvals/${card.id}`, approve ? { approve, digest: card.digest, minutes: minutes ?? null } : { approve });
      toast(!approve ? "Declined. Nothing happens." : done.permission ? `Allowed until ${clock(done.permission.until)}.` : "Approved once.");
    } finally {
      delete state.busy[card.id]; delete state.busy[`sure:${card.id}`]; delete state.changed[card.id];
      await loadAll().catch(() => {});
      redraw();
    }
  });
}

export function approvalCard(card) {
  const { level } = card.risk, calm = level === "low", busy = state.busy[card.id], sure = state.busy[`sure:${card.id}`];
  const ask = (on) => () => { if (on) state.busy[`sure:${card.id}`] = true; else delete state.busy[`sure:${card.id}`]; redraw(); };
  const title = `q-${card.id}`;
  return el("article", { class: `ask ${calm ? "calm" : "care"} ${level}`, "data-key": card.id, "aria-labelledby": title, "aria-busy": busy ? "true" : null },
    el("header", {}, el("span", { class: "risk" }, icon(LOOK[level]), card.risk.label),
      el("span", { class: "where" }, card.context_label, simulated(card))),
    el("div", { class: "ask-body" },
      el("h2", { id: title }, card.question),
      state.changed[card.id] && el("p", { class: "problem", role: "alert" }, "This action changed. Read it again."),
      card.exact_is_code ? el("pre", { class: "exact", tabindex: 0, "aria-label": "Exact action" }, card.exact)
        : el("div", { class: "exact", tabindex: 0, role: "group", "aria-label": "Exact action" }, card.exact),
      (card.reason || card.request) && el("div", { class: "reason" },
        card.request && el("p", {}, el("span", { class: "meta" }, "You asked: "), card.request),
        card.reason && el("p", {}, el("span", { class: "meta" }, "Reason given by JARVIS: "), card.reason)),
      el("dl", { class: "facts" }, card.target.map((fact) => el("div", {}, el("dt", {}, fact.label), el("dd", {}, fact.value))),
        card.cost && el("div", {}, el("dt", {}, "Cost"), el("dd", {}, card.cost))),
      el("div", { class: "effects" }, el("h3", {}, "What can happen"), el("ul", {}, card.consequences.map((line) => el("li", {}, line)))),
      busy ? el("p", { class: "meta busy", role: "status" }, busy)
        // A tap that was meant for the old text must not approve the new one.
        : state.changed[card.id] ? el("div", { class: "answers" }, el("div", { class: "actions" },
          el("button", { onclick: () => { delete state.changed[card.id]; delete state.busy[`sure:${card.id}`]; redraw(); } }, "I have read it"), el("button", { onclick: decide(card, false) }, "Decline")))
        : sure ? el("div", { class: "sure", role: "group", "aria-label": "Confirm" }, el("p", {}, `This is hard to undo. Approve “${card.exact.length > 160 ? `${card.exact.slice(0, 160)}…` : card.exact}”?`),
          el("div", { class: "actions" }, el("button", { class: "danger", onclick: decide(card, true) }, "Yes, approve once"), el("button", { onclick: ask(false) }, "Back")))
        : el("div", { class: "answers" },
          el("div", { class: "actions" },
            card.choices.once && el("button", { class: calm ? "primary" : "firm", onclick: level === "irreversible" ? ask(true) : decide(card, true) }, "Approve once"),
            el("button", { onclick: decide(card, false) }, "Decline")),
          el("p", { class: "meta" }, card.choices.once_means),
          card.choices.minutes && el("div", { class: "timed" }, el("button", { class: "link", onclick: decide(card, true, card.choices.minutes) }, icon("clock"), `Allow for ${card.choices.minutes} minutes`),
            el("p", { class: "meta" }, card.choices.minutes_mean))),
      el("footer", { class: "meta" }, `Asked at ${clock(card.created_at)}`, card.expires_at && [". Hermes waits for ", left(card.expires_at)],
        card.conversation_id && state.conv?.id !== card.conversation_id && [". ", el("a", { href: `#/c/${card.conversation_id}` }, "Open the conversation")])));
}

/** One line for the side panel. The whole card is one tap away. */
export function approvalRow(card) {
  return el("a", { class: `row ${card.risk.level === "low" ? "calm" : "care"}`, href: "#/approvals", "data-key": card.id },
    icon(LOOK[card.risk.level]), el("span", { class: "row-main" }, el("span", { class: "row-title" }, card.action === "job" ? card.title : card.question),
      el("span", { class: "meta" }, card.risk.label, simulated(card))), icon("go"));
}

export function permissionRow(given) {
  const { scope, until } = given.permission;
  const end = attempt(async () => { await api("POST", `/permissions/${given.id}/end`); await loadAll(); redraw(); toast("Ended. JARVIS asks again."); });
  const talk = state.conversations.find((c) => c.id === given.conversation_id);
  return el("div", { class: "row", "data-key": given.id }, el("span", { class: "row-main" },
    el("span", { class: "row-title" }, scope.kind === "screen" ? "Use your computer" : `Send data to ${scope.hosts.join(", ")}`),
    el("span", { class: "meta" }, left(until), " left", talk && [" in ", el("a", { href: `#/c/${talk.id}` }, talk.title || "a conversation")])),
    el("button", { class: "small", onclick: end }, "End"));
}

function pastRow(card) {
  const what = card.action === "job" ? card.title : card.exact.split("\n")[0].slice(0, 140);
  return el("li", { class: `past ${card.state}`, "data-key": card.id }, el("time", {}, day(card.decided_at)),
    el("span", { class: "row-main" }, el("span", { class: "row-title" }, what),
      el("span", { class: "meta" }, PAST[card.state] ?? card.state, ["approved", "declined"].includes(card.state) && ` on ${card.decided_by}`,
        card.permission && ` for ${Math.round((card.permission.until - card.permission.since) / 60)} minutes`, card.note && `. ${card.note}`)));
}

export function approvalsView(switchTo) {
  const waiting = mine(state.approvals), given = mine(state.permissions), past = mine(state.decided), others = new Set(elsewhere().map((c) => c.context));
  return el("div", { class: "page narrow" }, el("header", {}, el("h1", {}, "Approvals"),
    el("p", { class: "lead" }, waiting.length ? `${waiting.length === 1 ? "One decision" : `${waiting.length} decisions`} for you in ${label(state.context)}.` : "Nothing waits for you.")),
    [...others].map((name) => el("button", { class: "elsewhere", "data-key": name, onclick: () => switchTo(name) }, `${elsewhere().filter((c) => c.context === name).length} waiting in ${label(name)}`, icon("go"))),
    waiting.map(approvalCard),
    given.length > 0 && el("section", { class: "section" }, el("h2", {}, "Allowed right now"), el("div", { class: "list" }, given.map(permissionRow))),
    past.length > 0 && el("section", { class: "section" }, el("h2", {}, "Decided"), el("ol", { class: "list" }, past.slice(0, 25).map(pastRow))),
    !past.length && !waiting.length && el("p", { class: "meta" }, "JARVIS asks here before it starts coding tasks, uses your computer or sends data. Each decision stays on record."));
}
