// Small DOM helpers shared by the views. Untrusted text always goes through esc().
import {
  FLAG_LABELS, NA, SORTS, brandOf, doubtful, esc, fingerprint, formatValue, shortLabel, toggleSort,
} from './lib.js';

export const reducedMotion = () =>
  window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;

export const loading = (what) => `<p class="loading" role="status">Loading ${esc(what)}</p>`;
/** Loading state inside an <ol>/<ul>: a list may only contain list items. */
export const listLoading = (what) => `<li><span class="loading" role="status">Loading ${esc(what)}</span></li>`;

export const errorBox = (err) =>
  navigator.onLine === false
    ? `<div class="error" role="alert"><strong>You're offline.</strong> Product data always comes
       live from the internet, so this page needs a connection. It will load again once you're
       back online.<br><button type="button" class="btn" style="margin-top:12px"
       data-reload>Try again</button></div>`
    : `<div class="error" role="alert"><strong>Couldn't load this.</strong> ${esc(err?.message ?? err)}
   <br><a href="#/" class="btn" style="margin-top:12px">Back home</a></div>`;

/** What we say when a barcode isn't in PackCheck. It may be on OFF but quarantined by us. */
export const notFoundText = (code) => `Barcode ${esc(code)} isn't in PackCheck. Either it isn't on
  Open Food Facts yet, or its label failed our quality checks (for example impossible numbers).
  <a href="https://in.openfoodfacts.org/product/${encodeURIComponent(code)}" rel="noopener">Add or fix it on Open Food Facts</a>;
  it reaches PackCheck the next day.`;

export const productHref = (code) => `#/p/${encodeURIComponent(code)}`;
export const shelfHref = (shelf, sort) =>
  `#/shelf/${encodeURIComponent(shelf)}${sort ? `?sort=${sort}` : ''}`;

/** "7 unverified" etc.: the one-line health summary under a product name. */
export function verdict(p) {
  if (p.is_incomplete) return 'label incomplete';
  if (p.dq_warnings?.includes('implausible_energy_density')) return 'numbers look per serving · not ranked';
  const red = p.red_flags?.length ?? 0;
  const unknown = p.unknown_flags?.length ?? 0;
  if (!red && !unknown) return 'all 7 checks clean';
  const parts = [];
  if (red) parts.push(`${red} red flag${red > 1 ? 's' : ''}`);
  if (unknown) parts.push(`${unknown} unverified`);
  return parts.join(' · ');
}

export const isClean = (p) => !p.is_incomplete && !p.red_flags?.length && !p.unknown_flags?.length;

/** One leaderboard / search row. `rank` is optional (search results aren't ranked). `sorts`
 *  (or one `sort`) picks the value shown; a 2nd sort key is shown small, as the tie-breaker. */
export function productRow(p, { rank, sort, sorts, onShelf = false } = {}) {
  const keys = sorts?.length ? sorts : [sort ?? 'protein_desc'];
  const s = SORTS[keys[0]];
  sort = keys[0];
  const tie = keys[1] ? SORTS[keys[1]] : null;
  const value = formatValue(p[s.field], s.unit);
  const flagged = doubtful(p, s.field);
  return `<li>
    <a class="row ${isClean(p) ? 'clean' : ''}" href="${productHref(p.code)}" data-code="${esc(p.code)}" data-label="${esc(shortLabel(p))}">
      <span class="rank" aria-hidden="true">${rank ?? '•'}</span>
      <span>
        <span class="row-name ${brandOf(p) ? 'is-brand' : ''}">${rank ? `<span class="sr-only">Rank ${rank}: </span>` : ''}${esc(brandOf(p) ?? p.name)}</span>
        <span class="row-meta">${brandOf(p) ? `${esc(p.name)} · ` : ''}${p.family_size > 1 ? `${p.family_size} versions · ` : ''}${esc(verdict(p))}${rank || onShelf ? '' : ` · ${esc(p.category)}`}</span>
      </span>
      <span class="row-value">${esc(value)}<small>${esc(s.label.toLowerCase())}${flagged ? ' · doubtful' : ''}${tie ? ` · ${esc(tie.label.toLowerCase())} ${esc(formatValue(p[tie.field], tie.unit))}` : ''}</small></span>
    </a>
  </li>`;
}

/**
 * The sort chips. The active ones carry their priority (1, 2, …) once more than one is on.
 * `hrefFor(sorts)` builds each chip's link; `implicit` = the page is on its default order.
 */
export function sortChips(sorts, hrefFor, { implicit = false, bestMatch = null } = {}) {
  const many = sorts.length > 1;
  const chips = Object.entries(SORTS).map(([key, s]) => {
    const at = sorts.indexOf(key);
    const way = s.better === 'higher' ? 'most first' : 'least first';
    return `<a class="sort-opt ${many && at >= 0 ? 'ranked' : ''}" href="${hrefFor(toggleSort(sorts, key, { implicit }))}"
      aria-current="${at >= 0}">${many && at >= 0 ? `<b class="prio" aria-hidden="true">${at + 1}</b>` : ''}<span class="sort-name">${esc(s.label)}</span>
      <span class="sort-way"><span aria-hidden="true">${s.better === 'higher' ? '▼' : '▲'}</span> ${way}</span>${at >= 0 ? `<span class="sr-only">, sort ${at + 1}</span>` : ''}</a>`;
  });
  if (bestMatch) {
    chips.unshift(`<a class="sort-opt" href="${bestMatch.href}" aria-current="${bestMatch.active}">
      <span class="sort-name">Best match</span><span class="sort-way"><span aria-hidden="true">★</span> closest name</span></a>`);
  }
  return `<nav class="sortbar" aria-label="Sort"><span class="sortbar-title" aria-hidden="true">Sort by</span>${chips.join('')}</nav>
    <p class="note sort-hint">${sorts.length && !implicit
      ? `Sorted by ${sorts.map((k) => SORTS[k].label.toLowerCase()).join(', then ')}. Tap another to break ties, tap an active one to remove it.`
      : 'Tap a sort. Tap more to break ties: the 1st decides, the 2nd settles equal values.'}</p>`;
}

