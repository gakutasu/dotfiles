// ==UserScript==
// @name         Claude handoff: open in VS Code
// @description  Moves handoff sessions (claude.ai/code/session_...) to VS Code, and shows the draft status (and a Claude button) on GitHub notifications, the assigned issues and PR/issue pages. Needs claude-handoff-open on this PC.
// @version      26.@@EDITED@@
// @match        https://claude.ai/code/session_*
// @match        https://github.com/*
// @grant        GM_xmlhttpRequest
// @grant        window.close
// @connect      127.0.0.1
// @run-at       document-start
// @grant        GM_addElement
// @grant        unsafeWindow
// @downloadURL  http://127.0.0.1:47613/claude-handoff-open.user.js
// ==/UserScript==

// Runs claude-handoff-open.js as the daemon has it now, so an edit there needs no update in Tampermonkey.
// The daemon fills in the version for a change to this file.
(() => {
  const BASE = 'http://127.0.0.1:47613/';
  // Taken before the page can replace them.
  const { defineProperty } = Object;
  const uuid = crypto.randomUUID.bind(crypto);
  // The page's world is not trusted with more than the daemon.
  const request = (o) => (String(o.url).startsWith(BASE) ? GM_xmlhttpRequest(o) : undefined);

  const again = () => {
    // On claude.ai it moves the session and closes the tab: not once the user is at work in it.
    if (location.hostname === 'claude.ai' && performance.now() > 15000) return;
    setTimeout(restart, 5000);
  };
  // eval is not allowed on these pages; GM_addElement is Tampermonkey's way around that. The script takes
  // what it needs from a name nobody else knows, which is gone afterwards.
  const run = (code) => {
    const name = `_${uuid().replaceAll('-', '')}`;
    let ran = false;
    const give = { GM_xmlhttpRequest: request, restart, close: () => window.close(), done: () => { ran = true; } };
    defineProperty(unsafeWindow, name, { configurable: true, value: give });
    const textContent = `(({ GM_xmlhttpRequest, restart, close, done }) => {\n${code}\ndone();\n})(window.${name});`;
    try {
      GM_addElement(document.head || document.documentElement, 'script', { textContent }).remove();
    } finally {
      delete unsafeWindow[name];
      // Broken, as in the middle of an edit: the next one may be whole.
      if (!ran) again();
    }
  };
  function restart() {
    GM_xmlhttpRequest({
      method: 'GET',
      url: `${BASE}claude-handoff-open.js`,
      headers: { 'X-Claude-Handoff': '1' },
      timeout: 4500,
      onload: (res) => (res.status === 200 ? run(res.responseText) : again()),
      onerror: again,
      ontimeout: again,
    });
  }
  restart();
})();
