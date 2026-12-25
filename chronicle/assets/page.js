"use strict";
// Opens the nodes packed into this page. Text from the session only ever becomes text nodes;
// the few attributes made from it are ids, checked file names and http(s) links.
(() => {
const CHUNK = 100;          // nodes shown at once when a run of work is long
const CLIP_LINES = 30;
const CLIP_CHARACTERS = 2500;
const KEPT_SEGMENTS = 8;
const ROOM = 150000;        // elements that opening everything may add before the page gets slow
const COMPARED = 2e7;       // pairs of lines that are looked at to find what an edit changed
const PROMPTS = new Set(["typed", "midturn", "command", "sdk"]);
const SPEAKERS = {
  typed: "You", midturn: "You, while Claude was working", command: "You", notification: "Task notification",
  peer: "Message from another session", agent: "Message from an agent of this session", coordinator: "Message to this agent",
  schedule: "Scheduled prompt", sdk: "Prompt from a program", compaction: "Conversation compacted", other: "Message",
};
const BRANCHES = {rewound: "rewound", old: "no longer in the transcript", inherited: "copied from its parent"};
const PROOFS = {
  verified: "verified: put together again, it matches the recorded hash",
  mismatch: "mismatch: put together again, it differs from the recorded hash",
  unresolved: "unresolved: it could not be put together again",
  "not recorded": "not recorded",
};

// --- Elements ---

function h(tag, attributes, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes ?? {})) {
    if (name.startsWith("on")) element.addEventListener(name.slice(2), value);
    else if (value !== null && value !== undefined && value !== false) element.setAttribute(name, value === true ? "" : value);
  }
  element.append(...children.flat().filter(child => child !== null && child !== undefined && child !== ""));
  return element;
}

const span = (kind, ...children) => h("span", {class: kind}, ...children);
const many = (count, what) => `${count.toLocaleString("en")} ${what}${count === 1 ? "" : "s"}`;
const isText = value => typeof value === "string";
const bytesIn = text => new TextEncoder().encode(text).length;
const fileName = name => isText(name) && /^files\/[0-9a-f]{64}\.\w{1,8}$/.test(name) ? name : null;

function short(text, limit) {
  const line = text.slice(0, limit * 4).replace(/\s+/g, " ").trim();
  return line.length > limit ? line.slice(0, limit - 1).trimEnd() + "…" : line;
}

function size(bytes) {
  if (typeof bytes !== "number") return "";
  if (bytes < 1000) return many(bytes, "byte");
  return bytes < 1e6 ? `${Math.round(bytes / 1000).toLocaleString("en")} kB` : `${(bytes / 1e6).toFixed(1)} MB`;
}

function duration(ms) {
  const rest = Math.round(ms / 1000);
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 10000) return `${(ms / 1000).toFixed(1)} s`;
  if (rest < 60) return `${rest} s`;
  if (rest < 3600) return `${Math.floor(rest / 60)} min`;
  return `${Math.floor(rest / 3600)} h ${String(Math.floor(rest % 3600 / 60)).padStart(2, "0")} min`;
}

const clocks = {
  short: new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"}),
  full: new Intl.DateTimeFormat(undefined, {dateStyle: "long", timeStyle: "medium"}),
  second: new Intl.DateTimeFormat(undefined, {timeStyle: "medium"}),
  minute: new Intl.DateTimeFormat(undefined, {timeStyle: "short"}),
};

function clock(at, form) {
  const time = new Date(at ?? NaN);
  return Number.isNaN(time.getTime()) ? "" : clocks[form].format(time);
}

// --- The packed data ---

const ready = new Promise(done => addEventListener("DOMContentLoaded", done, {once: true}));
const cache = new Map();
let segments = null;        // thread -> its script elements in order
let index = null;
let directories = [];
const cut = new Map();      // files too long to be kept whole: path -> what the record says about it

async function unpack(script) {
  const packed = script.textContent.trim();
  const bytes = Uint8Array.fromBase64 ? Uint8Array.fromBase64(packed)
    : Uint8Array.from(atob(packed), character => character.charCodeAt(0));
  return new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"))).text();
}

const parse = text => text.split("\n").map(line => JSON.parse(line));

function nodesOf(script) {
  const nodes = cache.get(script) ?? unpack(script).then(parse);
  cache.delete(script);
  cache.set(script, nodes);
  if (cache.size > KEPT_SEGMENTS) cache.delete(cache.keys().next().value);
  return nodes;
}

async function allSegments() {
  await ready;
  segments ??= Map.groupBy(document.querySelectorAll("script[data-seg]"), script => script.dataset.thread);
  return segments;
}

async function load(thread, from, to) {
  const nodes = [];
  const scripts = (await allSegments()).get(thread) ?? [];
  for (const [number, script] of scripts.entries()) {
    const first = Number(script.dataset.first);
    const next = Number(scripts[number + 1]?.dataset.first ?? Infinity);
    if (first <= to && next > from) nodes.push(...(await nodesOf(script)).slice(Math.max(0, from - first), to - first + 1));
  }
  return nodes;
}

function theIndex() {
  index ??= ready.then(() => unpack(document.getElementById("index"))).then(text => {
    const {places, about, sources, directories: folders} = JSON.parse(text);
    directories = folders;
    for (const {path, bad_rows} of sources) {
      const why = bad_rows.map(([, why]) => why).find(why => why.startsWith("only the first"));
      if (why) cut.set(path, `Of this file ${why.replace(/\d+/g, digits => Number(digits).toLocaleString("en"))}.`);
    }
    const where = new Map();
    for (const [thread, lines] of Object.entries(places)) {
      lines.forEach((line, place) => line.split(" ").forEach(id => where.set(id, {thread, place, node: line.split(" ")[0]})));
    }
    return {where, about};
  });
  return index;
}

async function find(id) {
  const at = (await theIndex()).where.get(id);
  if (!at) return null;
  const [node] = await load(at.thread, at.place, at.place);
  return id === at.node ? node : everyCall(node).find(call => call.id === id);
}

const everyCall = node => (node.blocks ?? node.calls ?? []).filter(block => block.t === "call")
  .flatMap(call => [call, ...everyCall({calls: call.calls})]);

// --- Things that open and close ---

const folds = new WeakMap();

// `fill` returns the content each time the element opens; closing it drops the content again.
function foldable(box, button, fill) {
  let inside = null, filled = null;
  const state = {
    open() {
      if (inside) return filled;
      const content = inside = h("div", {class: "inside", "aria-busy": "true"});
      button.setAttribute("aria-expanded", "true");
      button.after(inside);
      filled = Promise.resolve().then(fill).then(
        parts => content.append(...parts.flat().filter(Boolean)),
        () => content.append(h("p", {class: "bad"}, "This part of the page is damaged and cannot be shown.")),
      ).finally(() => content.removeAttribute("aria-busy"));
      return filled;
    },
    close() {
      inside?.remove();
      inside = filled = null;
      button.setAttribute("aria-expanded", "false");
      if (button.getBoundingClientRect().top < barHeight()) scrollTo(button);
    },
    get isOpen() { return inside !== null; },
  };
  button.setAttribute("aria-expanded", "false");
  button.addEventListener("click", () => state.isOpen ? state.close() : state.open());
  folds.set(box, state);
  return box;
}

function fold(kind, label, fill) {
  const button = h("button", {type: "button", class: "opener"}, label);
  return foldable(h("div", {class: `fold ${kind}`}, button), button, fill);
}

