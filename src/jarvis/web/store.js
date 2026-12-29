// What the client knows, and how it talks to the gateway. The gateway decides everything, this is only a copy.

export const FINAL = ["succeeded", "needs_attention", "failed", "cancelled"];
export const state = {
  me: null, context: null, projects: [], conversations: [], jobs: [], approvals: [], decided: [], permissions: [],
  status: null, conv: null, wanted: null, job: null, project: null, online: false,
  live: {}, tools: {}, step: null, call: null, drafts: {}, task: null, busy: {}, changed: {},
};

export class ApiError extends Error { constructor(message, status) { super(message); this.status = status; } }
export const signedOut = { then: () => {} };

export async function api(method, path, body) {
  let response;
  try {
    response = await fetch(`/api/v1${path}`, { method, headers: body ? { "Content-Type": "application/json" } : {}, body: body && JSON.stringify(body) });
  } catch { throw new ApiError("JARVIS cannot be reached. Is it running on your computer?", 0); }
  const data = await response.json().catch(() => ({}));
  if (response.status === 401 && path !== "/login") { signedOut.then(); throw new ApiError("Sign in again", 401); }
  if (!response.ok) throw new ApiError(typeof data.detail === "string" ? data.detail : "Check what you entered", response.status);
  return data;
}

export const newKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
export const mine = (rows) => rows.filter((row) => row.context === state.context);
export const elsewhere = () => state.approvals.filter((row) => row.context !== state.context);
export const label = (name) => state.me.contexts.find((c) => c.name === name)?.label ?? name;
export const projectName = (slug) => state.projects.find((p) => p.slug === slug)?.name ?? (slug.startsWith("task:") ? "Hermes' own work" : slug);
export const coding = (job) => !job.project.includes(":"); // other runners name their work like "task:…"
export const running = () => mine(state.jobs).filter((j) => !FINAL.includes(j.state) && j.state !== "awaiting_approval");

export const clock = (seconds) => new Date(seconds * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
export const day = (seconds) => {
  const date = new Date(seconds * 1000);
  return date.toDateString() === new Date().toDateString() ? clock(seconds) : date.toLocaleDateString([], { day: "numeric", month: "short" });
};
export const span = (seconds) => {
  const whole = Math.max(0, Math.floor(seconds)), hours = Math.floor(whole / 3600);
  const rest = `${Math.floor(whole / 60) % 60}:${String(whole % 60).padStart(2, "0")}`;
  return hours ? `${hours}:${rest.padStart(5, "0")}` : rest;
};

// Unsent messages stay on this device until the gateway has confirmed them.
export const outbox = () => JSON.parse(localStorage.getItem("jarvis.outbox") ?? "[]");
export const saveOutbox = (rows) => localStorage.setItem("jarvis.outbox", JSON.stringify(rows));

export function route() {
  const [, name = "", id] = location.hash.split("/");
  return { name: { "": "talk", c: "talk", work: "activity" }[name] ?? name, id };
}
export async function loadAll() {
  const paths = ["/projects", "/conversations", "/jobs", "/approvals", "/approvals/history", "/permissions"];
  const before = state.approvals;
  [state.projects, state.conversations, state.jobs, state.approvals, state.decided, state.permissions] = await Promise.all(paths.map((p) => api("GET", p)));
  for (const now of state.approvals) {
    const old = before.find((row) => row.id === now.id);
    if (old && old.digest !== now.digest) state.changed[now.id] = true;
  }
}
export async function loadStatus() { state.status = await api("GET", "/status"); }
export async function loadConversation(id) {
  const conv = await api("GET", `/conversations/${id}`);
  if (route().name === "talk" && (!state.conv || state.conv.id === id || state.wanted === id)) state.conv = conv;
}
export async function loadJob(id) {
  const job = await api("GET", `/jobs/${id}`);
  if (route().id === id) state.job = job;
}
