// Usage: node page.mjs <url> <out-dir> <jobs-json>   jobs: [{"width": 1280, "height": 900, "hash": "#2"}]
// Opens each job in headless Chrome, writes <out-dir>/<n>.png and prints the texts, controls and links as JSON.
import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync, existsSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { setTimeout as sleep } from "node:timers/promises";

const [url, out, jobsJson] = process.argv.slice(2);
const jobs = JSON.parse(jobsJson);

function collect() {
  document.querySelectorAll("details").forEach((d) => { d.open = true; });
  const cv = Object.assign(document.createElement("canvas"), { width: 1, height: 1 }).getContext("2d", { willReadFrequently: true });
  const rgba = (c) => { cv.clearRect(0, 0, 1, 1); cv.fillStyle = c; cv.fillRect(0, 0, 1, 1); return [...cv.getImageData(0, 0, 1, 1).data]; };
  const shown = (e) => e.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  const box = (r) => ({ x: r.left + scrollX, y: r.top + scrollY, w: r.width, h: r.height });
  const texts = [], walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    const n = walk.currentNode, e = n.parentElement, text = n.textContent.trim();
    if (!text || e.closest("script,style,noscript,template,title,desc") || !shown(e)) continue;
    const range = document.createRange(); range.selectNodeContents(n);
    const r = [...range.getClientRects()].find((q) => q.width > 1 && q.height > 1);
    if (!r) continue;
    const s = getComputedStyle(e), svg = e.closest("svg") && e.getScreenCTM?.();
    const scale = svg ? Math.hypot(svg.b, svg.d) : e.offsetHeight ? e.getBoundingClientRect().height / e.offsetHeight : 1;
    let alpha = 1; for (let p = e; p; p = p.parentElement) alpha *= +getComputedStyle(p).opacity;
    const c = rgba(svg ? s.fill : s.color);
    texts.push({ text: text.slice(0, 40), ...box(r), size: parseFloat(s.fontSize) * (Math.abs(scale - 1) < .03 ? 1 : scale), bold: +s.fontWeight >= 700, color: c.slice(0, 3), alpha: alpha * c[3] / 255, ruby: !!e.closest("rt") });
  }
  const controls = [...document.querySelectorAll('button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=tab],[role=switch]')].filter(shown).map((e) => {
    const rs = [e, ...(e.labels ?? [])].map((q) => q.getBoundingClientRect()).filter((r) => r.width);
    const w = Math.max(...rs.map((r) => r.width)), h = Math.max(...rs.map((r) => r.height));
    return { text: (e.getAttribute("aria-label") || e.innerText || e.labels?.[0]?.innerText || e.type || e.tagName).trim().slice(0, 40), w, h };
  });
  return { viewport: !!document.querySelector("meta[name=viewport]"), texts, controls, links: [...new Set([...document.querySelectorAll("a[href]")].map((a) => a.href))], scrollWidth: document.documentElement.scrollWidth, scrollHeight: document.documentElement.scrollHeight };
}

const profile = mkdtempSync(path.join(tmpdir(), "doc-style-"));
const chrome = spawn("google-chrome", ["--headless=new", "--use-angle=gl-egl", "--hide-scrollbars", "--no-first-run", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "about:blank"], { stdio: "ignore" });
const exited = new Promise((ok) => chrome.once("exit", ok));
try {
  const portFile = path.join(profile, "DevToolsActivePort");
  for (let i = 0; !existsSync(portFile) || !readFileSync(portFile, "utf8").includes("\n"); i++) { if (i > 150) throw new Error("Chrome did not start"); await sleep(100); }
  const port = readFileSync(portFile, "utf8").split("\n")[0];
  const target = (await (await fetch(`http://127.0.0.1:${port}/json`)).json()).find((t) => t.type === "page");
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((ok, ng) => { ws.onopen = ok; ws.onerror = ng; });
  let id = 0; const waiting = new Map(), errors = [];
  ws.onmessage = ({ data }) => {
    const m = JSON.parse(data);
    if (m.id) { const [ok, ng] = waiting.get(m.id); waiting.delete(m.id); m.error ? ng(new Error(m.error.message)) : ok(m.result); }
    else if (m.method === "Runtime.exceptionThrown") errors.push(m.params.exceptionDetails.exception?.description ?? m.params.exceptionDetails.text);
    else if (m.method === "Log.entryAdded" && m.params.entry.level === "error" && !/favicon\.ico/.test(m.params.entry.url ?? "")) errors.push(`${m.params.entry.text} ${m.params.entry.url ?? ""}`);
  };
  const send = (method, params = {}) => new Promise((ok, ng) => { waiting.set(++id, [ok, ng]); ws.send(JSON.stringify({ id, method, params })); });
  const run = async (expression) => {
    const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description ?? r.exceptionDetails.text);
    return r.result.value;
  };
  await send("Page.enable"); await send("Runtime.enable"); await send("Log.enable");
  // The finished state, not a frame in the middle of an animation
  await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "reduce" }] });
  const pages = [];
  for (const [n, job] of jobs.entries()) {
    const metrics = { width: job.width, height: job.height, deviceScaleFactor: 1, mobile: job.width < 600 };
    await send("Emulation.setDeviceMetricsOverride", metrics);
    // A new document each time, because a change of the hash alone does not load the page
    await send("Page.navigate", { url: "about:blank" });
    const nav = await send("Page.navigate", { url: url + (job.hash ?? "") });
    if (nav.errorText) throw new Error(`${url}: ${nav.errorText}`);
    await run(`new Promise((ok) => { const t = setInterval(() => { if (location.href !== "about:blank" && document.readyState === "complete") { clearInterval(t); document.fonts.ready.then(() => setTimeout(ok, 700)); } }, 50); })`);
    await run(`(async () => { for (let i = 0; i < 6; i++) { for (const a of document.getAnimations()) { try { a.finish(); } catch { /* an endless one */ } } await new Promise((ok) => setTimeout(ok, 150)); } })()`);
    const page = await run(`(${collect})()`);
    const height = job.fixed ? job.height : Math.min(Math.max(page.scrollHeight, job.height), 16000);
    const shot = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true, clip: { x: 0, y: 0, width: job.width, height, scale: 1 } });
    writeFileSync(path.join(out, `${n}.png`), Buffer.from(shot.data, "base64"));
    pages.push({ ...page, width: job.width, height, cut: !job.fixed && page.scrollHeight > 16000 });
  }
  process.stdout.write(JSON.stringify({ pages, errors: [...new Set(errors)] }));
  ws.close();
} finally {
  chrome.kill(); await exited;
  rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
}
