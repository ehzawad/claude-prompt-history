// Drives a headless Chrome with a throwaway profile: node drive.mjs CHROME < steps.json
//
// Steps, done in order: {"view": {width, height, dark, scripts, touch, print}}, {"open": url}, {"run": expression, "within": ms},
// {"until": expression, "within": ms}, {"press": key}, {"type": text}, {"click": selector}, {"shot": file, "full": bool},
// {"heap": true}. Prints {"results": [one for each step], "log": [console messages, errors and refused loads]}.
import {spawn} from "node:child_process";
import {mkdtempSync, readFileSync, rmSync, writeFileSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";

const steps = JSON.parse(readFileSync(0, "utf8"));
const profile = mkdtempSync(join(tmpdir(), "chronicle-chrome-"));
const chrome = spawn(process.argv[2], [
  "--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "--no-first-run", "--no-default-browser-check",
  "--disable-extensions", "--disable-background-networking", "--disable-component-update", "--disable-sync",
  "--use-mock-keychain", "--password-store=basic", "--mute-audio", ...(process.env.CI ? ["--no-sandbox"] : []), "about:blank",
], {stdio: ["ignore", "ignore", "pipe"]});

// Whoever started this may give up first, and Chrome must not outlive it.
setTimeout(() => {
  console.error("the steps took more than 100 seconds");
  stop(1);
}, 100000);

// Chrome's helpers may still write there for a moment after it has ended.
async function removeProfile() {
  for (let i = 0; i < 50; i++) {
    try {
      return rmSync(profile, {recursive: true, force: true});
    } catch {
      await new Promise(done => setTimeout(done, 100));
    }
  }
}

function stop(code) {
  chrome.once("exit", async () => {
    await removeProfile();
    process.exit(code);
  });
  chrome.kill();
}

const address = await new Promise((found, failed) => {
  let said = "";
  chrome.stderr.on("data", data => {
    said += data;
    const match = /ws:\/\/\S+/.exec(said);
    if (match) found(match[0]);
  });
  chrome.once("exit", () => failed(new Error(`Chrome ended: ${said}`)));
});
const pages = await (await fetch(`http://${new URL(address).host}/json`)).json();
const socket = new WebSocket(pages.find(page => page.type === "page").webSocketDebuggerUrl);
await new Promise(opened => { socket.onopen = opened; });

const waiting = new Map(), log = [];
let last = 0;
socket.onmessage = ({data}) => {
  const {id, result, error, method, params} = JSON.parse(data);
  if (id) {
    const {done, failed} = waiting.get(id);
    waiting.delete(id);
    if (error) failed(new Error(error.message)); else done(result);
  } else if (method === "Runtime.exceptionThrown") {
    log.push(`exception: ${params.exceptionDetails.exception?.description ?? params.exceptionDetails.text}`);
  } else if (method === "Runtime.consoleAPICalled") {
    log.push(`console.${params.type}: ${params.args.map(value => value.value ?? value.description).join(" ")}`);
  } else if (method === "Log.entryAdded") {
    log.push(`${params.entry.source}: ${params.entry.text} ${params.entry.url ?? ""}`);
  } else if (method === "Page.javascriptDialogOpening") {
    log.push(`dialog: ${params.message}`);
    send("Page.handleJavaScriptDialog", {accept: true});
  }
};

function send(method, params = {}) {
  return new Promise((done, failed) => {
    waiting.set(++last, {done, failed});
    socket.send(JSON.stringify({id: last, method, params}));
  });
}

async function run(expression) {
  const {result, exceptionDetails} = await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true, userGesture: true});
  if (exceptionDetails) throw new Error(`${expression}: ${exceptionDetails.exception?.description ?? exceptionDetails.text}`);
  return result.value;
}

async function until(expression, within = 10000) {
  const start = performance.now();
  for (;;) {
    const value = await run(expression);
    if (value) return {value, ms: Math.round(performance.now() - start)};
    if (performance.now() - start > within) throw new Error(`not true within ${within} ms: ${expression}`);
    await new Promise(later => setTimeout(later, 15));
  }
}

const KEYS = {Enter: ["Enter", 13, "\r"], Escape: ["Escape", 27], Tab: ["Tab", 9], " ": ["Space", 32, " "]};

const actions = {
  async view({width = 1280, height = 900, dark = false, scripts = true, touch = false, print = false}) {
    await send("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor: 1, mobile: touch});
    await send("Emulation.setTouchEmulationEnabled", {enabled: touch});
    await send("Emulation.setEmulatedMedia", {media: print ? "print" : "", features: [{name: "prefers-color-scheme", value: dark ? "dark" : "light"}]});
    await send("Emulation.setScriptExecutionDisabled", {value: !scripts});
  },
  async open(url) {
    const start = performance.now();
    await send("Page.navigate", {url: "about:blank"});
    await send("Page.navigate", {url});
    await until(`location.href.startsWith("file:") && document.readyState === "complete"`, 60000);
    return Math.round(performance.now() - start);
  },
  run, until: (expression, step) => until(expression, step.within),
  async press(key) {
    const [code, number, text] = KEYS[key] ?? [`Key${key.toUpperCase()}`, key.toUpperCase().charCodeAt(0), key];
    await send("Input.dispatchKeyEvent", {type: "keyDown", key, code, windowsVirtualKeyCode: number, ...(text ? {text} : {})});
    await send("Input.dispatchKeyEvent", {type: "keyUp", key, code, windowsVirtualKeyCode: number});
  },
  type: text => send("Input.insertText", {text}),
  async click(selector) {
    // Something that is still moving into its place would be missed, so it has to stand still for three frames.
    const point = await run(`(async () => { const one = document.querySelector(${JSON.stringify(selector)});
      one.scrollIntoView({block: "center"});
      for (let still = 0, last = "", box; ;) {
        box = one.getBoundingClientRect();
        still = JSON.stringify(box) === last ? still + 1 : 0;
        if (still === 3) return {x: box.x + Math.min(box.width / 2, 40), y: box.y + box.height / 2};
        last = JSON.stringify(box);
        await new Promise(requestAnimationFrame);
      } })()`);
    for (const type of ["mousePressed", "mouseReleased"]) {
      await send("Input.dispatchMouseEvent", {type, ...point, button: "left", clickCount: 1});
    }
  },
  async shot(file, {full = false}) {
    const {cssContentSize} = await send("Page.getLayoutMetrics");
    const clip = full ? {x: 0, y: 0, width: cssContentSize.width, height: Math.min(cssContentSize.height, 12000), scale: 1} : undefined;
    const {data} = await send("Page.captureScreenshot", {format: "png", captureBeyondViewport: full, ...(clip ? {clip} : {})});
    writeFileSync(file, Buffer.from(data, "base64"));
  },
  heap: async () => (await send("Runtime.getHeapUsage")).usedSize,
};

let code = 0;
const results = [];
try {
  for (const domain of ["Runtime", "Log", "Page"]) await send(`${domain}.enable`);
  for (const step of steps) {
    const [name] = Object.keys(step);
    results.push(await actions[name](step[name], step) ?? null);
  }
} catch (error) {
  console.error(String(error.stack ?? error), "\nlog:", log.join("\n"));
  code = 1;
}
if (!code) process.stdout.write(JSON.stringify({results, log}));
stop(code);
