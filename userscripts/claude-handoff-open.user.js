// ==UserScript==
// @name         Claude handoff: open in VS Code
// @description  Moves handoff sessions (claude.ai/code/session_...) to VS Code, and shows the draft status (and a Claude button) on GitHub notifications and PR/issue pages. Needs claude-handoff-open on this PC.
// @version      5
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
    ready: ['下書き済み', 'success'],
    working: ['作業中', 'attention'],
    draft: ['下書きあり', 'accent'],
    queued: ['未着手', 'neutral'],
    skip: ['対応不要', 'muted'],
  };
  const CSS = `
    .chb { display:inline-flex; align-items:center; gap:5px; height:20px; margin-left:8px;
      padding:0 8px; border:1px solid var(--chb-border); border-radius:2em;
      background:var(--chb-bg); color:var(--chb-fg); font-size:12px; font-weight:500;
      line-height:18px; white-space:nowrap; vertical-align:middle; text-decoration:none !important; }
    .chb::before { content:''; width:6px; height:6px; border-radius:50%; background:currentColor; }
    a.chb { cursor:pointer; transition:filter .12s, box-shadow .12s; }
    a.chb:hover { filter:brightness(1.08); box-shadow:0 0 0 2px var(--chb-border); }
    .chb .chb-open { margin-left:2px; padding-left:6px; border-left:1px solid var(--chb-border); opacity:.85; }
    .chb-success { --chb-fg:var(--fgColor-success,#1a7f37); --chb-bg:var(--bgColor-success-muted,#dafbe1);
      --chb-border:var(--borderColor-success-muted,rgba(74,194,107,.4)); }
    .chb-attention { --chb-fg:var(--fgColor-attention,#9a6700); --chb-bg:var(--bgColor-attention-muted,#fff8c5);
      --chb-border:var(--borderColor-attention-muted,rgba(212,167,44,.4)); }
    .chb-attention::before { animation:chb-pulse 1.4s ease-in-out infinite; }
    .chb-accent { --chb-fg:var(--fgColor-accent,#0969da); --chb-bg:var(--bgColor-accent-muted,#ddf4ff);
      --chb-border:var(--borderColor-accent-muted,rgba(84,174,255,.4)); }
    .chb-neutral { --chb-fg:var(--fgColor-muted,#59636e); --chb-bg:var(--bgColor-neutral-muted,rgba(175,184,193,.2));
      --chb-border:var(--borderColor-default,#d1d9e0); }
    .chb-muted { --chb-fg:var(--fgColor-muted,#59636e); --chb-bg:transparent;
      --chb-border:var(--borderColor-muted,#d1d9e0b3); border-style:dashed; opacity:.75; }
    @keyframes chb-pulse { 50% { opacity:.25; } }
  `;
  let status = { targets: {}, notifs: {} };

  const style = () => {
    if (document.getElementById('chb-style') || !document.head) return;
    const el = document.createElement('style');
    el.id = 'chb-style';
    el.textContent = CSS;
    document.head.appendChild(el);
  };

  const badge = (s) => {
    const [text, tone] = LABELS[s.state] || [s.state, 'neutral'];
    const el = document.createElement(s.url || s.start ? 'a' : 'span');
    el.className = `chb chb-${tone} claude-handoff-btn`;
    el.textContent = text;
    el.title = s.name || s.note || '';
    const url = s.url || (s.start && `${base}/start?github=${encodeURIComponent(s.target)}`);
    if (url) {
      const open = document.createElement('span');
      open.className = 'chb-open';
      open.textContent = '開く ↗';
      el.appendChild(open);
      el.href = url;
      el.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        window.open(url, '_blank');
      });
    }
    return el;
  };

  // The "owner/repo #123" line of a notification row.
  const repoLine = (row) => [...row.querySelectorAll('p, span, div')].reverse()
    .find((el) => el.children.length <= 1 && /^\s*[\w.-]+\/[\w.-]+\s+#\d+\s*$/.test(el.textContent));

  const decorate = () => {
    style();
    // Notification rows.
    for (const row of document.querySelectorAll('li.notifications-list-item')) {
      if (row.querySelector('.claude-handoff-btn')) continue;
      const link = row.querySelector('a.notification-list-item-link, a[href*="/pull/"], a[href*="/issues/"]');
      if (!link) continue;
      const id = row.dataset.notificationId || row.querySelector('[data-notification-id]')?.dataset.notificationId;
      const s = status.targets[ref(link.href)] || (id && status.notifs[id]);
      if (s) (repoLine(row) || link.parentElement).appendChild(badge(s));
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
    for (const [target, s] of Object.entries(status.targets)) s.target = target;
    document.querySelectorAll('.claude-handoff-btn').forEach((el) => el.remove());
    decorate();
  });

  load();
  setInterval(load, 60000);
  document.addEventListener('turbo:load', load);
  new MutationObserver(decorate).observe(document, { childList: true, subtree: true });
})();
