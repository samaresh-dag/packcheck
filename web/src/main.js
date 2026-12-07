// Hash router + the Compare tray. Each view is `async render(main, params) -> void`.
import './styles.css';
import { setup as setupApp } from './pwa.js';
import { reducedMotion } from './ui.js';

const routes = [
  [/^#?\/?$/, () => import('./views/home.js')],
  [/^#\/shelf\/([^?]+)/, () => import('./views/shelf.js')],
  [/^#\/p\/([^?]+)/, () => import('./views/product.js')],
  [/^#\/compare/, () => import('./views/compare.js')],
  [/^#\/scan/, () => import('./views/scan.js')],
  [/^#\/search/, () => import('./views/search.js')],
  [/^#\/health/, () => import('./views/health.js')],
  [/^#\/about/, () => import('./views/about.js')],
];

const main = document.getElementById('main');
let cleanup = null;
let current = 0;

async function route() {
  const mine = ++current;
  const hash = location.hash || '#/';
  const query = new URLSearchParams(hash.split('?')[1] ?? '');
  const match = routes.find(([re]) => re.test(hash.split('?')[0]));
  cleanup?.();
  cleanup = null;
  // Each view gets a fresh host: if the user navigates while a view is still loading, its late
  // writes land in a detached element instead of over the new page.
  const host = document.createElement('div');
  main.replaceChildren(host);
  if (!match) {
    host.innerHTML = `<div class="wrap"><div class="empty">Nothing here. <a href="#/">Go home</a></div></div>`;
    return;
  }
  const [re, load] = match;
  const raw = hash.split('?')[0].match(re)?.[1];
  window.scrollTo(0, 0);
  let stop;
  try {
    const segment = raw && decodeURIComponent(raw);
    const view = await load();
    stop = await view.render(host, { segment, query });
  } catch (err) {
    const stale = /dynamically imported module|Failed to fetch/i.test(String(err?.message));
    host.innerHTML = `<div class="wrap"><div class="error" role="alert">${
      navigator.onLine === false
        ? "You're offline, and this page isn't saved on your phone yet. <button type=\"button\" class=\"btn\" data-reload>Try again</button>"
        : stale
          ? 'PackCheck was just updated. <button type="button" class="btn" data-reload>Reload</button>'
          : 'That link looks broken. <a href="#/">Go home</a>'
    }</div></div>`;
    return;
  }
  if (mine !== current) {
    stop?.(); // navigated away mid-load: e.g. switch the camera off at once
    return;
  }
  cleanup = stop ?? null;
  main.focus({ preventScroll: true });
}

window.addEventListener('hashchange', route);
// Any [data-reload] button, wherever a view or error box draws it (inline onclick is blocked by
// the CSP)
document.addEventListener('click', (e) => {
  if (e.target.closest?.('[data-reload]')) location.reload();
});
setupApp(); // before route(): never miss an early beforeinstallprompt
route();

// ---------------------------------------------------------------- Compare tray (2-4 products)
const KEY = 'packcheck.compare';
const MAX = 4;

function read() {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) ?? '[]');
    return Array.isArray(v) ? v.slice(0, MAX) : [];
  } catch {
    return [];
  }
}

function write(items) {
  try {
    localStorage.setItem(KEY, JSON.stringify(items));
  } catch {
    /* private mode: the tray still works for this page view */
  }
  memory = items;
}

let memory = read();
export const compareItems = () => memory;

export function addToCompare(code, name) {
  if (memory.some((i) => i.code === code)) return renderTray(true);
  const next = [...memory, { code, name }].slice(-MAX);
  write(next);
  renderTray(true);
}

export function removeFromCompare(code) {
  write(memory.filter((i) => i.code !== code));
  renderTray();
}

/** Compare's URL is the source of truth while on that page; keep the tray in step with it. */
export function setCompare(items) {
  write(items.slice(0, MAX));
}

export function clearCompare() {
  write([]);
  renderTray();
}

export function renderTray(bump = false) {
  const slot = document.getElementById('tray-slot');
  const items = memory;
  if (!items.length || location.hash.startsWith('#/compare')) {
    slot.innerHTML = '';
    return;
  }
  const codes = items.map((i) => encodeURIComponent(i.code)).join(',');
  slot.innerHTML = `<div class="tray ${bump && !reducedMotion() ? 'bump' : ''}" role="region" aria-label="Compare tray">
    <span>${items.length} to compare</span>
    ${items.length >= 2
      ? `<a class="btn primary" href="#/compare?c=${codes}">Compare</a>`
      : '<span class="pill" style="background:transparent;color:#FFD93D;border-color:#FFD93D">add 1 more</span>'}
    <button type="button" class="pill" data-clear aria-label="Clear compare tray">✕</button>
  </div>`;
  slot.querySelector('[data-clear]').addEventListener('click', clearCompare);
}

window.addEventListener('hashchange', () => renderTray());
renderTray();