const barHeight = () => document.getElementById("tools").offsetHeight;

// --- Runs of work ---

// Gives a `work` element its button. The ones in the page have it only as text.
function work(element) {
  const button = h("button", {type: "button", class: "opener"}, ...element.childNodes);
  element.append(button);
  return foldable(element, button, () => fillWork(element));
}

function newWork(thread, from, to, kind, ...label) {
  return work(h("div", {class: `work ${kind}`, "data-thread": thread, "data-from": from, "data-to": to}, ...label));
}

async function fillWork(element) {
  const {thread} = element.dataset, from = Number(element.dataset.from);
  const [nodes] = await Promise.all([load(thread, from, Number(element.dataset.to)), theIndex().catch(() => {})]);
  if (element.classList.contains("about")) return [aboutReply(nodes[0])];
  if (element.classList.contains("notes")) return nodes.map(notice);
  if (nodes.length <= CHUNK * 1.5) return shown(nodes, thread, from, element.parentElement.matches(".aside"));
  const parts = [];
  for (let at = 0; at < nodes.length; at += CHUNK) {
    const some = nodes.slice(at, at + CHUNK);
    parts.push(newWork(thread, from + at, from + at + some.length - 1, "part", ...done(some, at + 1, nodes.length)));
  }
  return parts;
}

function done(nodes, first, all) {
  const states = nodes.flatMap(everyCall).map(stateOf);
  const times = nodes.map(node => node.at).filter(Boolean);
  const count = name => states.filter(state => state === name).length;
  return [
    span("", `${first}–${first + nodes.length - 1} of ${all.toLocaleString("en")}`),
    times.length ? span("", `${clock(times[0], "short")} – ${clock(times.at(-1), "short")}`) : null,
    span("", many(states.length, "tool call")),
    ...["failed", "denied"].map(name => count(name) ? span("bad", `${count(name)} ${name}`) : null),
  ].filter(Boolean);
}

// Notes of Claude Code often come many at a time; such a row of them opens as one.
// The first message of an `aside` stands under its name already.
function shown(nodes, thread, from, isAside) {
  const isNamed = isAside && nodes[0].t === "turn", parts = isNamed ? [turn(nodes[0], false)] : [];
  for (let at = isNamed ? 1 : 0; at < nodes.length;) {
    let end = at;
    while (end < nodes.length && nodes[end].t === "notice" && nodes[end].kind !== "API error") end++;
    if (end - at < 4) {
      parts.push(render(nodes[at++]));
      continue;
    }
    const kinds = [...new Set(nodes.slice(at, end).map(kindOf))].join(", ");
    parts.push(newWork(thread, from + at, from + end - 1, "notes", span("tool", many(end - at, "note")), span("gist", kinds)));
    at = end;
  }
  return parts;
}

const render = node => ({turn, step, shape}[node.t] ?? notice)(node);

function named(element, node) {
  element.dataset.id = node.id;
  element.tabIndex = -1;
  return element;
}

const badge = node => BRANCHES[node.branch] ? span("state warn", BRANCHES[node.branch]) : null;

function turn(node, isNamed = true) {
  return named(h("div", {class: PROMPTS.has(node.origin) ? "message prompt" : "message"},
    isNamed ? h("p", {class: "label"}, SPEAKERS[node.origin] ?? node.origin, " ", time(node.at), badge(node)) : null, body(node.body, plainText),
    node.sent ? fold("plain", ["As sent to Claude"], () => body(node.sent)) : null), node);
}

const time = (at, form = "short") => at ? h("time", {datetime: at, title: clock(at, "full")}, clock(at, form)) : null;
const kindOf = node => String(node.kind).replaceAll("_", " ");

// Claude Code escapes what it puts into a task notification.
const isNews = text => text.startsWith("<task-notification>");
const unescaped = text => text.replace(/&(lt|gt|amp);/g, (_, name) => ({lt: "<", gt: ">", amp: "&"})[name]);

function notice(node) {
  const text = (node.body ?? []).map(part => part.text ?? "").join("\n");
  const bad = node.kind === "API error", isCut = cutAt(node), said = text.slice(0, 2000).replace(/<\/?[a-z][\w-]*>/g, " ");
  return named(fold("note", [span(bad ? "state bad" : "tool", kindOf(node)), span("gist", short(isNews(text) ? unescaped(said) : said, 200) || filesSaid(node.body)), isCut ? span("state warn", "not complete") : null, badge(node)],
    () => [...contents(node), node.unsent ? fold("plain", ["The long form, which was not sent"], () => body(node.unsent)) : null, foot(node)]), node);
}

const cutAt = node => node.branch === "old" ? undefined : (node.src ?? []).map(([path]) => cut.get(path)).find(Boolean);

function contents(node) {
  const said = cutAt(node);
  return said ? [h("p", {class: "quiet"}, said), ...body(node.body, text => clipped(text, "text", "the first"))] : body(node.body);
}

function filesSaid(parts) {
  const count = (parts ?? []).filter(part => part.file).length;
  return count ? many(count, "file") : "(empty)";
}

// --- Steps ---

function step(node) {
  const button = h("button", {type: "button", class: "when", title: "What was sent to the model for this step, and its model, effort and tokens"},
    clock(node.at, "second"), " ", span("word", node.request.status === "not recorded" ? "details" : "prompt"));
  const blocks = node.blocks.map(block => ({
    text: () => h("div", {class: "text"}, prose(block.text)),
    note: () => h("div", {class: "text thought"}, prose(block.text)),
    call: () => callRow(block),
  })[block.t]?.()).filter(Boolean);
  if (!blocks.length) {
    blocks.push(h("p", {class: "quiet"}, node.blocks.length ? "Thinking only; its text is not recorded." : "This request got no answer."));
  }
  const element = h("div", {class: "step"}, button, h("div", {class: "blocks"}, badge(node), ...blocks));
  return named(foldable(element, button, () => [aboutStep(node)]), node);
}

// The words of a final reply are in the page already; this is the rest of its step.
function aboutReply(node) {
  return h("div", {}, node.blocks.map(block => block.t === "note" ? h("div", {class: "text thought"}, prose(block.text))
    : block.t === "call" ? callRow(block) : null), aboutStep(node));
}

const INPUT = {cache_read_input_tokens: "from the cache", cache_creation_input_tokens: "written to the cache", input_tokens: "not cached"};

function aboutStep(node) {
  const {request, usage} = node;
  const said = count => count.toLocaleString("en");
  const into = Object.entries(INPUT).filter(([name]) => usage?.[name]);
  const how = into.map(([name, what]) => `${said(usage[name])} ${what}`).join(", ");
  const thought = usage?.output_tokens_details?.thinking_tokens;
  const added = request.added ?? [];
  return h("div", {class: "panel"},
    facts([
      ["Time", clock(node.at, "full")], ["Model", node.model], ["Effort", node.effort], ["Stopped because", node.stop],
      ["Input tokens", how && `${said(into.reduce((sum, [name]) => sum + usage[name], 0))}: ${how}`],
      ["Output tokens", usage?.output_tokens && said(usage.output_tokens) + (thought ? `, ${said(thought)} of them thinking` : "")],
      ["Thinking", node.blocks.some(block => block.t === "reasoning") ? "took place; its text is not recorded" : null],
      ["Prompt", PROOFS[request.status] + (request.why ? ` (${request.why})` : "")],
      ["System prompt", request.shape ? link(request.shape, "system prompt and tools of this request") : null],
      ["Left out", request.removed ? `${many(request.removed, "message")} of the request before` : null],
    ]),
    request.params ? fold("plain", ["Parameters"], () => [values(request.params)]) : null,
    added.length ? h("div", {}, h("p", {class: "label"}, request.reset ? "The whole prompt" : "Added to the prompt since the request before"),
      h("ol", {class: "added"}, added.map(part => h("li", {}, part.ref ? reference(part.ref) : sentAs(part))))) : null,
    foot(node));
}

