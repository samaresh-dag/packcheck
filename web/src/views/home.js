// Home: the default page on every visit. Search, scan and every shelf on the first screen,
// no story in the way (the story lives on About us).
import { leaderboard, shelves } from '../api.js';
import { esc } from '../lib.js';
import { errorBox, listLoading, productRow, reducedMotion, shelfHref } from '../ui.js';

// The shelf shown on home (user call, 10 Dec 2026: Ice Cream, was Paneer), with its short name.
const FEATURED = 'Ice Cream & Frozen Desserts';
const FEATURED_LABEL = 'Ice cream';
const FEATURED_SORT = 'kcal_asc'; // every shelf opens on lowest calories first
const MARQUEE_PX_PER_S = 45;
const RESUME_AFTER_MS = 2500; // after a swipe, let people read before drifting again

export async function render(main) {
  main.innerHTML = markup();

  main.querySelector('form').addEventListener('submit', (e) => {
    e.preventDefault();
    const q = new FormData(e.target).get('q')?.toString().trim();
    if (q) location.hash = `#/search?q=${encodeURIComponent(q)}`;
  });

  const [cats, top] = await Promise.allSettled([shelves(), leaderboard(FEATURED, [FEATURED_SORT])]);
  const stopBand = fillShelves(main, cats);
  const list = main.querySelector('#featured');
  list.innerHTML = top.status === 'fulfilled'
    ? top.value.slice(0, 3).map((p, i) => productRow(p, { rank: i + 1, sort: FEATURED_SORT })).join('')
      || '<li class="empty">No ranked products on this shelf yet.</li>'
    : `<li>${errorBox(top.reason)}</li>`;
  return () => stopBand?.();
}

function fillShelves(main, cats) {
  const aisles = main.querySelector('#aisles');
  const marquee = main.querySelector('#marquee');
  if (cats.status !== 'fulfilled') {
    aisles.innerHTML = errorBox(cats.reason);
    marquee.parentElement.remove();
    return;
  }
  const ranked = cats.value.filter((c) => c.category !== 'Other');
  const links = ranked.map((c) => `<a href="${shelfHref(c.category)}">${esc(c.category)}</a>`).join('');
  // the track is doubled so the loop is seamless; the copy is hidden from screen readers
  marquee.innerHTML = `<nav aria-label="Shelves"><div class="marquee-track">${links}<span class="marquee-copy" aria-hidden="true" style="display:inline-flex;gap:22px">${links.replaceAll('<a ', '<a tabindex="-1" ')}</span></div></nav>`;
  const stopBand = driftBand(marquee, main.querySelector('.marquee-toggle'));
  const byAisle = new Map();
  for (const c of ranked) byAisle.set(c.aisle, [...(byAisle.get(c.aisle) ?? []), c]);
  aisles.innerHTML = [...byAisle].map(([aisle, list]) => `<div class="aisle">
      <h3>${esc(aisle)}</h3>
      <div class="chips">${list.map((c) => `<a class="chip" href="${shelfHref(c.category)}">${esc(c.category)}</a>`).join('')}</div>
    </div>`).join('');
  return stopBand;
}

/**
 * The shelf band: swipe, drag or wheel it any time; on its own it drifts at a calm, constant
 * speed, pauses while you touch it and resumes shortly after. The track is doubled, so wrapping
 * by half its width loops seamlessly both ways. Returns a stop function (route cleanup).
 */
