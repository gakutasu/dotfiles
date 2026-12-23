// ==UserScript==
// @name         Claude handoff: open in VS Code
// @description  Moves handoff sessions (claude.ai/code/session_...) to VS Code, and shows the draft status (and a Claude button) on GitHub notifications, the assigned issues and PR/issue pages. Needs claude-handoff-open on this PC.
// @version      24
// @match        https://claude.ai/code/session_*
// @match        https://github.com/*
// @grant        GM_xmlhttpRequest
// @grant        window.close
// @connect      127.0.0.1
// @run-at       document-start
// @downloadURL  http://127.0.0.1:47613/claude-handoff-open.user.js
// ==/UserScript==

(() => {
  const base = 'http://127.0.0.1:47613';
  const HEADERS = { 'X-Claude-Handoff': '1' };
  const call = (method, path, onload, onerror = () => {}) =>
    GM_xmlhttpRequest({
      method, url: base + path, headers: HEADERS, timeout: method === 'POST' ? 30000 : 4500,
      onload, onerror, ontimeout: onerror,
    });
  const get = (path, onload) => call('GET', path, onload);
  // POST and hand the daemon's text (or an error) and whether it worked to done.
  const post = (path, done) => call('POST', path, (res) => {
    let text = `エラー ${res.status}`;
    let ok = false;
    try { ({ text = text, ok = false } = JSON.parse(res.responseText)); } catch (e) { /* not JSON */ }
    done(text, ok);
  }, () => done('claude-handoff-open に届きません', false));

  if (location.hostname === 'claude.ai') {
    const id = location.pathname.match(/session_[A-Za-z0-9]+/)?.[0];
    const note = (text) => {
      const el = document.createElement('div');
      el.textContent = text;
      el.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:2147483647;padding:8px 12px;'
        + 'border-radius:6px;background:#25292e;color:#fff;font:12px/16px sans-serif;';
      (document.body || document.documentElement).appendChild(el);
      setTimeout(() => el.remove(), 8000);
    };
    if (id) get(`/has?id=${id}`, (res) => {
      if (res.status !== 200) return;
      note('VS Code へ移しています…');
      post(`/open?id=${id}`, (text, ok) => {
        note(text);
        if (!ok) return;
        window.close();
        // Tampermonkey does not close the last tab of a window.
        setTimeout(() => location.replace('about:blank'), 1000);
      });
    });
    return;
  }

  const ref = (href) => {
    const m = href.match(/^https:\/\/github\.com\/([\w.-]+\/[\w.-]+)\/(?:pull|issues)\/(\d+)/);
    return m && `${m[1]}#${m[2]}`.toLowerCase();
  };
  const LABELS = {
    ready: ['下書きあり', 'success'],
    working: ['Claude が下書き中', 'attention'],
    draft: ['下書きあり', 'success'],
    todo: ['未着手', 'severe'],
    needs_clone: ['ws に clone が要る', 'severe'],
    waiting: ['相手待ち', 'neutral'],
    done: ['完了', 'muted'],
    skip: ['対応不要', 'muted'],
  };
  // Reasons GitHub shows at the right of a notification row.
  const REASON = /^(review requested|comment(ed)?|(team )?mention(ed)?|assign(ed)?|author|state changed?|subscribed|ci activity|security alert|approval requested|your activity|manual|invitation|member feature requested)$/i;
  const CSS = `
    .chb { display:inline-flex; align-items:center; gap:5px; height:20px; margin-left:8px;
      padding:0 8px; border:1px solid var(--chb-border); border-radius:2em;
      background:var(--chb-bg); color:var(--chb-fg); font-size:12px; font-weight:500;
      line-height:18px; white-space:nowrap; vertical-align:middle; text-decoration:none !important; }
    .chb::before { content:''; width:6px; height:6px; border-radius:50%; background:currentColor; }
    a.chb { cursor:pointer; transition:filter .12s, box-shadow .12s; }
    a.chb:hover { filter:brightness(1.08); box-shadow:0 0 0 2px var(--chb-border); }
    .chb-success { --chb-fg:var(--fgColor-success,#1a7f37); --chb-bg:var(--bgColor-success-muted,#dafbe1);
      --chb-border:var(--borderColor-success-muted,rgba(74,194,107,.4)); }
    .chb-attention { --chb-fg:var(--fgColor-attention,#9a6700); --chb-bg:var(--bgColor-attention-muted,#fff8c5);
      --chb-border:var(--borderColor-attention-muted,rgba(212,167,44,.4)); }
    .chb-attention::before { animation:chb-pulse 1.4s ease-in-out infinite; }
    .chb-accent { --chb-fg:var(--fgColor-accent,#0969da); --chb-bg:var(--bgColor-accent-muted,#ddf4ff);
      --chb-border:var(--borderColor-accent-muted,rgba(84,174,255,.4)); }
    .chb-neutral { --chb-fg:var(--fgColor-muted,#59636e); --chb-bg:var(--bgColor-neutral-muted,rgba(175,184,193,.2));
      --chb-border:var(--borderColor-default,#d1d9e0); }
    .chb-done { --chb-fg:var(--fgColor-done,#8250df); --chb-bg:var(--bgColor-done-muted,#fbefff);
      --chb-border:var(--borderColor-done-muted,rgba(194,151,255,.4)); }
    .chb-severe { --chb-fg:var(--fgColor-severe,#bc4c00); --chb-bg:var(--bgColor-severe-muted,#fff1e5);
      --chb-border:var(--borderColor-severe-muted,rgba(251,143,68,.4)); }
    .chb-slot { display:inline-flex; justify-content:flex-start; flex:none; width:11.5em; margin-right:12px; }
    .chb-slot .chb { margin-left:0; }
    .chb-reason { flex:none; width:11em; min-width:11em; text-align:right; justify-content:flex-end; white-space:nowrap; }
    .chb-reason * { white-space:nowrap; }
    .chb-muted { --chb-fg:var(--fgColor-muted,#59636e); --chb-bg:transparent;
      --chb-border:var(--borderColor-muted,#d1d9e0b3); border-style:dashed; opacity:.75; }
    .chb-group { display:inline-flex; align-items:center; gap:4px; vertical-align:middle; }
    .chb-group .chb { margin-left:0; }
    .chb-run { display:inline-flex; align-items:center; justify-content:center; width:24px; height:24px;
      border-radius:6px; color:var(--fgColor-accent,#0969da); cursor:pointer; transition:background .12s, color .12s; }
    .chb-run:hover { background:var(--bgColor-accent-muted,#ddf4ff); color:var(--fgColor-accent,#0969da); }
    .chb-card { position:absolute; z-index:1000; min-width:220px; max-width:420px; overflow:hidden;
      border:1px solid var(--borderColor-default,#d1d9e0); border-top:3px solid var(--chb-fg); border-radius:8px;
      background:var(--overlay-bgColor,var(--bgColor-default,#fff));
      box-shadow:var(--shadow-floating-medium,0 8px 24px rgba(66,74,83,.2)); font-size:12px; line-height:18px; }
    .chb-card-head { display:flex; align-items:center; gap:6px; padding:6px 12px; background:var(--chb-bg);
      color:var(--chb-fg); font-weight:600; }
    .chb-card-head::before { content:''; width:8px; height:8px; border-radius:50%; background:currentColor; }
    .chb-card dl { display:grid; grid-template-columns:auto 1fr; gap:4px 12px; margin:0; padding:8px 12px; }
    .chb-card dt { color:var(--fgColor-muted,#59636e); white-space:nowrap; }
    .chb-card dd { margin:0; color:var(--fgColor-default,#1f2328); }
    .chb-tip { position:absolute; z-index:1000; padding:4px 8px; border-radius:6px; font-size:12px; line-height:16px;
      background:var(--tooltip-bgColor,#25292e); color:var(--tooltip-fgColor,#fff); white-space:nowrap; }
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

  // [POST path, what pressing does] of the label. The daemon answers on this PC only, so a session opens in VS Code.
  const opens = (s) => {
    const id = s.url?.match(/session_[A-Za-z0-9]+/)?.[0];
    const target = encodeURIComponent(s.target);
    if (id) return [`/open?id=${id}`, 'VS Code で開く'];
    if (s.start) return [`/start?github=${target}`, s.known ? '前のセッションを VS Code で開く' : 'Claude Code で開く'];
    // s.known: a session that handled it before can be opened again.
    if (s.known) return [`/open?github=${target}`, '前のセッションを VS Code で開く'];
    return [null, null];
  };
  // The same of the run button.
  const runs = (s) => s.request
    ? [`/draft?github=${encodeURIComponent(s.target)}`, s.known ? '前のセッションで続ける' : 'Claude Code で下書き']
    : [null, null];

  let card;
  const float = (el) => {
    document.body.appendChild(card);
    const r = el.getBoundingClientRect();
    const left = Math.min(r.left, window.innerWidth - card.offsetWidth - 16);
    card.style.left = `${Math.max(8, left) + window.scrollX}px`;
    card.style.top = `${r.bottom + 6 + window.scrollY}px`;
  };

  const showTip = (el, text) => {
    card?.remove();
    card = document.createElement('div');
    card.className = 'chb-tip';
    card.textContent = text;
    float(el);
  };

  const showCard = (el, s) => {
    card?.remove();
    const [text, tone] = LABELS[s.state] || [s.state, 'neutral'];
    card = document.createElement('div');
    card.className = `chb-card chb-${tone}`;
    const head = document.createElement('div');
    head.className = 'chb-card-head';
    head.textContent = text;
    const list = document.createElement('dl');
    const rows = [
      ['理由', s.reason],
      ['下書き', s.draft],
      ['セッション', s.session],
      ['パトロール', s.patrol],
      ['再開', s.resume],
      ['押すと', opens(s)[1]],
    ].filter(([, v]) => v);
    for (const [k, v] of rows) {
      const dt = document.createElement('dt');
      dt.textContent = k;
      const dd = document.createElement('dd');
      dd.textContent = v;
      list.append(dt, dd);
    }
    card.append(head, list);
    float(el);
  };

  const PLAY = 'M8 0a8 8 0 1 1 0 16A8 8 0 0 1 8 0ZM1.5 8a6.5 6.5 0 1 0 13 0 6.5 6.5 0 0 0-13 0Zm4.879-2.773 4.264 2.559a.25.25 0 0 1 0 .428l-4.264 2.559A.25.25 0 0 1 6 10.559V5.442a.25.25 0 0 1 .379-.215Z';

  const go = (el, path) => {
    let sent = false;
    el.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (sent) return;
      sent = true;
      showTip(el, '送っています…');
      post(path, (text) => {
        sent = false;
        showTip(el, text);
        setTimeout(() => card?.remove(), 4000);
        load();
      });
    });
  };

  // A label, plus a run button when Claude can be asked to draft it.
  const badge = (s) => {
    const [text, tone] = LABELS[s.state] || [s.state, 'neutral'];
    const [path] = opens(s);
    const [run, does] = runs(s);
    const group = document.createElement('span');
    group.className = 'chb-group claude-handoff-btn';
    const el = document.createElement(path ? 'a' : 'span');
    el.className = `chb chb-${tone}`;
    el.textContent = text;
    el.addEventListener('mouseenter', () => showCard(el, s));
    el.addEventListener('mouseleave', () => card?.remove());
    if (path) go(el, path);
    group.appendChild(el);
    if (run) {
      const b = document.createElement('a');
      b.className = 'chb-run';
      b.setAttribute('aria-label', does);
      b.innerHTML = `<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="${PLAY}"></path></svg>`;
      b.addEventListener('mouseenter', () => showTip(b, does));
      b.addEventListener('mouseleave', () => card?.remove());
      go(b, run);
      group.appendChild(b);
    }
    return group;
  };

  // The "owner/repo #123" line of a notification row.
  const repoLine = (row) => [...row.querySelectorAll('p, span, div')].reverse()
    .find((el) => el.children.length <= 1 && /^\s*[\w.-]+\/[\w.-]+\s+#\d+\s*$/.test(el.textContent));

  const rows = () => [...document.querySelectorAll('li.notifications-list-item')].map((row) => {
    const link = row.querySelector('a.notification-list-item-link, a[href*="/pull/"], a[href*="/issues/"]');
    return { row, link, target: link && ref(link.href) };
  }).filter((r) => r.target);

  // Rows of github.com/issues/assigned.
  const issueRows = () => !location.pathname.startsWith('/issues/assigned') ? []
    : [...document.querySelectorAll('a[data-testid="issue-listitem-title-link"], a[data-testid="issue-pr-title-link"]')]
      .map((link) => ({ row: link.closest('li, [role="listitem"], [role="row"]'), link, target: ref(link.href) }))
      .filter((r) => r.row && r.target);

  const reasonOf = (row) => [...row.querySelectorAll('span, div, p')].reverse()
    .find((el) => !el.closest('.claude-handoff-btn') && REASON.test(el.textContent.trim()));

  // Put the label in a fixed-width slot just left of the reason column, whatever the
  // direction of the flex container GitHub lays that column out in.
  const place = (row, reason, b) => {
    let cell = reason;
    while (cell.parentElement && cell.parentElement !== row) {
      const parent = cell.parentElement;
      if (getComputedStyle(parent).display.includes('flex') && parent.children.length > 1) break;
      cell = parent;
    }
    cell.classList.add('chb-reason');
    const slot = document.createElement('span');
    slot.className = 'chb-slot';
    slot.appendChild(b);
    const reverse = getComputedStyle(cell.parentElement).flexDirection === 'row-reverse';
    cell.insertAdjacentElement(reverse ? 'afterend' : 'beforebegin', slot);
  };

  const decorate = () => {
    style();
    // Notification rows.
    for (const { row, link, target } of rows()) {
      const id = row.dataset.notificationId || row.querySelector('[data-notification-id]')?.dataset.notificationId;
      const s = status.targets[target] || (id && status.notifs[id]);
      const key = s ? JSON.stringify(s) : '';
      const old = row.querySelector('.claude-handoff-btn');
      if (old && old.dataset.key === key) continue;
      (old?.closest('.chb-slot') || old)?.remove();
      if (!s) continue;
      const b = badge(s);
      b.dataset.key = key;
      const reason = reasonOf(row);
      if (reason) {
        place(row, reason, b);
      } else {
        (repoLine(row) || link.parentElement).appendChild(b);
      }
    }
    for (const { row, link, target } of issueRows()) {
      const s = status.targets[target];
      const key = s ? JSON.stringify(s) : '';
      const old = row.querySelector('.claude-handoff-btn');
      if (old && old.dataset.key === key) continue;
      (old?.closest('.chb-slot') || old)?.remove();
      if (!s) continue;
      const b = badge(s);
      b.dataset.key = key;
      const slot = document.createElement('span');
      slot.className = 'chb-slot';
      slot.appendChild(b);
      const meta = row.querySelector('[class*="metadataContainer"]');
      if (meta) meta.prepend(slot);
      else (link.closest('h3, h4') || link).insertAdjacentElement('afterend', b);
    }
    // PR or issue page title.
    const s = status.targets[ref(location.href)];
    const title = document.querySelector('.gh-header-title, [data-component="TitleArea"] h1, bdi.markdown-title');
    const shown = document.querySelector('.claude-handoff-btn[data-page]');
    if (shown && shown.dataset.key !== JSON.stringify(s)) shown.remove();
    if (s && title && !document.querySelector('.claude-handoff-btn[data-page]')) {
      const b = badge(s);
      b.dataset.key = JSON.stringify(s);
      b.dataset.page = '1';
      title.parentElement.appendChild(b);
    }
  };

  let last = '';
  const load = () => {
    const wanted = new Set([...rows(), ...issueRows()].map((r) => r.target));
    const page = ref(location.href);
    if (page) wanted.add(page);
    get(`/status?targets=${encodeURIComponent([...wanted].join(','))}`, (res) => {
      if (res.status !== 200 || res.responseText === last) return;
      last = res.responseText;
      status = JSON.parse(res.responseText);
      for (const [target, s] of Object.entries(status.targets)) s.target = target;
      decorate();
    });
  };

  load();
  setInterval(() => document.visibilityState === 'visible' && load(), 5000);
  document.addEventListener('DOMContentLoaded', load);
  document.addEventListener('turbo:load', load);
  new MutationObserver(decorate).observe(document, { childList: true, subtree: true });
})();