function facts(rows) {
  return h("dl", {class: "facts"}, rows.filter(([, value]) => value).map(([name, value]) => h("div", {}, h("dt", {}, name), h("dd", {}, value))));
}

const link = (id, text) => h("a", {href: `#${encodeURIComponent(id)}`}, text ?? id);

// A link that says what it leads to as soon as that is known.
function reference(id) {
  const made = link(id);
  find(id).then(node => {
    if (!node) return;
    const said = {
      call: () => ["Result of ", toolName(node.tool), ": ", gist(node).join(" ")], step: () => [node.blocks.some(block => block.t === "call")
        ? "Claude called " + everyCall(node).map(call => toolName(call.tool)).join(", ") : "Claude: " + first(node.blocks)],
      turn: () => [`${SPEAKERS[node.origin]}: ${first(node.body)}`], notice: () => [`${kindOf(node)}: ${first(node.body)}`],
    }[node.t];
    if (said) made.replaceChildren(short(said().join(""), 140));
  }, () => {});
  return made;
}

// Text that a request holds and no node does; a result says which call it answers.
function sentAs(part) {
  const shown = part.text === "" ? ["(empty)"] : body([part]);
  if (!part.answers) return shown;
  const call = part.answers.startsWith("c-") ? reference(part.answers) : `Result of ${part.answers}`;
  return [h("p", {class: "label"}, call, ", sent in another form", part.error ? ", as an error" : "", ":"), ...shown];
}

const first = parts => (parts ?? []).find(part => part.text)?.text ?? filesSaid(parts);

const ROWS = 20;            // of a file that are named under what came from them

function foot(node, ...said) {
  const places = node.src ?? [];
  const files = [...Map.groupBy(places, ([path]) => path)].map(([path, its]) => `${path.split("/").at(-1)}:${its.slice(0, ROWS).map(([, row]) => row).join(", ")}`
    + (its.length > ROWS ? ` and ${many(its.length - ROWS, "more row")}` : ""));
  return h("p", {class: "foot"}, said.filter(Boolean).map(text => h("span", {}, text)), files.length ? h("span", {title: places.map(place => place.join(":")).join("\n")},
    "from ", files.join("; ")) : null, copier("Copy link", () => location.href.split("#")[0] + "#" + encodeURIComponent(node.id)));
}

// --- Tool calls ---

const stateOf = call => call.permission?.denial ? "denied" : call.result?.error ? "failed" : call.result ? "" : "no result";
const toolName = tool => tool ? tool.replace(/^mcp__.+?__(?=.)/, "") : "call without a name";
const serverOf = tool => /^mcp__(.+?)__./.exec(tool ?? "")?.[1];

const MAIN_INPUTS = ["command", "file_path", "notebook_path", "pattern", "query", "url", "skill", "message", "to", "prompt",
  "description", "path", "code", "script", "text", "task_id"];

// What a call is about: the description Claude gave and the input that matters most.
function gist(call) {
  const input = call.input, flow = call.workflow && document.getElementById(call.workflow);
  if (flow) return [flow.querySelector("strong").textContent];
  if (!input || typeof input !== "object") return [short(String(input ?? ""), 200)];
  const name = MAIN_INPUTS.find(name => isText(input[name]) && input[name]);
  let value = name ? input[name] : Object.entries(input).map(([name, value]) => `${name}: ${isText(value) ? value : JSON.stringify(value)}`).join(", ");
  const home = directories.find(directory => value.startsWith(directory + "/"));
  if (home && /path$/.test(name)) value = value.slice(home.length + 1);
  const said = isText(input.description) && name !== "description" ? short(input.description, 160) : "";
  return [said, short(value, 240)].filter(Boolean);
}

function callRow(call) {
  const state = stateOf(call), [said, value] = gist(call).length > 1 ? gist(call) : ["", gist(call)[0] ?? ""];
  const row = fold("call", [
    span("tool", toolName(call.tool), serverOf(call.tool) ? h("small", {}, ` ${serverOf(call.tool)}`) : null), span("gist", said ? h("bdi", {}, said) : null, said && value ? " " : null, h("bdi", {class: "value"}, value)),
    document.getElementById(call.agent ?? call.workflow ?? "")?.querySelector(".state").cloneNode(true),
    state ? span(state === "no result" ? "state warn" : "state bad", state) : null,
    call.ms >= 1000 ? span("took", duration(call.ms)) : null,
  ], () => callDetails(call, row));
  if (state === "failed" || state === "denied") {
    row.append(h("p", {class: "why"}, short(first(call.result?.body), 200)));
  }
  return named(row, call);
}

async function callDetails(call, row) {
  const {about} = await theIndex();
  const permission = call.permission && Object.entries(call.permission).map(([name, value]) => name === "decision" ? value : `${name}: ${value}`).join(", ");
  return [
    input(call.tool, call.input),
    call.wire ? fold("plain", ["The input as Claude wrote it, before Claude Code changed it"], () => [values(call.wire)]) : null,
    call.calls?.length ? h("div", {class: "nested"}, h("p", {class: "label"}, "Calls its code made"), call.calls.map(callRow)) : null,
    call.agent ? card(call.agent, about, row) : null,
    call.workflow ? card(call.workflow, about, row) : null,
    h("p", {class: "label"}, "Result"),
    ...result(call),
    ...beside(call.result ?? {}),
    foot({id: call.id, src: call.result?.src}, call.ms === null ? "time taken not recorded" : `took ${duration(call.ms)}`,
      `permission: ${permission || "not recorded"}`, call.tool?.startsWith("mcp__") ? call.tool : null),
  ];
}

function result(call) {
  if (!call.result) return [h("p", {class: "quiet"}, "No result was recorded.")];
  const {saved} = call.result;
  const parts = body(call.result.body, call.agent ? undefined : block);
  if (call.result.error) parts.forEach(part => part.classList.add("failed"));
  if (!parts.length) parts.push(h("p", {class: "quiet"}, "The result is empty."));
  if (!saved) return parts;
  const name = [saved.complete ? "The whole output, " : "The start of the output, which had ", size(saved.bytes)];
  if (fileName(saved.file)) parts.push(h("p", {}, h("a", {href: saved.file}, name.join(""))));
  else if (saved.file) parts.push(fold("plain", name, async () => contents(await find(saved.file))));
  else parts.push(h("p", {class: "quiet"}, `The whole output${saved.bytes ? ` (${size(saved.bytes)})` : ""} went to a file that was not kept.`));
  return parts;
}

const REMARKS = {
  hiddenRunFailure: what => `a run failed although the exit code does not say so (${what})`,
  bashEditDiff: () => "which files this command changed is not known",
  userModified: () => "the user changed this before accepting it",
};