export function flagBadges(p) {
  const out = [];
  for (const f of p.red_flags ?? []) out.push(`<li class="badge red">${esc(FLAG_LABELS[f] ?? f)}</li>`);
  for (const f of p.good_flags ?? []) out.push(`<li class="badge good">${esc(FLAG_LABELS[f] ?? f)}</li>`);
  if (p.unknown_flags?.length) {
    out.push(`<li><button type="button" class="badge" data-flip="unknown" aria-expanded="false">
      ${p.unknown_flags.length} unverified ↻</button></li>`);
  }
  if (!p.red_flags?.length && !p.unknown_flags?.length && !p.is_incomplete) {
    out.push('<li class="badge good">No red flags · all 7 checks verified</li>');
  }
  return `<ul class="badges" aria-label="Health checks">${out.join('')}</ul>
    <div data-flip-target="unknown" hidden class="unknown-detail">The label didn't give us
      ${p.unknown_flags?.map((f) => esc(FLAG_LABELS[f] ?? f).toLowerCase()).join(', ')}.
      Unknown is never treated as safe, so these stay unverified.</div>`;
}

/** The nutrient fingerprint: an SVG drawn from the product's own numbers, with tappable spokes. */
export function fingerprintSvg(p) {
  const fp = fingerprint(p, { liquid: p.is_liquid });
  const rim = fp.spokes.map((s) => `${s.tipX},${s.tipY}`).join(' ');
  const describe = fp.spokes
    .map((s) => `${s.label} ${s.known ? formatValue(s.value, s.field === 'sodium_mg_100g' ? 'mg' : 'g') : NA}`)
    .join(', ');
  return `<svg viewBox="-20 -14 240 228" role="group" aria-label="Nutrient fingerprint per ${p.is_liquid ? '100 ml' : '100 g'}: ${esc(describe)}. Each point is a button.">
    <polygon points="${rim}" fill="#FFF6D6" stroke="#E8DDB5" stroke-width="1.5"></polygon>
    ${fp.spokes.map((s) => `<line x1="100" y1="100" x2="${s.tipX}" y2="${s.tipY}" stroke="#E8DDB5" stroke-width="1.5"></line>`).join('')}
    <polygon class="fp-shape" points="${fp.points}" fill="#D6246E" stroke="#1B1035" stroke-width="2.5" stroke-linejoin="round"></polygon>
    ${fp.spokes.map((s, i) => `
      <g class="fp-spoke" tabindex="0" role="button" data-spoke="${i}"
         aria-label="${esc(s.label)}: ${s.known ? esc(formatValue(s.value, s.field === 'sodium_mg_100g' ? 'mg' : 'g')) : 'not on the label'}">
        <circle class="fp-hit" cx="${s.known ? s.x : 100}" cy="${s.known ? s.y : 100}" r="21" fill="transparent"></circle>
        <circle cx="${s.known ? s.x : 100}" cy="${s.known ? s.y : 100}" r="${s.known ? 6 : 9}"
          fill="${s.known ? '#1B1035' : '#FFFFFF'}" stroke="#1B1035" stroke-width="2"
          ${s.known ? '' : 'stroke-dasharray="3 3"'}></circle>
        <text x="${s.labelX}" y="${s.labelY + 4}" text-anchor="middle">${esc(s.label.toUpperCase())}${s.known ? '' : ' ?'}</text>
      </g>`).join('')}
  </svg>`;
}

/** Wire the "flip" buttons rendered by flagBadges inside `root`. */
export function wireFlips(root) {
  root.querySelectorAll('[data-flip]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = root.querySelector(`[data-flip-target="${btn.dataset.flip}"]`);
      const open = target.hidden;
      target.hidden = !open;
      btn.setAttribute('aria-expanded', String(open));
      if (open && !reducedMotion()) target.classList.add('flip-in');
    });
  });
}

/** Long-press (550 ms) on an element; a normal tap still follows the link. */
export function onLongPress(el, handler) {
  let timer = null;
  let fired = false;
  let touch = false;
  const start = (e) => {
    touch = e.pointerType !== 'mouse';
    fired = false;
    timer = setTimeout(() => { fired = true; handler(); }, 550);
  };
  const cancel = () => clearTimeout(timer);
  el.addEventListener('pointerdown', start);
  ['pointerup', 'pointerleave', 'pointercancel'].forEach((e) => el.addEventListener(e, cancel));
  el.addEventListener('click', (e) => { if (fired) e.preventDefault(); });
  // only a finger's long-press is ours; a desktop right-click keeps "open in new tab"
  el.addEventListener('contextmenu', (e) => { if (touch) e.preventDefault(); });
}

/** Long-press a row to fling it into the Compare tray (shelves and search results). `add` is
 *  main.js's addToCompare, passed in so ui.js never imports main.js (no import cycle). */
export function wireLongPress(board, add) {
  board.querySelectorAll('.row').forEach((row) => {
    onLongPress(row, () => {
      navigator.vibrate?.(20);
      if (!reducedMotion()) row.classList.add('flying');
      setTimeout(() => {
        row.classList.remove('flying');
        add(row.dataset.code, row.dataset.label);
      }, reducedMotion() ? 0 : 420);
    });
  });
}
