"use strict";

const report = JSON.parse(document.querySelector("#report").textContent);
const $ = (selector) => document.querySelector(selector);
const svg = $("#graph");
const board = $("#board");
const format = new Intl.NumberFormat("en");
const byId = new Map(report.nodes.map(node => [node.id, node]));
const statusOrder = {changed: 0, impacted: 1, context: 2};
const routes = report.routes;
let mode = "module";
let selected = report.nodes.find(node => node.state === "changed" && node.kind !== "module")?.path
  ?? report.nodes.find(node => node.state === "changed")?.id ?? "";
let zoom = 1;
let rendered = new Map();

function element(name, text, className, parent) {
  const node = document.createElement(name);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  if (parent) parent.append(node);
  return node;
}

function vector(name, attrs, parent = svg, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  parent.append(node);
  return node;
}

function short(text, max) {
  return text.length > max ? text.slice(0, max - 1) + "…" : text;
}

function groupModules(nodes) {
  const modules = new Map();
  for (const item of nodes) {
    const existing = modules.get(item.path);
    if (existing) {
      if (statusOrder[item.state] < statusOrder[existing.state]) existing.state = item.state;
      existing.distance = Math.min(existing.distance ?? Infinity, item.distance ?? Infinity);
    } else {
      modules.set(item.path, { ...item, id: item.path, kind: "module", name: item.path.split("/").at(-1) });
    }
  }
  return nodes.length ? [...modules.values()] : [];
}

function choose(id, fromRoute = false) {
  selected = id;
  showInspection();
  for (const item of svg.querySelectorAll(".graph-node")) {
    item.classList.toggle("selected", item.dataset.id === selected);
  }
  for (const item of $("#routes").children) item.classList.toggle("selected", item.dataset.id === selected);
  if (fromRoute) $("#inspect").scrollIntoView({ block: "nearest" });
}

function showInspection() {
  const panel = $("#inspect");
  panel.replaceChildren();
  const graphNode = rendered.get(selected);
  const item = byId.get(selected) ?? graphNode;
  if (!item) {
    element("p", "Select a node or an impacted route.", null, panel);
    return;
  }
  const state = graphNode?.state ?? item.state;
  element("span", item.deleted ? "Deleted · " + state : state, "status " + state, panel);
  element("strong", item.kind === "module" ? item.path.split("/").at(-1) : item.name, null, panel);
  element("code", item.path + (item.kind === "module" ? "" : ":" + item.start), null, panel);
  if (item.kind === "module") {
    const related = report.nodes.filter(node => node.path === item.path && node.kind !== "module" && node.state !== "context");
    if (related.length) {
      const list = element("ul", undefined, null, panel);
      for (const node of related.slice(0, 6)) element("li", node.name, null, list);
      if (related.length > 6) element("li", "+" + (related.length - 6) + " in this module", null, list);
    }
  } else if (Number.isFinite(item.distance)) {
    element("p", item.distance === 0 ? "Touches the diff." : item.distance + " dependencies from the diff.", null, panel);
  }
}

function graphData() {
  const modules = mode === "module";
  const source = report.nodes.filter(node => (modules || node.kind !== "module" || node.distance !== null)
    && ($("#context").checked || node.state !== "context"));
  const nodes = modules ? groupModules(source) : source;
  const ids = new Set(nodes.map(node => node.id));
  const groupedEdges = new Map();
  for (const edge of report.edges) {
    const caller = modules ? byId.get(edge.source).path : edge.source;
    const target = modules ? byId.get(edge.target).path : edge.target;
    if (caller === target || !ids.has(caller) || !ids.has(target)) continue;
    const key = JSON.stringify([target, caller]);
    if (!groupedEdges.has(key) || groupedEdges.get(key).kind === "imports") {
      groupedEdges.set(key, { from: target, to: caller, kind: edge.kind });
    }
  }
  return { nodes, edges: [...groupedEdges.values()] };
}