function driftBand(band, toggle) {
  if (reducedMotion()) return null; // the band is a plain wrapped list then (CSS)
  const half = () => band.scrollWidth / 2;
  let pos = 0; // a float of our own: scrollLeft rounds, which would stall a slow drift
  let paused = false;
  let quietUntil = 0;
  let last = performance.now();
  let raf = 0;
  const wrap = () => {
    if (band.scrollLeft >= half()) band.scrollLeft -= half();
    else if (band.scrollLeft <= 0) band.scrollLeft += half();
    pos = band.scrollLeft;
  };
  const step = (now) => {
    const dt = Math.min((now - last) / 1000, 0.1);
    last = now;
    if (!paused && now > quietUntil) {
      pos += MARQUEE_PX_PER_S * dt;
      if (pos >= half()) pos -= half();
      band.scrollLeft = pos;
    }
    raf = requestAnimationFrame(step);
  };
  const touched = () => { quietUntil = performance.now() + RESUME_AFTER_MS; };
  ['pointerdown', 'wheel', 'touchstart', 'focusin'].forEach((e) => band.addEventListener(e, touched, { passive: true }));
  band.addEventListener('scroll', () => { if (performance.now() <= quietUntil) wrap(); }, { passive: true });
  dragToScroll(band, touched);
  toggle.addEventListener('click', () => {
    paused = !paused;
    band.classList.toggle('paused', paused);
    toggle.setAttribute('aria-pressed', String(paused)); // the icon follows via CSS
  });
  raf = requestAnimationFrame(step);
  return () => cancelAnimationFrame(raf);
}

const markup = () => `<div class="wrap">
    <section class="hero">
      <h1>Kya hai is <mark>packet</mark> mein? <span class="sticker" aria-hidden="true">Ranked<br>daily</span></h1>
      <p>Scan or search any packet. Compare its protein, sugar and fat with similar foods, and pick the healthier one.</p>
      <form class="searchbar" role="search" action="#/search">
        <label>
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true"><circle cx="11" cy="11" r="7"></circle><path d="m20 20-3.5-3.5"></path></svg>
          <span class="sr-only">Search products or type a barcode</span>
          <input name="q" type="search" placeholder="Paneer, Maggi, oats, or a barcode" autocomplete="off" enterkeyhint="search">
        </label>
        <a class="btn scan-btn" href="#/scan" aria-label="Scan a barcode with your camera">
          <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true"><path d="M4 7V5a1 1 0 0 1 1-1h2M17 4h2a1 1 0 0 1 1 1v2M20 17v2a1 1 0 0 1-1 1h-2M7 20H5a1 1 0 0 1-1-1v-2M8 8v8M11 8v8M14 8v8M17 8v8"></path></svg>
        </a>
      </form>
    </section>
    <div class="marquee-wrap"><div class="marquee" id="marquee"></div>
      <button type="button" class="marquee-toggle" aria-pressed="false" aria-label="Pause the moving shelf names">
        <svg class="i-pause" width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><rect x="2" y="1" width="3.5" height="12" rx="1"></rect><rect x="8.5" y="1" width="3.5" height="12" rx="1"></rect></svg>
        <svg class="i-play" width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><path d="M3 1.5v11l9.5-5.5z"></path></svg>
      </button></div>
    <section aria-labelledby="featured-h">
      <div class="section-head"><h2 id="featured-h">${FEATURED_LABEL} shelf</h2><span>fewest calories first</span></div>
      <ol class="rows" id="featured">${listLoading('the shelf')}</ol>
      <p style="margin-top:14px"><a class="btn" href="${shelfHref(FEATURED)}">See all ${FEATURED_LABEL.toLowerCase()} →</a></p>
    </section>
    <section aria-labelledby="aisles-h">
      <div class="section-head"><h2 id="aisles-h">Browse shelves</h2><span>apples to apples only</span></div>
      <div class="aisles" id="aisles"><p class="loading" role="status">Loading shelves</p></div>
    </section>
  </div>`;

/** Mouse drag scrolls the band (touch and trackpads scroll it natively); a drag is not a click. */
function dragToScroll(band, touched) {
  let startX = null;
  let startLeft = 0;
  let moved = 0;
  band.addEventListener('pointerdown', (e) => {
    if (e.pointerType !== 'mouse') return;
    startX = e.clientX;
    startLeft = band.scrollLeft;
    moved = 0;
  });
  band.addEventListener('pointermove', (e) => {
    if (startX === null) return;
    moved = Math.abs(e.clientX - startX);
    band.scrollLeft = startLeft - (e.clientX - startX);
    touched();
  });
  window.addEventListener('pointerup', () => { startX = null; });
  band.addEventListener('click', (e) => { if (moved > 5) e.preventDefault(); }, true);
  band.addEventListener('dragstart', (e) => e.preventDefault()); // links would start a native drag
}
