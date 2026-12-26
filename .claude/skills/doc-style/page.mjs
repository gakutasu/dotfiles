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
  const seen = { iframe: 0, canvas: 0, "Shadow DOM": 0, "入力欄の中の文字": 0, "CSS で足した文字": 0 };
  for (const e of document.querySelectorAll("*")) {
    if (!e.checkVisibility()) continue;
    if (e.matches("iframe,canvas")) seen[e.localName]++;
    if (e.shadowRoot) seen["Shadow DOM"]++;
    if (e.matches("input:not([type=hidden],[type=checkbox],[type=radio],[type=range],[type=color]),textarea") && (e.value || e.placeholder)) seen["入力欄の中の文字"]++;
    if (["::before", "::after"].some((p) => /["'].*[\p{L}\p{N}].*["']/u.test(getComputedStyle(e, p).content))) seen["CSS で足した文字"]++;
  }
  const rgba = (c) => { cv.clearRect(0, 0, 1, 1); cv.fillStyle = "#0000"; cv.fillStyle = c; cv.fillRect(0, 0, 1, 1); return [...cv.getImageData(0, 0, 1, 1).data]; };
  const shown = (e) => e.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  const box = (r) => [r.left + scrollX, r.top + scrollY, r.width, r.height];
  const texts = [], owners = [], walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    const n = walk.currentNode, e = n.parentElement, text = n.textContent.trim();
    if (!text || e.closest("script,style,noscript,template,title,desc") || !shown(e)) continue;
    const range = document.createRange(); range.selectNodeContents(n);
    const boxes = [...range.getClientRects()].filter((q) => q.width > 1 && q.height > 1).map(box);
    if (!boxes.length) continue;
    const s = getComputedStyle(e), svg = e.closest("svg") && e.getScreenCTM?.();
    let alpha = svg ? +s.fillOpacity : 1, scale = svg ? Math.hypot(svg.c, svg.d) : e.currentCSSZoom ?? 1, gradient = false, hidden = false;
    for (let p = e; p; p = p.parentElement) {
      const q = getComputedStyle(p), m = new DOMMatrix(q.transform);
      alpha *= +q.opacity;
      if (!svg) scale *= Math.hypot(m.m21, m.m22, m.m23) * (q.scale === "none" ? 1 : +q.scale.split(" ").at(-1));
      gradient ||= q.backgroundClip === "text";
      // The usual way to leave a text to screen readers only
      hidden ||= q.overflow !== "visible" && p.offsetWidth <= 1 && p.offsetHeight <= 1;
    }
    if (hidden) continue;
    gradient ||= !!svg && s.fill.startsWith("url(");
    owners.push(e);
    const c = rgba(svg ? s.fill : s.webkitTextFillColor);
    texts.push({ text: text.slice(0, 40), boxes, size: parseFloat(s.fontSize) * (Math.abs(scale - 1) < .03 ? 1 : scale), bold: +s.fontWeight >= 700, color: c.slice(0, 3), alpha: alpha * c[3] / 255, gradient, svg: !!svg, off: !!e.closest(":disabled,[aria-disabled=true]"), ruby: !!e.closest("rt") });
  }
  const inline = (e) => getComputedStyle(e).display === "inline";
  const inSentence = (e) => {
    if (!e.matches("a,[role=link]") || !inline(e)) return false;
    let block = e.parentElement; while (inline(block)) block = block.parentElement;
    const rest = block.cloneNode(true); rest.querySelectorAll("a,[role=link],script,style").forEach((q) => q.remove());
    return /[\p{L}\p{N}]/u.test(rest.textContent);
  };
  const pressed = (e) => {
    const { width: w, height: h } = e.getBoundingClientRect();
    // The line of a link keeps its neighbours away, even where the link itself is lower
    return { w, h: e.matches("a") && inline(e) ? Math.max(h, parseFloat(getComputedStyle(e).lineHeight) || 0) : h };
  };
  const controls = [...document.querySelectorAll('button,input:not([type=hidden]),select,textarea,summary,a[href],[role=button],[role=link],[role=tab],[role=switch]')].filter((e) => shown(e) && !e.matches(":disabled") && !inSentence(e)).map((e) => {
    // The largest of the places that can be pressed: the control or one of its labels
    const [r] = [e, ...(e.labels ?? [])].map(pressed).filter((q) => q.w).sort((a, b) => Math.min(b.w, b.h) - Math.min(a.w, a.h));
    const { w, h } = r ?? {};
    return r && { text: (e.getAttribute("aria-label") || e.innerText || e.labels?.[0]?.innerText || e.type || e.tagName).trim().slice(0, 40), w, h };
  }).filter(Boolean);
  // What lies on top of a text or a picture. The page has to fit in the window, as a slide does
  const all = document.head.appendChild(document.createElement("style"));
  all.textContent = "*{pointer-events:auto!important}";
  // 2: hides what is below, 1: may be clear in places, 0: does not hide it
  const cover = (e) => {
    if (e.closest("text")) return 0;
    const q = getComputedStyle(e), svg = e.closest("svg") && e.localName !== "svg", own = svg ? q.fill : q.backgroundColor;
    let alpha = e.matches("img,video,canvas,image") || own.startsWith("url(") ? 1 : rgba(own)[3] / 255 * (svg ? +q.fillOpacity : 1);
    for (let p = e; p; p = p.parentElement) alpha *= +getComputedStyle(p).opacity;
    if (alpha <= .5) return 0;
    return e.matches("canvas,image") || e.matches("img") && !/^data:image\/jpeg|\.jpe?g$/i.test(e.src) ? 1 : 2;
  };
  const above = (e, x, y, inside) => {
    for (const top of document.elementsFromPoint(x, y)) {
      if (top === e || top.contains(e) || inside && e.contains(top)) return null;
      if (cover(top)) return top;
    }
    return null;
  };
  const name = (e) => (e.getAttribute("aria-label") || e.getAttribute("alt") || e.textContent).replace(/\s+/g, " ").trim().slice(0, 24) || e.localName;
  const covered = [];
  // The ink of a line is lower than its box, which reaches into the next line
  const ink = (t) => t.boxes.map(([x, y, w, h]) => { const H = Math.min(h, .8 * t.size); return [x - scrollX, y - scrollY + (h - H) / 2, w, H]; });
  texts.forEach((t, i) => {
    if (t.ruby) return;
    for (const [x, y, w, h] of ink(t)) for (let at = Math.min(w, t.size) / 2; at < w; at += t.size) for (const fy of [.15, .5, .85]) {
      const top = above(owners[i], x + at, y + h * fy);
      if (top) return covered.push({ kind: cover(top) === 2 ? "text" : "maybe", text: t.text.slice(0, 24), by: name(top) });
    }
  });
  for (const e of document.querySelectorAll("img,video,canvas,svg")) {
    if (!shown(e) || e.closest("svg") !== e && e.closest("svg")) continue;
    const r = e.getBoundingClientRect();
    search: for (const fy of [.03, .25, .5, .75, .97]) for (const fx of [.03, .25, .5, .75, .97]) {
      const top = above(e, r.left + r.width * fx, r.top + r.height * fy, true);
      if (top) { covered.push({ kind: "picture", text: name(e), by: name(top) }); break search; }
    }
  }
  // Two texts on one place, with nothing filled between them. The same text twice is an outline
  const lines = texts.filter((t) => !t.ruby).map((t) => ({ text: t.text.slice(0, 24), ink: ink(t) }));
  lines.forEach((a, i) => lines.slice(i + 1).forEach((b) => {
    if (a.text !== b.text && a.ink.some(([x, y, w, h]) => b.ink.some(([X, Y, W, H]) => Math.min(x + w, X + W) - Math.max(x, X) > 4 && Math.min(y + h, Y + H) - Math.max(y, Y) > .3 * Math.min(h, H)))) covered.push({ kind: "texts", text: a.text, by: b.text });
  }));
  all.remove();
  // As written too, because the browser turns a relative link into one to this computer
  const links = [...document.querySelectorAll("a")].map((a) => a.getAttribute("href") ?? a.getAttribute("xlink:href")).filter(Boolean)
    .map((href) => [href, URL.canParse(href, document.baseURI) ? new URL(href, document.baseURI).href : null]);
  return { viewport: !!document.querySelector("meta[name=viewport]"), texts, controls, links, covered, seen: Object.entries(seen).filter(([, n]) => n), scrollWidth: document.documentElement.scrollWidth, scrollHeight: document.documentElement.scrollHeight };
}

process.stdout.on("error", () => {});
const profile = mkdtempSync(path.join(tmpdir(), "doc-style-"));
// In a Wayland session, headless Chrome finds no EGL config and WebGL is off
const { WAYLAND_DISPLAY, EGL_PLATFORM, ...env } = process.env;
const chrome = spawn("google-chrome", ["--headless=new", "--use-angle=gl-egl", "--hide-scrollbars", "--no-first-run", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "about:blank"], { stdio: "ignore", env });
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
    else if (m.method === "Page.javascriptDialogOpening") send("Page.handleJavaScriptDialog", { accept: true }).catch(() => {});
    else if (m.method === "Runtime.exceptionThrown") errors.push(m.params.exceptionDetails.exception?.description ?? m.params.exceptionDetails.text);
    else if (m.method === "Log.entryAdded" && m.params.entry.level === "error" && !/favicon\.ico/.test(m.params.entry.url ?? "")) errors.push(`${m.params.entry.text} ${m.params.entry.url ?? ""}`);
  };
  ws.onclose = () => { for (const [, ng] of waiting.values()) ng(new Error("Chrome closed the connection")); };
  const send = (method, params = {}) => new Promise((ok, ng) => {
    const n = ++id, timer = setTimeout(() => ng(new Error(`no answer in 30 s: ${method}`)), 30000);
    waiting.set(n, [(v) => { clearTimeout(timer); ok(v); }, (e) => { clearTimeout(timer); ng(e); }]);
    ws.send(JSON.stringify({ id: n, method, params }));
  });
  const run = async (expression) => {
    const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description ?? r.exceptionDetails.text);
    return r.result.value;
  };
  await send("Page.enable"); await send("Runtime.enable"); await send("Log.enable");
  // The finished state, not a frame in the middle of an animation
  const media = (dark) => send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "reduce" }, { name: "prefers-color-scheme", value: dark ? "dark" : "light" }] });
  const pages = [];
  for (const [n, job] of jobs.entries()) {
    const metrics = { width: job.width, height: job.height, deviceScaleFactor: 1, mobile: job.width < 600 };
    await send("Emulation.setDeviceMetricsOverride", metrics);
    await media(job.dark);
    // A new document each time, because a change of the hash alone does not load the page
    await send("Page.navigate", { url: "about:blank" });
    const nav = await send("Page.navigate", { url: url + (job.hash ?? "") });
    if (nav.errorText) throw new Error(`${url}: ${nav.errorText}`);
    await run(`new Promise((ok) => { const t = setInterval(() => { if (location.href !== "about:blank" && document.readyState === "complete") { clearInterval(t); document.fonts.ready.then(() => setTimeout(ok, 700)); } }, 50); })`);
    // Some texts appear only when they are scrolled to
    if (!job.fixed) await run(`(async () => { const h = Math.max(innerHeight / 2, document.documentElement.scrollHeight / 60); for (let y = 0; y < document.documentElement.scrollHeight; y += h) { scrollTo({ top: y, behavior: "instant" }); await new Promise((ok) => setTimeout(ok, 40)); } scrollTo({ top: 0, behavior: "instant" }); })()`);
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
  chrome.kill(); const force = setTimeout(() => chrome.kill("SIGKILL"), 5000); await exited; clearTimeout(force);
  rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
}