function draw() {
  const { nodes, edges } = graphData();
  rendered = new Map(nodes.map(node => [node.id, node]));
  svg.replaceChildren();
  $("#empty").hidden = nodes.length > 0;

  const layers = new Map();
  for (const node of nodes) {
    const depth = node.state === "context" ? Infinity : (node.distance ?? Infinity);
    const value = depth === Infinity && node.state === "impacted" ? 1 : depth;
    if (!layers.has(value)) layers.set(value, []);
    layers.get(value).push(node);
  }
  const columns = [...layers.entries()].sort((a, b) => a[0] - b[0]);
  const logicalWidth = Math.max(board.clientWidth, columns.length * 166 + 30);
  const logicalHeight = Math.max(board.clientHeight, 103 + Math.max(0, ...columns.map(([, rows]) => rows.length)) * 68);
  svg.setAttribute("width", Math.round(logicalWidth * zoom));
  svg.setAttribute("height", Math.round(logicalHeight * zoom));
  svg.setAttribute("viewBox", [0, 0, logicalWidth, logicalHeight].join(" "));
  if (!nodes.length) {
    showInspection();
    return;
  }

  const defs = vector("defs", {});
  for (const [id, fill] of [["arrow", "#537aac"], ["hot-arrow", "#fa7895"]]) {
    const marker = vector("marker", { id, viewBox: "0 0 8 8", markerWidth: 7, markerHeight: 7,
      refX: 7, refY: 4, orient: "auto" }, defs);
    vector("path", { d: "M0 0 L8 4 L0 8 z", fill }, marker);
  }
  const step = (logicalWidth - 44) / columns.length;
  const cardWidth = Math.min(175, step - 39);
  const box = new Map();
  const graphMid = logicalHeight / 2 + 9;
  columns.forEach(([depth, items], index) => {
    const label = depth === 0 ? "CHANGED" : Number.isFinite(depth) ? "HOP " + depth : "CONTEXT";
    const x = 22 + index * step + (step - cardWidth) / 2;
    vector("text", { x, y: 35, class: "column-marker" }, svg, label);
    items.sort((a, b) => statusOrder[a.state] - statusOrder[b.state] || a.name.localeCompare(b.name));
    items.forEach((node, row) => {
      box.set(node.id, { x, y: graphMid + (row - (items.length - 1) / 2) * 68 - 23 });
    });
  });
  for (const edge of edges) {
    const a = box.get(edge.from);
    const b = box.get(edge.to);
    const hot = rendered.get(edge.from).state === "changed";
    const sy = a.y + 23, ty = b.y + 23;
    let path;
    if (a.x === b.x) {
      const x = a.x + cardWidth;
      path = "M" + x + "," + sy + " C" + (x + 29) + "," + sy + " " + (x + 29) + "," + ty + " " + x + "," + ty;
    } else {
      const sx = a.x + (a.x < b.x ? cardWidth : 0);
      const tx = b.x + (a.x < b.x ? 0 : cardWidth);
      const middle = (sx + tx) / 2;
      path = "M" + sx + "," + sy + " C" + middle + "," + sy + " " + middle + "," + ty + " " + tx + "," + ty;
    }
    vector("path", { d: path, class: "graph-edge " + edge.kind + (hot ? " hot" : ""),
      "marker-end": "url(#" + (hot ? "hot-arrow" : "arrow") + ")" });
  }

  for (const node of nodes) {
    const { x, y } = box.get(node.id);
    const group = vector("g", { class: "graph-node " + node.state + (node.id === selected ? " selected" : ""),
      "data-id": node.id, role: "button", tabindex: 0, "aria-label": node.path + " " + node.name + " " + node.state });
    vector("title", {}, group, node.id);
    vector("rect", { x, y, width: cardWidth, height: 46, rx: 7 }, group);
    vector("circle", { cx: x + 12, cy: y + 15, r: 3,
      fill: node.state === "changed" ? "#ff7690" : node.state === "impacted" ? "#68b6ff" : "#7e92ae" }, group);
    vector("text", { x: x + 21, y: y + 19, class: "node-name" }, group, short(node.name, Math.floor(cardWidth / 7.2) - 3));
    let label = node.path.split("/").slice(0, -1).join("/") || "/";
    if (node.kind !== "module") label = node.path + ":" + node.start;
    vector("text", { x: x + 11, y: y + 35, class: "node-path" }, group, short(label, Math.floor(cardWidth / 6.1) - 3));
    group.addEventListener("click", () => choose(node.id));
    group.addEventListener("keydown", event => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        choose(node.id);
      }
    });
  }
  showInspection();
}