// What Claude Code recorded beside the result: its remarks, and the changes in files that the call does not show.
function beside({notes, changes}) {
  const remarks = Object.entries(notes ?? {}).map(([name, text]) => (REMARKS[name] ?? String)(text));
  return [
    remarks.length ? h("p", {class: "quiet"}, `Claude Code noted: ${remarks.join("; ")}`) : null,
    ...(changes ?? []).flatMap(({path, state, text}) => [
      h("p", {class: "label"}, "File ", state, ": ", h("bdi", {}, path), text ? null : ", without its lines"), text ? patch(text) : null]),
  ];
}

function patch(text) {
  return h("pre", {class: "difference"}, text.split("\n").map(line => {
    const tag = {"+": "ins", "-": "del", " ": "span"}[line[0]];
    return tag ? h(tag, {}, line.slice(1) + "\n") : h("span", {class: "place"}, line + "\n");
  }));
}

function input(tool, given) {
  if (!given || typeof given !== "object") return block(String(given ?? ""));
  const edits = Array.isArray(given.edits) ? given.edits : [given];
  if (!/Edit$/.test(tool ?? "") || !edits.every(edit => isText(edit?.old_string) && isText(edit?.new_string))) return values(given);
  const rest = Object.fromEntries(Object.entries(given).filter(([name]) => !["old_string", "new_string", "edits"].includes(name)));
  return h("div", {}, values(rest), edits.map(edit => difference(edit.old_string, edit.new_string)));
}

// An object with its strings readable: short ones beside their name, long ones below it.
function values(given) {
  if (Array.isArray(given) || typeof given !== "object") return block(isText(given) ? given : JSON.stringify(given, null, 2));
  return h("dl", {class: "values"}, Object.entries(given).map(([name, value]) => {
    const text = isText(value) ? value : JSON.stringify(value, null, 2);
    const small = name !== "command" && text.length <= 120 && !text.includes("\n");
    return h("div", {class: small ? "small" : ""}, h("dt", {}, name), h("dd", {}, small ? h("bdi", {}, text) : block(text)));
  }));
}

function difference(before, after) {
  // An empty text has no line, and a line break at the end of both begins none.
  const areWhole = [before, after].every(text => !text || text.endsWith("\n"));
  const [old, now] = [before, after].map(text => text ? text.split("\n").slice(0, areWhole ? -1 : undefined) : []);
  let start = 0, end = 0;
  while (start < Math.min(old.length, now.length) && old[start] === now[start]) start++;
  while (end < Math.min(old.length, now.length) - start && old.at(-1 - end) === now.at(-1 - end)) end++;
  const same = some => some.map(line => ["span", line]);
  return h("pre", {class: "difference"}, [
    ...same(old.slice(0, start)), ...compared(old.slice(start, old.length - end), now.slice(start, now.length - end)), ...same(end ? old.slice(-end) : []),
  ].map(([tag, line]) => h(tag, {}, line + "\n")));
}

// The lines of both texts in order, those that stand in both once, and as many of these as there can be.
function compared(old, now) {
  if (old.length * now.length > COMPARED) return [...old.map(line => ["del", line]), ...now.map(line => ["ins", line])];
  const width = now.length + 1, common = new Uint16Array((old.length + 1) * width);  // how many from two lines to the ends
  for (let i = old.length - 1; i >= 0; i--) {
    for (let j = now.length - 1; j >= 0; j--) {
      const at = i * width + j;
      common[at] = old[i] === now[j] ? common[at + width + 1] + 1 : Math.max(common[at + width], common[at + 1]);
    }
  }
  const lines = [];
  for (let i = 0, j = 0; i < old.length || j < now.length;) {
    const at = i * width + j;
    if (i < old.length && old[i] === now[j]) lines.push(["span", old[i++]]), j++;
    else if (j === now.length || i < old.length && common[at + width] >= common[at + 1]) lines.push(["del", old[i++]]);
    else lines.push(["ins", now[j++]]);
  }
  return lines;
}

// --- Bodies ---

function body(parts, show = plainText) {
  return (parts ?? []).map(part => {
    if (isText(part.text)) return show(part.text);
    const name = fileName(part.file);
    if (!name) return null;
    if (String(part.media).startsWith("image/")) return h("a", {href: name}, h("img", {src: name, alt: "Image, opens on its own", loading: "lazy"}));
    return h("p", {}, h("a", {href: name}, `${part.media} file, ${size(part.bytes)}`));
  }).filter(Boolean);
}

const plainText = text => clipped(text, "text");
const block = text => clipped(text, "block");

// Long text shows its start and a button for the rest: "all" lines, or "the first" ones that were kept.
function clipped(text, kind, which = "all") {
  let end = -1;
  for (let lines = 0; lines < CLIP_LINES && (end = text.indexOf("\n", end + 1)) >= 0;) lines++;
  if (end < 0 || end > CLIP_CHARACTERS) end = CLIP_CHARACTERS;
  const content = h("pre", {}, text.length > end * 1.2 ? text.slice(0, end) : text);
  const box = h("div", {class: kind}, content, copier("Copy", () => text));
  if (text.length > end * 1.2) {
    const all = `${many(text.replace(/\n$/, "").split("\n").length, "line")}, ${size(bytesIn(text))}`;
    const more = h("button", {type: "button", class: "more", onclick: () => {
      content.textContent = text;
      delete content.dataset.start;
      more.remove();
    }}, `Show ${which} ${all}`);
    content.dataset.start = `This is only the start of ${all}.`;  // for paper, where no button helps
    box.append(more);
  }
  return box;
}

function copier(label, text) {
  const button = h("button", {type: "button", class: "copy", onclick: async () => {
    try {
      await navigator.clipboard.writeText(text());
    } catch {
      const area = h("textarea", {"aria-hidden": "true", class: "away"});
      area.value = text();
      document.body.append(area);
      area.select();
      document.execCommand("copy");
      area.remove();
      button.focus();
    }
    button.textContent = "Copied";
    setTimeout(() => { button.textContent = label; }, 1500);
  }}, label);
  return button;
}

// --- Agents and workflows ---

// The card from the list of agents, shown where the agent was started.
function card(id, about, row) {
  const entry = document.getElementById(id);
  if (!entry) return null;
  // A fork holds a copy of the call that started it.
  if (row.closest(`[data-agent="${CSS.escape(id)}"], [id="${CSS.escape(id)}"]`)) {
    return h("p", {class: "quiet"}, "This call started the agent whose steps you are reading.");
  }
  const own = entry.querySelector(":scope > .work");
  const copy = entry.querySelector(".card").cloneNode(true);
  copy.querySelector(".started")?.remove();
  return h("div", {class: "agent", "data-agent": id}, copy,
    own ? newWork(own.dataset.thread, own.dataset.from, own.dataset.to, "", ...[...own.querySelector(".opener").childNodes].map(node => node.cloneNode(true))) : null,
    aboutAgent(id, about[id] ?? {}), entry.querySelector(":scope .agents") ? h("p", {}, link(id, "Its agents")) : null);
}

