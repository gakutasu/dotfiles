const stage = document.getElementById('stage'), S = [...stage.querySelectorAll('section')];
const calm = matchMedia('(prefers-reduced-motion: reduce)').matches || location.search.includes('still');
const make = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
const isList = () => document.body.classList.contains('list');

// Contents, chapter numbers and page numbers come from the sections, so links never point at a wrong page
const toc = stage.querySelector('.toc'), tocPage = S.indexOf(toc?.closest('section')) + 1;
const title = s => (s.querySelector('h1,h2')?.innerText ?? '').replace(/\s+/g, ' ').trim();
const names = S.map(title);
S.forEach((s, i) => {
  const { ch, name, lead } = s.dataset;
  if (toc && ch && name) {
    const a = make('a'), t = make('span', '', name);
    a.href = `#${i + 1}`; if (lead) t.append(make('small', '', lead));
    a.append(make('b', '', ch), t, make('i', '', `${i + 1} ページ`)); toc.append(a);
  }
  if (ch) {
    const a = make('a', 'ch', ch);
    if (tocPage) { a.href = `#${tocPage}`; a.setAttribute('aria-label', `${ch} 章。目次に戻る`); }
    s.querySelector('h2')?.prepend(a);
  }
  const page = make('p', 'page', `${i + 1} / ${S.length}`);
  if (stage.dataset.mark) page.prepend(make('b', '', stage.dataset.mark));
  s.append(page);
});
const move = make('nav', 'move'), prev = make('button', '', '◀'), next = make('button', '', '▶');
move.setAttribute('aria-label', 'ページ送り'); prev.setAttribute('aria-label', '前のページ'); next.setAttribute('aria-label', '次のページ');
move.append(prev, next); stage.append(move); stage.prepend(make('p', 'turn', 'スマホは、横にすると大きく読める'));

// Movies start when their slide opens. CSS animations do the same, because the slide was not displayed before
const start = s => { if (!calm) s.querySelectorAll('video').forEach(v => { v.currentTime = 0; v.play().catch(() => {}); }); };
const stop = s => s.querySelectorAll('video').forEach(v => v.pause());
const seen = new IntersectionObserver(l => { if (isList()) l.forEach(e => e.isIntersecting ? start(e.target) : stop(e.target)); }, { threshold: .6 });

// While all slides are in one column, the one being read is the one in the middle, or the one a link led to
let now = 0, read = null, led = false;
addEventListener('scroll', () => {
  if (!isList() || led) return;
  const { scrollTop: y, scrollHeight, clientHeight: H } = document.documentElement;
  read = y <= 0 ? S[0] : y >= scrollHeight - H - 2 ? S.at(-1) : S.find(s => s.getBoundingClientRect().bottom > H / 2) ?? read;
}, { passive: true });
for (const by of ['touchmove', 'wheel']) addEventListener(by, () => led = false, { passive: true });
function show(n) {
  n = Math.max(1, Math.min(S.length, n)); if (n === now) return;
  if (now) stop(S[now - 1]);
  now = n; S.forEach((s, i) => s.classList.toggle('on', i === n - 1)); start(S[n - 1]);
  try { history.replaceState(null, '', '#' + n); } catch { /* sandboxed frame, such as Slack */ }
  document.title = `${n}. ${names[n - 1]}`; prev.disabled = n === 1; next.disabled = n === S.length;
}
const to = n => {
  if (!isList()) return show(n);
  read = S[Math.max(1, Math.min(S.length, n)) - 1]; led = true; read.scrollIntoView();
};
function fit() {
  const { clientWidth: W, clientHeight: H } = document.documentElement, was = isList(), list = W < 700 && H > W;
  const at = was ? read ?? S[0] : S[now - 1];
  document.body.className = (list ? 'list' : 'deck') + (calm ? ' calm' : '');
  const k = list ? W / 1280 : Math.min(W / 1280, H / 720);
  S.forEach(s => s.style.zoom = list ? k : '');
  stage.style.transform = list ? '' : `translate(${(W - 1280 * k) / 2}px,${(H - 720 * k) / 2}px) scale(${k})`;
  if (list === was) return;
  if (list) { S.forEach(s => seen.observe(s)); if (at) to(S.indexOf(at) + 1); } else { seen.disconnect(); S.forEach(stop); now = 0; show(S.indexOf(at) + 1); }
}
const go = () => to(parseInt(location.hash.slice(1)) || 1);
prev.onclick = () => show(now - 1); next.onclick = () => show(now + 1);
document.addEventListener('click', e => {
  const a = e.target.closest('a[href^="#"]'); if (!a) return;
  const id = decodeURIComponent(a.hash.slice(1)), n = /^\d+$/.test(id) ? +id : S.findIndex(s => s.id === id || s.querySelector(`[id="${CSS.escape(id)}"]`)) + 1;
  e.preventDefault(); if (!n) return; to(n); if (!isList()) S[now - 1].querySelector('a')?.focus({ preventScroll: true });
});
addEventListener('keydown', e => {
  if (e.ctrlKey || e.metaKey || e.altKey || isList() || e.target.closest('input,select,textarea')) return;
  const step = { ArrowRight: 1, PageDown: 1, ArrowLeft: -1, PageUp: -1 }[e.key] ?? (e.key === ' ' && !e.target.closest('button,summary') ? 1 : 0);
  if (step) { e.preventDefault(); show(now + step); } else if (e.key === 'Home') show(1); else if (e.key === 'End') show(S.length);
});
let x0 = null;
addEventListener('touchstart', e => x0 = e.touches.length === 1 ? e.touches[0].clientX : null, { passive: true });
addEventListener('touchend', e => { if (x0 === null || isList()) return; const d = e.changedTouches[0].clientX - x0; if (Math.abs(d) > 60) show(now + (d < 0 ? 1 : -1)); });
addEventListener('beforeprint', () => S.forEach(stop));
addEventListener('afterprint', () => { if (!isList()) start(S[now - 1]); });
addEventListener('resize', fit); addEventListener('hashchange', go); fit(); go();
