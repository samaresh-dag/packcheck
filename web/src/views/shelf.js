// One shelf's leaderboard: four sorts, Strict (hide unverified), Exclude red flags, Low fat.
// Long-press a row to fling it into the Compare tray (the product page has a plain button too).
import { addToCompare } from '../main.js';
import { PAGE, leaderboard, shelves } from '../api.js';
import { SORTS, esc } from '../lib.js';
import { errorBox, listLoading, loading, onLongPress, productRow, reducedMotion, shelfHref } from '../ui.js';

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
  const asked = query.get('sort');
  const state = {
    shelf,
    sort: Object.hasOwn(SORTS, asked ?? '') ? asked : meta.default_sort, // null: Ghee (no ranking)
    strict: query.get('strict') === '1',
    excludeRed: query.get('red') === '1',
    lowFat: query.get('lowfat') === '1',
  };
  const fromSearch = query.get('from') === 'search' && query.get('q');
  const searchAll = fromSearch
    ? `<p class="note from-search">Showing the ${esc(shelf)} shelf, ranked. Looking for one product?
        <a href="#/search?q=${encodeURIComponent(query.get('q'))}&amp;all=1">Search all products for “${esc(query.get('q'))}”</a></p>`
    : '';
  main.innerHTML = `<div class="wrap">${controls(meta, state)}${searchAll}
    <ol class="rows" id="board" style="margin-top:12px">${listLoading('the leaderboard')}</ol></div>`;
  const board = main.querySelector('#board');
  if (await fillBoard(board, state, meta)) wireLongPress(board);
}

// EU "low fat" claim: 3 g per 100 g, 1.5 g per 100 ml for drinks (sql/schema.sql leaderboard()).
const lowFatLimit = (meta) => (meta.is_liquid ? '1.5 g per 100 ml' : '3 g per 100 g');

function controls(meta, { shelf, sort, strict, excludeRed, lowFat }) {
  const href = (over) => {
    const q = new URLSearchParams({
      sort: sort ?? '', strict: strict ? '1' : '0', red: excludeRed ? '1' : '0', lowfat: lowFat ? '1' : '0', ...over,
    });
    return `${shelfHref(shelf)}?${q}`;
  };
  return `<p class="crumbs"><a href="#/">Home</a> <span aria-hidden="true">→</span> <span>${esc(meta.aisle)}</span></p>
    <div class="section-head" style="margin-top:8px">
      <h1 style="font-size:clamp(44px,12vw,72px)">${esc(shelf)}</h1>
      <span>${meta.is_liquid ? 'per 100 ml' : 'per 100 g'}</span>
    </div>
    <nav class="controls" aria-label="Sort">
      ${Object.entries(SORTS).map(([key, s]) => `<a class="chip" href="${href({ sort: key })}" aria-current="${key === sort}">
        ${esc(s.label)} ${s.better === 'higher' ? '↓ most' : '↑ least'}</a>`).join('')}
    </nav>
    <div class="controls">
      <a class="pill ${strict ? 'dark' : ''}" href="${href({ strict: strict ? '0' : '1' })}" aria-current="${strict}">Strict: hide unverified</a>
      <a class="pill ${excludeRed ? 'dark' : ''}" href="${href({ red: excludeRed ? '0' : '1' })}" aria-current="${excludeRed}">Hide red flags</a>
      <a class="pill ${lowFat ? 'dark' : ''}" href="${href({ lowfat: lowFat ? '0' : '1' })}" aria-current="${lowFat}"
        title="Only products with ${lowFatLimit(meta)} of fat or less. Unknown fat is hidden too.">Low fat · ≤${meta.is_liquid ? '1.5' : '3'} g</a>
    </div>
    <p class="note">Tip: long-press a product to drop it in the Compare tray (or use “+ Compare” on its page).</p>`;
}

/** Fill the ranked list; returns false when there is nothing to wire up. */
async function fillBoard(board, { shelf, sort, strict, excludeRed, lowFat }, meta) {
  if (!sort) {
    // DESIGN §7: e.g. Ghee, where every nutrient varies by under 1 g: a ranking would be noise
    board.innerHTML = '<li class="empty">This shelf has no default ranking: its products barely differ on any nutrient. Pick a sort above if you still want one.</li>';
    return false;
  }
  try {
    const rows = await leaderboard(shelf, sort, { strict, excludeRed, lowFat });
    const empty = lowFat
      ? `No product here has a known fat value of ${lowFatLimit(meta)} or less. Turn off “Low fat” to see the full shelf.`
      : 'Nothing left with these filters. Try turning one off.';
    board.innerHTML = rows.length
      ? rows.map((p, i) => productRow(p, { rank: i + 1, sort })).join('')
        + (rows.length === PAGE ? `<li class="note">Showing the first ${PAGE}. Search to find a specific product; its page shows its full rank.</li>` : '')
      : `<li class="empty">${esc(empty)}</li>`;
    return rows.length > 0;
  } catch (err) {
    board.innerHTML = `<li>${errorBox(err)}</li>`;
    return false;
  }
}

function wireLongPress(board) {
  board.querySelectorAll('.row').forEach((row) => {
    onLongPress(row, () => {
      navigator.vibrate?.(20);
      if (!reducedMotion()) row.classList.add('flying');
      setTimeout(() => {
        row.classList.remove('flying');
        addToCompare(row.dataset.code, row.dataset.label);
      }, reducedMotion() ? 0 : 420);
    });
  });
}