$("#repository").textContent = report.title;
$("#base").textContent = report.base.slice(0, 8);
$("#head").textContent = report.head.slice(0, 8);
$("#base").title = report.base;
$("#head").title = report.head;
for (const [key, label] of [
  ["changed_symbols", "Change seeds"], ["impacted_symbols", "Downstream nodes"],
  ["impacted_modules", "Modules in scope"], ["impacted_routes", "Impacted routes"],
]) {
  const card = element("div", undefined, "metric", $("#metrics"));
  element("span", label, null, card);
  element("strong", format.format(report.summary[key]), null, card);
}
$("#route-count").textContent = format.format(routes.length);
for (const route of routes) {
  const button = element("button", undefined, "route", $("#routes"));
  button.dataset.id = route.id;
  element("span", route.method, "method", button);
  element("span", route.pattern, null, button);
  button.addEventListener("click", () => choose(route.id, true));
}
if (!routes.length) element("p", "No static routes in the impact radius.", "empty-side", $("#routes"));
if (report.benchmark) {
  const benchmark = report.benchmark;
  $("#benchmark").hidden = false;
  $("#benchmark-total").textContent = "−" + benchmark.total.reduction_pct + "% tokens";
  $("#benchmark-note").textContent = "Pinned public revisions · " + benchmark.encoding
    + " · Evidence counts the edited definition and manually identified direct callers.";
  for (const row of benchmark.cases) {
    const tr = element("tr", undefined, null, $("#benchmark-rows"));
    const repo = element("td", row.repository, null, tr);
    element("span", row.language, "language", repo);
    element("td", format.format(row.baseline_tokens), null, tr);
    element("td", format.format(row.slice_tokens), null, tr);
    element("td", "−" + row.reduction_pct + "%", null, tr);
    element("td", row.evidence_found + "/" + row.evidence_total, null, tr);
  }
}
const summary = report.summary;
const errors = report.index.head.parse_errors.length;
$("#resolution").textContent = format.format(summary.unresolved_calls) + " unresolved · "
  + format.format(summary.ambiguous_calls) + " ambiguous calls"
  + (errors ? " · " + errors + " files with parse errors" : "");
$("#context").addEventListener("change", draw);
$("#download").addEventListener("click", () => {
  const file = new Blob([JSON.stringify(report, null, 2) + "\n"], {type: "application/json"});
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = "blastmap-impact.json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
for (const [selector, value] of [["#modules", "module"], ["#symbols", "symbol"]]) {
  $(selector).addEventListener("click", () => {
    mode = value;
    $("#modules").setAttribute("aria-pressed", String(value === "module"));
    $("#symbols").setAttribute("aria-pressed", String(value === "symbol"));
    selected = value === "module" ? byId.get(selected)?.path ?? selected : selected;
    draw();
  });
}
for (const [selector, multiplier] of [["#out", 0.8], ["#in", 1.25], ["#reset", 0]]) {
  $(selector).addEventListener("click", () => {
    zoom = multiplier ? Math.max(0.65, Math.min(2.5, zoom * multiplier)) : 1;
    if (!multiplier) board.scrollTo(0, 0);
    draw();
  });
}
new ResizeObserver(draw).observe(board);
draw();
