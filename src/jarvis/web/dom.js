// A small keyed renderer. A new event changes only what is different, so a button never disappears under a finger,
// and focus, scroll positions, open details and running animations stay.

export const $ = (id) => document.getElementById(id);

const listeners = new WeakMap();
function listen(node, type, handler) {
  const known = listeners.get(node) ?? {};
  listeners.set(node, known);
  if (!(type in known)) node.addEventListener(type, (event) => known[type]?.(event));
  known[type] = handler;
}

export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (name.startsWith("on")) listen(node, name.slice(2), value);
    else node.setAttribute(name === "class" ? "class" : name, value === true ? "" : value);
  }
  node.append(...children.flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}

const keyOf = (node) => node.dataset?.key ?? (node.id || null);
const alike = (a, b) => a.nodeType === b.nodeType && a.nodeName === b.nodeName && keyOf(a) === keyOf(b);

function patch(old, made) {
  if (old.nodeType !== 1) {
    if (old.data !== made.data) old.data = made.data;
    return;
  }
  for (const { name } of [...old.attributes]) {
    // The person opened it, or the script sized it. The new version does not know that.
    if (!made.hasAttribute(name) && name !== "style" && !(name === "open" && old.nodeName === "DETAILS")) old.removeAttribute(name);
  }
  for (const { name, value } of made.attributes) if (old.getAttribute(name) !== value) old.setAttribute(name, value);
  const next = listeners.get(made) ?? {}, now = listeners.get(old) ?? {};
  for (const type of Object.keys(now)) if (!(type in next)) now[type] = null;
  for (const [type, handler] of Object.entries(next)) listen(old, type, handler);
  if (old.nodeName === "SELECT" || !old.hasAttribute("data-own")) fill(old, [...made.childNodes]);
}

/** Make the children of `parent` look like `made`. */
export function fill(parent, made) {
  made = [made].flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false)
    .map((child) => (child instanceof Node ? child : document.createTextNode(child)));
  const keyed = new Map([...parent.childNodes].filter(keyOf).map((node) => [keyOf(node), node]));
  let at = parent.firstChild;
  for (const node of made) {
    const key = keyOf(node), found = key ? keyed.get(key) : at && !keyOf(at) ? at : null;
    if (found && alike(found, node)) {
      patch(found, node);
      if (found === at) at = at.nextSibling;
      else parent.insertBefore(found, at);
    } else parent.insertBefore(node, at);
  }
  while (at) { const next = at.nextSibling; at.remove(); at = next; }
}

const PATHS = {
  menu: "M4 7h16M4 12h16M4 17h10",
  left: "M4 5h16v14H4zM9.5 5v14",
  right: "M4 5h16v14H4zM14.5 5v14",
  plus: "M12 5v14M5 12h14",
  mic: "M12 3.5a3 3 0 0 0-3 3V12a3 3 0 0 0 6 0V6.500a3 3 0 0 0-3-3zM5.500 11.500a6.500 6.500 0 0 0 13 0M12 18v3",
  up: "M12 19V5.500M6 11.500l6-6 6 6",
  end: "M7 7l10 10M17 7L7 17",
  check: "M5 12.500l4.500 4.500L19 7.500",
  shield: "M12 3.500l7 2.500v5.500c0 4.300-2.900 7.400-7 9-4.100-1.600-7-4.700-7-9V6z",
  out: "M8 16L18 6M9.500 6H18v8.500M5 10v9h9",
  warn: "M12 4.500l8.500 15h-17zM12 10v4.500M12 17v.01",
  ask: "M9.200 9.200a2.900 2.900 0 1 1 4.300 2.600c-1 .6-1.500 1.100-1.500 2.200M12 17v.01M12 3.500a8.500 8.500 0 1 0 0 17 8.500 8.500 0 0 0 0-17z",
  clock: "M12 3.500a8.500 8.500 0 1 0 0 17 8.500 8.500 0 0 0 0-17zM12 7.500V12l3 2",
  pulse: "M3.500 12h4l2.500-6 4 12 2.500-6h4",
  talk: "M4 5.500h16v11h-9L7 20v-3.500H4z",
  gear: "M4 8h9M17 8h3M4 16h3M11 16h9M15 5.800a2.200 2.200 0 1 0 0 4.400 2.200 2.200 0 0 0 0-4.400zM9 13.800a2.200 2.200 0 1 0 0 4.400 2.200 2.200 0 0 0 0-4.400z",
  memory: "M7 4.500h10v15l-5-3.500-5 3.500z",
  go: "M9.500 6l6 6-6 6",
  stop: "M7.500 7.500h9v9h-9z",
};
const SVG = "http://www.w3.org/2000/svg";
export function icon(name) {
  const svg = document.createElementNS(SVG, "svg"), path = document.createElementNS(SVG, "path");
  for (const [key, value] of Object.entries({ viewBox: "0 0 24 24", class: "icon", "aria-hidden": "true" })) svg.setAttribute(key, value);
  path.setAttribute("d", PATHS[name]);
  svg.append(path);
  return svg;
}
/** The sign of JARVIS: a j whose dot shows how things are. */
export function sign(size = "") {
  const svg = document.createElementNS(SVG, "svg");
  for (const [key, value] of Object.entries({ viewBox: "0 0 24 32", class: `sign ${size}`, "aria-hidden": "true" })) svg.setAttribute(key, value);
  const stem = document.createElementNS(SVG, "path"), dot = document.createElementNS(SVG, "circle");
  stem.setAttribute("d", "M16 12v10.500a6 6 0 0 1-6 6H7.500");
  for (const [key, value] of Object.entries({ cx: 16, cy: 4.500, r: 2.600 })) dot.setAttribute(key, value);
  svg.append(stem, dot);
  return svg;
}
