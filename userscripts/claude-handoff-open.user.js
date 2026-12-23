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
  const again = () => setTimeout(restart, 5000);
  // eval is not allowed on these pages; GM_addElement is Tampermonkey's way around that. The script takes
  // what it needs from a name nobody else knows, and removes it.
  const run = (code) => {
    const name = `_${crypto.randomUUID().replaceAll('-', '')}`;
    const give = { GM_xmlhttpRequest, restart, close: () => window.close() };
    Object.defineProperty(unsafeWindow, name, {
      configurable: true,
      get: () => { delete unsafeWindow[name]; return give; },
    });
    const textContent = `(({ GM_xmlhttpRequest, restart, close }) => {\n${code}\n})(window.${name});`;
    GM_addElement(document.head || document.documentElement, 'script', { textContent }).remove();
    if (name in unsafeWindow) console.error('claude-handoff: the page did not run the script');
  };
  function restart() {
    GM_xmlhttpRequest({
      method: 'GET',
      url: 'http://127.0.0.1:47613/claude-handoff-open.js',
      headers: { 'X-Claude-Handoff': '1' },
      timeout: 4500,
      onload: (res) => (res.status === 200 ? run(res.responseText) : again()),
      onerror: again,
      ontimeout: again,
    });
  }
  restart();
})();
