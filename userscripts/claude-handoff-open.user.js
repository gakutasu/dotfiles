// ==UserScript==
// @name         Claude handoff: open in VS Code
// @description  Moves handoff sessions (claude.ai/code/session_...) to VS Code, and shows the draft status (and a Claude button) on GitHub notifications and PR/issue pages. Needs claude-handoff-open on this PC.
// @version      3
// @match        https://claude.ai/code/session_*
// @match        https://github.com/*
// @grant        GM_xmlhttpRequest
// @connect      127.0.0.1
// @run-at       document-start
// @downloadURL  http://127.0.0.1:47613/claude-handoff-open.user.js
// ==/UserScript==

(() => {
  const base = 'http://127.0.0.1:47613';
  const get = (path, onload) =>
    GM_xmlhttpRequest({ method: 'GET', url: base + path, timeout: 1500, onload });

  if (location.hostname === 'claude.ai') {
    const id = location.pathname.match(/session_[A-Za-z0-9]+/)?.[0];
    if (id) get(`/has?id=${id}`, (res) => {
      if (res.status === 200) location.href = `${base}/open?id=${id}`;
    });
    return;
  }

  const ref = (href) => {
    const m = href.match(/^https:\/\/github\.com\/([\w.-]+\/[\w.-]+)\/(?:pull|issues)\/(\d+)/);
    return m && `${m[1]}#${m[2]}`.toLowerCase();
  };
  const LABELS = {
    ready: ['✅ 下書き済み ▶ Claude', '#1a7f37'],
    working: ['⏳ 作業中', '#9a6700'],
    draft: ['📝 下書きあり', '#0969da'],
    queued: ['🕒 未着手', '#6e7781'],
    skip: ['💤 対応不要', '#8c959f'],
  };
  let status = { targets: {}, notifs: {} };

  const badge = (s) => {
    const [text, color] = LABELS[s.state] || [s.state, '#6e7781'];
    const el = document.createElement(s.url ? 'a' : 'span');
    el.className = 'claude-handoff-btn';
    el.textContent = text;
    el.title = s.name || s.note || '';
    Object.assign(el.style, {
      marginLeft: '8px', padding: '0 6px', border: `1px solid ${color}`, borderRadius: '2em',
      color, fontSize: '12px', lineHeight: '20px', whiteSpace: 'nowrap', textDecoration: 'none',
    });
    if (s.url) {
      el.href = s.url;
      el.target = '_blank';
    }
    el.addEventListener('click', (e) => e.stopPropagation());
    return el;
  };

  const decorate = () => {
    // Notification rows.
    for (const row of document.querySelectorAll('li.notifications-list-item')) {
      if (row.querySelector('.claude-handoff-btn')) continue;
      const link = row.querySelector('a.notification-list-item-link, a[href*="/pull/"], a[href*="/issues/"]');
      if (!link) continue;
      const id = row.dataset.notificationId || row.querySelector('[data-notification-id]')?.dataset.notificationId;
      const s = status.targets[ref(link.href)] || (id && status.notifs[id]);
      if (s) link.parentElement.appendChild(badge(s));
    }
    // PR or issue page title.
    const s = status.targets[ref(location.href)];
    const title = document.querySelector('.gh-header-title, [data-component="TitleArea"] h1, bdi.markdown-title');
    if (s && title && !document.querySelector('.claude-handoff-btn[data-page]')) {
      const b = badge(s);
      b.dataset.page = '1';
      title.parentElement.appendChild(b);
    }
  };

  const load = () => get('/status', (res) => {
    if (res.status !== 200) return;
    status = JSON.parse(res.responseText);
    document.querySelectorAll('.claude-handoff-btn').forEach((el) => el.remove());
    decorate();
  });

  load();
  setInterval(load, 60000);
  document.addEventListener('turbo:load', load);
  new MutationObserver(decorate).observe(document, { childList: true, subtree: true });
})();
