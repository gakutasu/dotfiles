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
// @downloadURL  http://127.0.0.1:47613/claude-handoff-open.user.js
// ==/UserScript==

// The daemon fills in the version and appends claude-handoff-open.js, so an edit there is an update for Tampermonkey.