function aboutAgent(id, about) {
  const runs = about.runs ?? [];
  const reports = runs.filter(run => run.report?.length);
  const parts = [reports.length ? fold("plain report", [runs.length > 1 ? "What each run returned" : "What it returned"], () => reports.flatMap((run, number) => [
    runs.length > 1 ? h("p", {class: "label"}, `Run ${runs.indexOf(run) + 1}: ${run.outcome} `, time(run.ended)) : null,
    ...body(run.report, text => h("div", {class: "text"}, prose(text))),
  ])) : null];
  if (id.startsWith("w-")) {
    parts.push(about.result ? fold("plain report", ["What it returned"], () => [isText(about.result) ? plainText(about.result) : values(about.result)]) : null);
    const kept = ranWith(about);
    if (Object.keys(kept).length || about.script || about.output) {
      parts.push(fold("plain ran", ["Phases, input and log"], () => [values(kept), about.script ? h("p", {}, link(about.script, "Its script")) : null,
        about.output ? h("p", {}, link(about.output, "Its output file")) : null]));
    }
  }
  return h("div", {class: "returned"}, parts);
}

// What a workflow was given and how it went, as far as that was recorded.
function ranWith({summary, error, phases, arguments: given, logs, tokens, tool_calls}) {
  const lines = Array.isArray(logs) ? logs.map(line => isText(line) ? line : JSON.stringify(line)).join("\n") : logs;
  return Object.fromEntries(Object.entries({summary, error, phases, arguments: given, logs: lines, tokens, tool_calls})
    .filter(([, value]) => Array.isArray(value) ? value.length : value));
}

function shape(node) {
  const system = (Array.isArray(node.system) ? node.system : [node.system]).map(part => isText(part) ? part : part?.text ?? JSON.stringify(part));
  const tools = Array.isArray(node.tools) ? node.tools : [];
  const words = system.reduce((sum, text) => sum + bytesIn(text), 0);
  return named(fold("note", [span("tool", `System prompt, ${size(words)}`), span("gist", `${many(tools.length, "tool")}: ${tools.map(tool => tool?.name).join(", ")}`)], () => [
    ...system.filter(Boolean).map(plainText),
    h("p", {class: "label"}, many(tools.length, "tool")),
    ...tools.map(tool => fold("plain", [span("tool", tool?.name ?? "tool"), span("gist", short(String(tool?.description ?? ""), 160))], () => [values(tool)])),
  ]), node);
}

// --- Markdown ---

