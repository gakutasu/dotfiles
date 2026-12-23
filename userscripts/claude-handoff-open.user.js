// ==UserScript==
// @name         Claude handoff: open in VS Code
// @description  Moves handoff sessions (claude.ai/code/session_...) to VS Code, and shows the draft status (and a Claude button) on GitHub notifications, the assigned issues and PR/issue pages. Needs claude-handoff-open on this PC.
// @version      25
// @match        https://claude.ai/code/session_*
// @match        https://github.com/*
// @grant        GM_xmlhttpRequest
// @grant        window.close
// @connect      127.0.0.1
// @run-at       document-start
// @downloadURL  http://127.0.0.1:47613/claude-handoff-open.user.js
// @require      file:///home/gakutasu/dotfiles/userscripts/claude-handoff-open.js
// ==/UserScript==

// The code is in the @require file, which Tampermonkey reads from the disk, so an edit needs no update here.
// It needs "Allow access to file URLs" in chrome://extensions. Only a change to the header above is installed by hand.
