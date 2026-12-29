// Parts that several views share.
import { $, el, icon } from "./dom.js";
import { FINAL, coding, day, projectName, state } from "./store.js";

const STATE = {
  awaiting_approval: "Waiting for you", queued: "Queued", implementing: "Building", testing: "Testing",
  reviewing: "Reviewing", evaluating: "Judging", succeeded: "Verified", needs_attention: "Needs you",
  failed: "Failed", cancelled: "Cancelled",
};
export const stateText = (job) => job.cancel_requested && !FINAL.includes(job.state) ? "Stopping"
  : job.state === "succeeded" && !coding(job) ? "Finished" : job.state === "implementing" && !coding(job) ? "Working" : STATE[job.state];
export const stateTag = (job) => el("span", { class: `state ${job.state}` }, job.state === "succeeded" && icon("check"), stateText(job));
export const simulated = (row) => row.simulated && el("span", { class: "simulated" }, "Simulated");

let toastTimer;
export function toast(text) {
  $("toast").textContent = text;
  $("toast").classList.add("on");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").classList.remove("on"), 5000);
}
export const say = (text) => { $("news").textContent = text; }; // for screen readers only
export const attempt = (action) => async (event) => {
  event?.preventDefault?.();
  try { await action(event); } catch (error) { if (error.status !== 401) toast(error.message); }
};

/** A question of this app itself. Resolves to true or false. */
export function confirmed(title, text, yes) {
  return new Promise((resolve) => {
    const box = el("dialog", { class: "sheet", "aria-labelledby": "sheet-title", onclose: () => { resolve(box.returnValue === "yes"); box.remove(); } },
      el("form", { method: "dialog" }, el("h2", { id: "sheet-title" }, title), el("p", {}, text),
        el("div", { class: "actions" }, el("button", { value: "no" }, "Not now"), el("button", { class: "primary", value: "yes" }, yes))));
    document.body.append(box);
    box.showModal();
  });
}

function inline(text) {
  return text.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/).map((part) =>
    /^`[^`]+`$/.test(part) ? el("code", {}, part.slice(1, -1)) : /^\*\*[^*]+\*\*$/.test(part) ? el("strong", {}, part.slice(2, -2)) : part);
}
export function prose(text) {
  const out = [];
  for (const [index, block] of text.split(/^```.*$/m).entries()) {
    if (index % 2) { out.push(el("pre", { tabindex: 0 }, el("code", {}, block.replace(/^\n|\n$/g, "")))); continue; }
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
export { inline };

/** Which proof exists. A step that was not needed says so. */
export function rail(job) {
  if (!coding(job)) return null;
  const order = ["implementing", "testing", "reviewing", "evaluating"], at = order.indexOf(job.state);
  const review = { approve: "yes", request_changes: "no", unavailable: "no" }[job.review_verdict];
  const steps = [
    ["Built", job.result_commit ? "yes" : job.state === "failed" ? "no" : ""],
    ["Tested", job.tests_passed === true ? "yes" : job.tests_passed === false ? "no" : ""],
    [job.reviewer ? "Reviewed" : "No review", job.reviewer ? review ?? "" : "skip"],
    ["Judged", { accept: "yes", reject: "no" }[job.verdict] ?? ""],
  ];
  const spoken = { yes: "passed", no: "not passed", skip: "", "": "open", now: "in progress" };
  return el("ul", { class: "rail", "aria-label": "Evidence" }, steps.map(([name, mark], i) => {
    const shown = i === at ? "now" : mark;
    return el("li", { class: shown }, name, el("span", { class: "quiet-text" }, spoken[shown] && `, ${spoken[shown]}`));
  }));
}
export function jobCard(job) {
  return el("a", { class: "job", href: `#/job/${job.id}`, "data-key": job.id },
    el("span", { class: "head" }, el("strong", {}, job.title), stateTag(job)),
    el("span", { class: "head meta" }, `${projectName(job.project)}, ${day(job.created_at)}`, simulated(job)), rail(job));
}
export function jobRow(job) {
  return el("a", { class: `row ${job.state}`, href: `#/job/${job.id}`, "data-key": job.id, "aria-current": state.job?.id === job.id && "page" },
    el("span", { class: "row-main" }, el("span", { class: "row-title" }, job.title), el("span", { class: "meta" }, projectName(job.project), simulated(job))),
    stateTag(job));
}
export const section = (title, rows, more) => rows.length > 0 && el("section", { class: "section", "data-key": title }, el("h2", {}, title), more, rows);