const INLINE = /(`+)(?!`)(.+?)(?<!`)\1(?!`)|\*\*(?=\S)(.+?)(?<=\S)\*\*|\[([^\]\n]+)\]\((https?:\/\/[^\s()]+(?:\([^\s()]*\)[^\s()]*)*)\)|https?:\/\/[^\s<>"'`()\[\]]+[^\s<>"'`()\[\].,;:!?]|(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![\w*])/g;

const sign = text => span("sign", text);
const outside = (url, ...children) => h("a", {href: url, rel: "noreferrer noopener", target: "_blank"}, ...children);

// Styles Markdown in place: every character stays in the text, and only the marks are hidden. Each line has its own direction.
function prose(text) {
  const parts = document.createDocumentFragment();
  const lines = text.split("\n").map((line, number, all) => number < all.length - 1 ? line + "\n" : line);
  for (let at = 0; at < lines.length;) {
    const line = lines[at], fence = /^\s*(`{3,}(?!.*`)|~{3,})/.exec(line);
    if (fence) {
      const [marks, fenced] = fence, info = line.slice(marks.length);
      let end = at + 1;
      while (end < lines.length && !(lines[end].trim().startsWith(fenced) && /^\s*(`+|~+)\s*$/.test(lines[end]))) end++;
      // A language goes without saying; anything else, such as the name of a file, does not.
      parts.append(h("div", {class: "code"}, sign(marks), (/^[\w+#.-]*\s*$/.test(info) ? sign : text => span("info", text))(info),
        h("code", {}, lines.slice(at + 1, end).join("")), end < lines.length ? sign(lines[end]) : null));
      at = end + 1;
    } else if (/^\s*\|.*\|\s*$/.test(line) && /^\s*\|[\s|:-]+\|\s*$/.test(lines[at + 1] ?? "")) {
      let end = at + 2;
      while (end < lines.length && /^\s*\|.*\|\s*$/.test(lines[end])) end++;
      parts.append(table(lines.slice(at, end)));
      at = end;
    } else {
      parts.append(proseLine(line));
      at++;
    }
  }
  return parts;
}

function proseLine(line) {
  if (!line.trim()) return h("div", {class: "gap"}, line);
  const heading = /^#{1,6} +/.exec(line);
  if (heading) return h("div", {class: "heading", dir: "auto", role: "heading", "aria-level": Math.min(6, heading[0].trim().length + 4)}, sign(heading[0]), ...inline(line.slice(heading[0].length)));
  if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) return h("div", {class: "rule"}, sign(line));
  const quote = /^\s*> ?/.exec(line);
  if (quote) return h("div", {class: "quote", dir: "auto"}, sign(quote[0]), ...inline(line.slice(quote[0].length)));
  const item = /^(\s*)([-*+]|\d{1,4}[.)]) +/.exec(line);
  if (item) {
    const made = h("div", {class: /\d/.test(item[2]) ? "item numbered" : "item", dir: "auto"}, sign(item[1]), span("point", item[0].slice(item[1].length)), ...inline(line.slice(item[0].length)));
    made.style.marginInlineStart = `${Math.min(item[1].replaceAll("\t", "    ").length, 12) * .6}em`;
    return made;
  }
  return h("div", {dir: "auto"}, ...inline(line));
}

function table(lines) {
  const row = (line, cell) => {
    const cells = line.split(/(?<!\\)\|/);
    return h("tr", {}, cells.slice(1, -1).map((text, number) => h(cell, {}, sign(number ? "|" : cells[0] + "|"), ...inline(text),
      number === cells.length - 3 ? sign("|" + cells.at(-1)) : null)));
  };
  const made = h("table", {}, h("thead", {}, row(lines[0], "th")),
    h("tbody", {}, h("tr", {class: "sign"}, h("td", {}, lines[1])), lines.slice(2).map(line => row(line, "td"))));
  // A "|" inside a cell is written "\|", in code too.
  const texts = document.createTreeWalker(made, NodeFilter.SHOW_TEXT);
  while (texts.nextNode()) {
    const at = texts.currentNode.data.indexOf("\\|");
    if (at < 0) continue;
    const mark = texts.currentNode.splitText(at);
    mark.splitText(1);
    mark.replaceWith(sign("\\"));
  }
  return h("div", {class: "wide", dir: "auto"}, made);
}

function inline(text) {
  if (text.length > 5000) return [text];
  const parts = [];
  let last = 0;
  for (const match of text.matchAll(INLINE)) {
    const [whole, ticks, code, bold, label, url, slanted] = match;
    parts.push(text.slice(last, match.index));
    if (ticks) parts.push(sign(ticks), h("code", {}, code), sign(ticks));
    else if (bold) parts.push(sign("**"), h("strong", {}, ...inline(bold)), sign("**"));
    else if (label) parts.push(sign("["), outside(url, label), sign("]"), span("url", `(${url})`));
    else if (slanted) parts.push(sign("*"), h("em", {}, slanted), sign("*"));
    else parts.push(outside(whole, whole));
    last = match.index + whole.length;
  }
  parts.push(text.slice(last));
  return parts.filter(Boolean);
}

// --- Going to a place ---

function idIn(hash) {
  try {
    return decodeURIComponent(hash.slice(1));
  } catch {
    return hash.slice(1);
  }
}

const covers = ({dataset}, at) => dataset.thread === at.thread && Number(dataset.from) <= at.place && at.place <= Number(dataset.to);
const inside = (element, id) => element.querySelector(`[data-id="${CSS.escape(id)}"]`);

async function unfold(id) {
  const at = (await theIndex()).where.get(id);
  let area = at && works.find(one => covers(one, at)), found = null;
  while (area && !found) {
    openAround(area);
    await folds.get(area).open();
    found = inside(area, id);
    const holder = found ? null : inside(area, at.node);
    // A call that code made is inside the call that ran the code.
    for (const row of holder ? holder.querySelectorAll(".call") : []) {
      await folds.get(row).open();
      if ((found = inside(row, id))) break;
      folds.get(row).close();
    }
    area = [...area.querySelectorAll(".work")].find(one => covers(one, at));
  }
  return found;
}

function openAround(element) {
  for (let outer = element.closest("details"); outer; outer = outer.parentElement.closest("details")) outer.open = true;
}

// Shows the node, call, agent or section with this id; `seek` is what was searched for and the part it was found in.
async function reveal(id, seek) {
  const target = document.getElementById(id) ?? await unfold(id);
  const lost = "Nothing on this page has the id ";
  if (!target) return say(`${lost}${id}.`);
  if (tools.said.textContent.startsWith(lost)) say("");
  openAround(target);
  if (target.matches(".fold")) await folds.get(target).open();
  if (!seek && target.matches("#agents li")) await folds.get(target.querySelector(":scope > .work"))?.open();
  if (seek && seek.part) {
    const isStep = target.matches(".step");  // which shows its thinking already
    const hidden = isStep ? seek.part === "request" && target : target.querySelector({
      sent: ":scope > .fold", unsent: ":scope > .inside > .fold", report: ":scope > .returned > .report", ran: ":scope > .returned > .ran"}[seek.part] ?? ":scope > .work");
    if (hidden) await folds.get(hidden)?.open();
  }
  document.querySelectorAll(".here").forEach(one => one.classList.remove("here"));
  target.classList.add("here");
  target.focus({preventScroll: true});
  const range = seek?.query ? await highlight(target, seek.query) : null;
  range?.startContainer.parentElement.closest(".tall")?.nextElementSibling.click();
  scrollTo(range ?? target, Boolean(range));
  // Images and closed parts above may still change the place.
  requestAnimationFrame(() => scrollTo(range ?? target, Boolean(range)));
}

function scrollTo(place, centered) {
  const box = place.getBoundingClientRect(), bar = barHeight();
  const room = innerHeight - bar;
  window.scrollBy({top: box.top - bar - (centered ? room / 3 : 12), behavior: "instant"});
}

async function highlight(element, {pattern, raw}) {
  // Values inside others are shown packed.
  const ranges = await lookFor(element, pattern) ?? await lookFor(element, new RegExp(raw, "giu")) ?? [];
  if (globalThis.Highlight) CSS.highlights.set("found", new Highlight(...ranges));
  return ranges[0];
}

// Where the words are, first in what is open and then in one closed part after the other. The right one stays open.
async function lookFor(element, pattern) {
  const marked = () => [false, true].map(hasMarks => matches(element, pattern, hasMarks)).find(ranges => ranges.length);
  let ranges = marked();
  if (ranges) return ranges;
  for (const raw of element.querySelectorAll("details.raw")) raw.open = true;
  for (const more of element.querySelectorAll(".more")) more.click();
  ranges = marked();
  // What nobody typed, such as the summary of a conversation, is under its first line, and much of it in parts.
  for (const part of ranges ? [] : element.querySelectorAll(".plain, .work.part, :scope.aside > .work")) {
    const state = folds.get(part);
    if (state.isOpen) continue;
    await state.open();
    if ((ranges = await lookFor(part, pattern))) break;
    state.close();
  }
  return ranges;
}

// The text in an element as it reads, or with the marks of its Markdown, and where in it each text node begins.
function written(element, hasMarks = false) {
  const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT), places = [];
  let text = "";
  while (walker.nextNode()) {
    const {data, parentElement} = walker.currentNode;
    if (hasMarks || !parentElement.closest(".sign")) {
      places.push([text.length, walker.currentNode]);
      text += data;
    } else if (data.includes("|")) text += " ";  // the border of a cell
  }
  return {text, places};
}

function matches(element, pattern, hasMarks) {
  const {text, places} = written(element, hasMarks);
  const at = position => {
    let low = 0, high = places.length - 1;
    while (low < high) {
      const middle = Math.ceil((low + high) / 2);
      if (places[middle][0] <= position) low = middle; else high = middle - 1;
    }
    return [places[low][1], position - places[low][0]];
  };
  const ranges = [];
  pattern.lastIndex = 0;
  for (const match of text.matchAll(pattern)) {
    if (!match[0]) continue;
    const range = new Range(), [start, from] = at(match.index);
    range.setStart(start, from);
    const [node, offset] = at(match.index + match[0].length - 1);
    range.setEnd(node, offset + 1);
    const isOpen = start.parentElement.closest(":not(.sign)").checkVisibility() && range.getClientRects().length;
    // A line that ends in "…" may hide them; what it opens has them in full.
    const line = start.parentElement.closest(".gist, .tool");
    if (isOpen && !(line?.scrollWidth > line?.clientWidth)) ranges.push(range);
    if (ranges.length === 500) break;
  }
  return ranges;
}

// --- Search ---

const KINDS = {prompt: "Prompts", reply: "Replies", call: "Tool calls", error: "Errors", agent: "Agents"};
const chosen = new Set();
let search = null, hits = [], listed = 100, current = -1;
const tools = {};

const escaped = text => text.replace(/[.*+?^${}()|[\]\\\/]/g, "\\$&");
const packed = text => JSON.stringify(text).slice(1, -1);

// `raw` finds at least all that `pattern` does, in packed text: there line breaks and quotes are escaped, names have "_"
// for a space, Markdown has marks between words and inside them, notifications have "&gt;" for ">", and changes a sign before each line.
// The beginning of a long text is enough for that; a browser cannot match a pattern of thousands of parts.
function patterns(query) {
  const words = [...query].slice(0, 200).join("").split(/[\s_*`~#<>&|[\]:\\+-]+/).filter(Boolean);
  const between = "(?:&(?:lt|gt|amp);|[\\s_*`~#<>&|[\\]:+-]|\\\\[nrt\\\\])+", within = "(?:[*`[\\]]|\\\\\\\\)*";
  return {pattern: new RegExp(query.trim().split(/\s+/).map(escaped).join("\\s+"), "giu"),
    raw: new RegExp(words.map(word => [...word].map(letter => escaped(packed(letter))).join(within)).join(between), "iu")};
}

// Markdown as the page shows it.
const reading = text => written(prose(text)).text;

function* leaves(value) {
  if (isText(value)) yield value;
  else if (typeof value === "number") yield String(value);
  else if (value && typeof value === "object") for (const item of Object.values(value)) yield* leaves(item);
}

// Every text of a node that the page shows: [id, kinds, texts, part of the node that has to be opened, call]. Replies and thinking are Markdown.
function* spoken(node) {
  const texts = parts => (parts ?? []).filter(part => isText(part.text)).flatMap(({text}) => isNews(text) ? [text, unescaped(text)] : [text]);
  if (node.t === "turn") {
    yield [node.id, [PROMPTS.has(node.origin) ? "prompt" : "message"], texts(node.body)];
    yield [node.id, ["as sent"], texts(node.sent), "sent"];
  } else if (node.t === "notice") {
    yield [node.id, node.kind === "API error" ? ["error"] : ["note"], [...texts(node.body), kindOf(node)]];
    yield [node.id, ["note"], texts(node.unsent), "unsent"];
  } else if (node.t === "shape") yield [node.id, ["system prompt"], [...leaves(node.system), ...leaves(node.tools)]];
  else if (node.t === "step") {
    yield [node.id, ["reply"], texts(node.blocks.filter(block => block.t === "text"))];
    yield [node.id, ["thinking"], texts(node.blocks.filter(block => block.t === "note")), "note"];
    for (const call of everyCall(node)) {
      const isBad = ["failed", "denied"].includes(stateOf(call)), about = gist(call).join(" ");
      yield [call.id, isBad ? ["call", "error"] : ["call"],
        [isBad ? `${short(about, 80)} → ${first(call.result?.body)}` : about, call.tool ?? "", ...leaves(call.input), ...leaves(call.wire), ...texts(call.result?.body),
          ...leaves(call.result?.notes), ...leaves(call.result?.changes), ...(call.result?.changes ?? []).map(({text}) => text?.replace(/^[-+ ]/gm, "") ?? "")], null, call];
    }
    yield [node.id, ["request"], [...texts(node.request.added), node.request.why ?? ""], "request"];
  }
}

async function* hitsIn(script, query) {
  const text = await unpack(script);
  if (query && !query.raw.test(text)) return;
  for (const line of text.split("\n")) {
    if (query && !query.raw.test(line)) continue;
    const node = JSON.parse(line);
    let hit = null;
    for (const [id, kinds, texts, part, call] of spoken(node)) {
      // What was sent holds the words of the message again.
      if (hit && part === "sent") continue;
      hit = match(texts, kinds, query, ["reply", "thinking"].includes(kinds[0]));
      if (hit) yield {...hit, id, kinds, part, at: node.at, thread: script.dataset.thread, name: call ? toolName(call.tool) : null};
    }
  }
}

function match(texts, kinds, query, isMarkdown) {
  if (chosen.size && !kinds.some(kind => chosen.has(kind))) return null;
  if (!query) return texts.some(text => text.trim()) ? {text: texts.find(text => text.trim()), from: 0, to: 0} : null;
  const find = text => {
    query.pattern.lastIndex = 0;
    const found = query.pattern.exec(text);
    return found && {text, from: found.index, to: found.index + found[0].length};
  };
  for (const text of texts) {
    const found = find(text) ?? (isMarkdown && query.raw.test(packed(text)) ? find(reading(text)) : null);
    if (found) return found;
  }
  return null;
}

async function agentHits(query) {
  const {about} = await theIndex();
  return [...document.querySelectorAll("#agents li[id]")].flatMap(entry => {
    const card = entry.querySelector(".card"), said = about[entry.id] ?? {};
    const reports = (said.runs ?? []).flatMap(run => (run.report ?? []).map(part => part.text ?? ""));
    const kinds = card.querySelector(".state.bad") ? ["agent", "error"] : ["agent"];
    const found = [
      [null, [[...card.children].slice(0, 3).map(one => one.textContent).join(" ")]],
      ["report", [...reports, ...leaves(said.result)], reports.length > 0], ["ran", [...leaves(ranWith(said))]],
    ].flatMap(([part, texts, isMarkdown]) => {
      const hit = match(texts, kinds, query, isMarkdown);
      return hit ? [{...hit, id: entry.id, kinds, part, at: null, thread: entry.id}] : [];
    });
    return query ? found : found.slice(0, 1);
  });
}

// Reads the segments one after the other, with the next few already being unpacked by the browser.
async function runSearch() {
  search?.stop();
  const typed = tools.query.value.trim(), query = typed ? patterns(typed) : null;
  hits = [];
  current = -1;
  CSS.highlights?.clear();
  if (!query && !chosen.size) return closeSearch();
  const run = search = {stopped: false, stop() { this.stopped = true; }, query};
  document.body.classList.add("finding");
  tools.found.hidden = false;
  tools.cancel.hidden = tools.progress.hidden = false;
  tools.list.replaceChildren();
  tools.more.hidden = true;
  listed = 100;
  say("Searching…");
  const scripts = [...(await allSegments()).values()].flat();
  tools.progress.max = scripts.length;
  for (const [number, script] of scripts.entries()) {
    if (run.stopped) break;
    tools.progress.value = number;
    try {
      for await (const hit of hitsIn(script, query)) {
        if (run.stopped) break;
        hits.push(hit);
      }
    } catch {
      run.damaged = true;
    }
    // Another search may have begun meanwhile, and the list is its own now.
    if (run !== search) return;
    showHits();
  }
  if (!run.stopped) hits.push(...await agentHits(query));
  if (run !== search) return;
  showHits();
  tools.cancel.hidden = tools.progress.hidden = true;
  tellCount(run);
}

function tellCount(run) {
  const count = hits.length ? many(hits.length, "result") : "Nothing found";
  say(count + (run.stopped ? " so far; the search was stopped" : "") + (run.damaged ? "; a damaged part was left out" : ""));
  tools.steps.hidden = !hits.length;
}

function showHits(limit) {
  listed = limit ?? listed;
  const from = tools.list.childElementCount;
  tools.list.append(...hits.slice(from, listed).map((hit, number) => h("li", {}, hitLink(hit, from + number))));
  tools.more.hidden = hits.length <= listed;
  tools.more.textContent = `Show more, ${(hits.length - listed).toLocaleString("en")} left`;
}

function hitLink(hit, number) {
  const start = Math.max(0, hit.from - 50), end = hit.to + 130;
  const near = (from, to) => hit.text.slice(from, to).replace(/\s+/g, " ");
  const entry = hit.thread !== "main" && !hit.kinds.includes("agent") ? document.getElementById(hit.thread) : null;
  return h("a", {href: `#${encodeURIComponent(hit.id)}`, onclick: event => { event.preventDefault(); goTo(number); }},
    h("span", {class: "about"}, span(hit.kinds.includes("error") ? "tool bad" : "tool", hit.name ?? hit.kinds[0]), " ",
      entry ? entry.querySelector("strong").textContent + " " : "", hit.at ? time(hit.at) : null),
    h("bdi", {}, start ? "…" : "", near(start, hit.from), hit.to > hit.from ? h("mark", {}, near(hit.from, hit.to)) : null, near(hit.to, end), end < hit.text.length ? "…" : ""));
}

async function goTo(number) {
  if (!hits[number]) return;
  current = number;
  if (tools.list.childElementCount <= number) showHits(number + 100);
  tools.list.querySelector("[aria-current]")?.removeAttribute("aria-current");
  const link = tools.list.children[number].firstChild;
  link.setAttribute("aria-current", "true");
  if (narrow.matches) tools.found.hidden = true;
  else link.scrollIntoView({block: "nearest"});
  say(`Result ${number + 1} of ${hits.length.toLocaleString("en")}`);
  const hit = hits[number];
  history.pushState(null, "", `#${encodeURIComponent(hit.id)}`);
  await reveal(hit.id, {query: search.query, part: hit.part});
}

function closeSearch() {
  search?.stop();
  search = null;
  hits = [];
  tools.query.value = "";
  chosen.clear();
  tools.kinds.querySelectorAll("button").forEach(button => button.setAttribute("aria-pressed", "false"));
  document.body.classList.remove("finding");
  tools.found.hidden = tools.cancel.hidden = tools.progress.hidden = tools.steps.hidden = true;
  CSS.highlights?.clear();
  say("");
}

const say = text => { tools.said.textContent = text; };

// --- The bar ---

const narrow = matchMedia("(max-width: 68rem)");
const works = [];

function buildBar() {
  tools.query = h("input", {type: "search", placeholder: "Search this session", "aria-label": "Search this session", autocomplete: "off", spellcheck: "false"});
  tools.kinds = h("div", {class: "kinds", role: "group", "aria-label": "List only"}, span("label", "List"), Object.entries(KINDS).map(([kind, name]) =>
    h("button", {type: "button", "aria-pressed": "false", onclick: event => {
      chosen.has(kind) ? chosen.delete(kind) : chosen.add(kind);
      event.currentTarget.setAttribute("aria-pressed", chosen.has(kind));
      runSearch();
    }}, name)));
  tools.said = h("span", {role: "status"});
  tools.progress = h("progress", {hidden: true, "aria-label": "Search progress"});
  tools.cancel = h("button", {type: "button", hidden: true, onclick: () => search?.stop()}, "Stop");
  tools.steps = h("span", {class: "steps", hidden: true},
    h("button", {type: "button", "aria-label": "Previous result", onclick: () => goTo(current - 1)}, "↑"),
    h("button", {type: "button", "aria-label": "Next result", onclick: () => goTo(current + 1)}, "↓"),
    h("button", {type: "button", class: "list", onclick: () => { tools.found.hidden = !tools.found.hidden; }}, "Results"),
    h("button", {type: "button", onclick: closeSearch}, "Close"));
  tools.all = h("button", {type: "button", class: "all", onclick: () => isOpen ? closeAll() : openAll()}, OPEN_ALL);
  tools.list = h("ol");
  tools.found = document.getElementById("found");
  tools.more = h("button", {type: "button", class: "more", hidden: true, onclick: () => showHits(listed + 200)});
  tools.found.append(tools.list, tools.more);
  const bar = document.getElementById("tools");
  bar.append(h("form", {onsubmit: event => { event.preventDefault(); runSearch(); }}, tools.query, h("button", {}, "Search")), tools.kinds,
    h("div", {class: "answer"}, tools.progress, tools.said, tools.cancel, tools.steps), tools.all);
  bar.hidden = false;
  new ResizeObserver(() => document.documentElement.style.setProperty("--bar", `${barHeight()}px`)).observe(bar, {box: "border-box"});
}

const OPEN_ALL = "Open all steps and calls";
let isOpen = false;         // by the button for everything
// Runs of steps, and final replies that hold more than how they were made.
const runsIn = area => works.filter(one => one.closest(area) && (!one.matches(".about") || one.querySelector(".opener > span + span")));

// The conversation first and then the agents, each time the steps before their calls, as long as there is room.
async function openAll() {
  isOpen = true;
  tools.all.textContent = "Close all";
  const elements = document.getElementsByTagName("*"), most = elements.length + ROOM;
  let rested = performance.now();
  const open = async some => {
    for (const one of some) {
      if (!isOpen || elements.length > most) return;
      openAround(one);
      await folds.get(one).open();
      // Parts of a long run and calls that code made are there only now.
      await open(one.querySelectorAll(":scope > .inside > .part, :scope > .inside > .nested > .call"));
      if (performance.now() - rested < 100) continue;
      await new Promise(later => setTimeout(later));
      rested = performance.now();
    }
  };
  for (const area of ["#conversation", "#agents"]) {
    await open(runsIn(area));
    await open(document.querySelectorAll(`${area} .call`));
  }
  if (isOpen && elements.length > most) say("This is as much as the page can hold open; the rest opens one at a time.");
}

function closeAll() {
  isOpen = false;
  tools.all.textContent = OPEN_ALL;
  say("");
  for (const run of ["#conversation", "#agents"].flatMap(runsIn)) folds.get(run).close();
}

function keyboard() {
  const box = h("input", {type: "checkbox", checked: true});
  document.querySelector("nav").append(h("p", {class: "keys"}, h("label", {}, box, " Keys: "), h("kbd", {}, "/"), " search, ", h("kbd", {}, "j"), " ", h("kbd", {}, "k"),
    " next and previous prompt, ", h("kbd", {}, "Esc"), " close the search"));
  addEventListener("keydown", event => {
    if (event.key === "Escape" && search) return closeSearch();
    if (!box.checked || event.ctrlKey || event.metaKey || event.altKey || event.target.closest("input, textarea")) return;
    if (event.key === "/") {
      event.preventDefault();
      tools.query.focus();
    } else if (event.key === "j" || event.key === "k") nextPrompt(event.key === "j" ? 1 : -1);
  });
}

function nextPrompt(direction) {
  const prompts = [...document.querySelectorAll("#conversation > .prompt")], line = barHeight() + 14;
  const tops = prompts.map(prompt => prompt.getBoundingClientRect().top);
  const next = direction > 0 ? tops.findIndex(top => top > line) : tops.findLastIndex(top => top < line - 4);
  if (next < 0) return;
  prompts[next].focus({preventScroll: true});
  scrollTo(prompts[next]);
}

// --- Start ---

function start() {
  if (!globalThis.DecompressionStream || !Map.groupBy) {
    document.getElementById("found").replaceChildren("This browser is too old to open the steps on this page.");
    document.getElementById("found").hidden = false;
    return;
  }
  for (const at of document.querySelectorAll("time")) {
    // In a row of links the day is said once.
    const before = at.closest("td a")?.previousElementSibling?.firstChild;
    const isSameDay = before && new Date(before.dateTime).toDateString() === new Date(at.dateTime).toDateString();
    at.textContent = clock(at.dateTime, "full" in at.dataset ? "full" : isSameDay ? "minute" : "short");
    at.title = clock(at.dateTime, "full");
  }
  buildBar();
  keyboard();
  for (const text of document.querySelectorAll(".prose")) text.replaceChildren(prose(text.textContent));
  for (const text of document.querySelectorAll(".said > .text")) {
    if (text.offsetHeight < 420) continue;
    text.classList.add("tall");
    const more = h("button", {type: "button", class: "more", onclick: () => { text.classList.remove("tall"); more.remove(); }}, "Show all of this prompt");
    text.after(more);
  }
  for (const element of document.querySelectorAll(".work")) works.push(work(element));
  if (narrow.matches) document.querySelector("nav > details").open = false;
  document.querySelectorAll("#agents li[id]").forEach(entry => {
    theIndex().then(({about}) => {
      const card = entry.querySelector(".card"), said = about[entry.id] ?? {};
      card.querySelector(".notes").append(startedBy(said));
      (entry.querySelector(":scope > .work") ?? card).after(aboutAgent(entry.id, said));
    });
  });
  theIndex();
  const follow = () => location.hash.length > 1 && reveal(idIn(location.hash));
  addEventListener("hashchange", follow);
  // A link to where the address points already changes nothing, so no other event tells of it.
  addEventListener("click", event => {
    const link = event.target.closest("a");
    if (link?.hash && link.href === location.href && !event.defaultPrevented && !event.ctrlKey && !event.metaKey && !event.shiftKey) follow();
  });
  follow();
}

function startedBy(about) {
  const [call] = about.calls ?? [about.call];
  return span("started", call ? link(call, "where it was started") : "the call that started it was not found");
}

start();
})();
