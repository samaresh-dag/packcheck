// One shelf's leaderboard: six sorts, combinable in priority order (1st decides, 2nd breaks
// ties…), plus Strict (hide unverified) and Exclude red flags.
// Long-press a row to fling it into the Compare tray (the product page has a plain button too).
import { addToCompare } from '../main.js';
import { PAGE, leaderboard, shelfProducts, shelves } from '../api.js';
import { SUBTYPES, esc, parseSorts } from '../lib.js';
import {
  errorBox, listLoading, loading, productRow, shelfHref, sortChips, wireLongPress,
} from '../ui.js';

export async function render(main, { segment: shelf, query }) {
  main.innerHTML = `<div class="wrap">${loading(shelf)}</div>`;
  let meta;
  try {
    meta = (await shelves()).find((c) => c.category === shelf);
  } catch (err) {
    main.innerHTML = `<div class="wrap">${errorBox(err)}</div>`;
    return;
  }
  if (!meta || shelf === 'Other') {
    main.innerHTML = `<div class="wrap"><h1 class="sr-only">Shelf not found</h1><div class="empty">There's no shelf called “${esc(shelf)}”. <a href="#/">Browse shelves</a></div></div>`;
    return;
  }
  const asked = parseSorts(query.get('sort'));
  const state = {
    shelf,
    // no sort in the URL: the shelf's default order (none for Ghee: nothing separates its products)
    sorts: asked.length ? asked : [meta.default_sort].filter(Boolean),
    implicit: !asked.length,
    strict: query.get('strict') === '1',
    excludeRed: query.get('red') === '1',
    // M7c: one subtype of the shelf (Whey on Protein Powders); unknown values are ignored
    sub: SUBTYPES[shelf]?.includes(query.get('sub')) ? query.get('sub') : null,
  };
  const fromSearch = query.get('from') === 'search' && query.get('q');
  const searchAll = fromSearch
    ? `<p class="note from-search">Showing the ${esc(shelf)} shelf, ranked. Looking for one product?
        <a href="#/search?q=${encodeURIComponent(query.get('q'))}&amp;all=1">Search all products for “${esc(query.get('q'))}”</a></p>`
    : '';
  main.innerHTML = `<div class="wrap">${controls(meta, state)}${searchAll}
    <ol class="rows" id="board" style="margin-top:12px">${listLoading('the leaderboard')}</ol></div>`;
  const board = main.querySelector('#board');
  if (await fillBoard(board, state)) wireLongPress(board, addToCompare);
}

function controls(meta, { shelf, sorts, implicit, strict, excludeRed, sub }) {
  const href = (over) => {
    const q = new URLSearchParams({
      sort: sorts.join(','), strict: strict ? '1' : '0', red: excludeRed ? '1' : '0', sub: sub ?? '', ...over,
    });
    if (!q.get('sort')) q.delete('sort'); // every sort removed: back to the shelf's default
    if (!q.get('sub')) q.delete('sub');
    return `${shelfHref(shelf)}?${q}`;
  };
  return `<p class="crumbs"><a href="#/">Home</a> <span aria-hidden="true">→</span> <span>${esc(meta.aisle)}</span></p>
    <div class="section-head" style="margin-top:8px">
      <h1 style="font-size:clamp(44px,12vw,72px)">${esc(shelf)}</h1>
      <span>${meta.is_liquid ? 'per 100 ml' : 'per 100 g'}</span>
    </div>
    ${subtypeChips(shelf, sub, href)}
    ${sortChips(sorts, (next) => href({ sort: next.join(',') }), { implicit })}
    <div class="controls">
      <a class="pill ${strict ? 'dark' : ''}" href="${href({ strict: strict ? '0' : '1' })}" aria-current="${strict}">Strict: hide unverified</a>
      <a class="pill ${excludeRed ? 'dark' : ''}" href="${href({ red: excludeRed ? '0' : '1' })}" aria-current="${excludeRed}">Hide red flags</a>
    </div>
    <p class="note">Tip: long-press a product to drop it in the Compare tray (or use “+ Compare” on its page).</p>`;
}

/** M7c: "All · Whey · Plant · Casein · Yeast" on a shelf with subtypes; nothing elsewhere. */
function subtypeChips(shelf, sub, href) {
  const subs = SUBTYPES[shelf];
  if (!subs) return '';
  const chip = (label, value) => `<a class="pill ${(sub ?? '') === value ? 'dark' : ''}" href="${href({ sub: value })}"
      aria-current="${(sub ?? '') === value}">${esc(label)}</a>`;
  return `<nav class="controls subtypes" aria-label="Type">${chip('All', '')}${subs.map((s) => chip(s, s)).join('')}</nav>`;
}

/** Fill the ranked list; returns false when there is nothing to wire up. */
async function fillBoard(board, { shelf, sorts, strict, excludeRed, sub }) {
  if (!sorts.length) {
    // DESIGN §7: e.g. Ghee, where every nutrient varies by under 1 g: a ranking would be noise,
    // so the shelf is LISTED (A–Z, no numbers) until the user picks a sort
    try {
      const rows = await shelfProducts(shelf);
      board.innerHTML = '<li class="note">Not ranked by default: these products barely differ on any nutrient. Listed A–Z; tap a sort above to rank them.</li>'
        + rows.map((p) => productRow(p, { sort: 'fat_asc', onShelf: true })).join('');
      return rows.length > 0;
    } catch (err) {
      board.innerHTML = `<li>${errorBox(err)}</li>`;
      return false;
    }
  }
  try {
    const rows = await leaderboard(shelf, sorts, { strict, excludeRed, sub });
    const empty = 'Nothing left with these filters. Try turning one off.';
    board.innerHTML = rows.length
      ? (strict || excludeRed || sub ? '<li class="note">Numbered within these filters. A product\'s page shows its rank on the whole shelf.</li>' : '')
        + rows.map((p, i) => productRow(p, { rank: i + 1, sorts })).join('')
        + (rows.length === PAGE ? `<li class="note">Showing the first ${PAGE}. Search to find a specific product; its page shows its full rank.</li>` : '')
      : `<li class="empty">${esc(empty)}</li>`;
    return rows.length > 0;
  } catch (err) {
    board.innerHTML = `<li>${errorBox(err)}</li>`;
    return false;
  }
}

