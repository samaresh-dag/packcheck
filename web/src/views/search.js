// Text or barcode search. A word that names a shelf ("oats", "chips") opens that shelf's
// leaderboard; a barcode with exactly one match goes straight to the product. Results are
// sorted like a leaderboard (same sort chips, combinable), but never numbered: they span
// shelves, and PackCheck only ranks within one shelf (CLAUDE.md rule 1).
import { addToCompare } from '../main.js';
import { search, shelves } from '../api.js';
import {
  esc, looksLikeBarcode, matchShelf, matchSubtype, normalizeBarcode, parseSorts, searchDefaultSort, sortRows,
} from '../lib.js';
import { errorBox, loading, notFoundText, productRow, sortChips, wireLongPress } from '../ui.js';

export async function render(main, { query }) {
  const q = (query.get('q') ?? '').trim();
  const asCode = looksLikeBarcode(q) ? normalizeBarcode(q) : null;
  if (q && !looksLikeBarcode(q) && query.get('all') !== '1' && (await openShelf(q))) return;
  main.innerHTML = `<div class="wrap">
    <h1 class="sr-only">Search</h1>
    <form class="searchbar" role="search" style="margin-top:24px">
      <label><span class="sr-only">Search products or type a barcode</span>
        <input name="q" type="search" value="${esc(q)}" placeholder="Paneer, Maggi, oats, or a barcode" enterkeyhint="search"></label>
      <button class="btn primary" type="submit">Search</button>
    </form>
    <div id="results">${q ? loading('results') : ''}</div>
  </div>`;
  main.querySelector('form').addEventListener('submit', (e) => {
    e.preventDefault();
    const next = new FormData(e.target).get('q')?.toString().trim();
    if (next) location.hash = `#/search?q=${encodeURIComponent(next)}`;
  });
  if (!q) return;
  const out = main.querySelector('#results');
  if (looksLikeBarcode(q) && !asCode) {
    out.innerHTML = `<div class="empty">“${esc(q)}” isn't a valid barcode: they have 8, 12, 13 or 14 digits.</div>`;
    return;
  }
  try {
    const rows = await search(asCode ?? q);
    if (asCode && rows.length === 1) {
      location.replace(`#/p/${encodeURIComponent(rows[0].code)}`);
      return;
    }
    if (!rows.length) {
      out.innerHTML = `<div class="empty" role="status">${asCode ? notFoundText(asCode) : `Nothing found for “${esc(q)}”. Try a shorter word or the brand name.`}</div>`;
      return;
    }
    out.innerHTML = await results(q, rows, query.get('sort'));
    wireLongPress(out.querySelector('ol.rows'), addToCompare);
  } catch (err) {
    out.innerHTML = errorBox(err);
  }
}

/** The sorted result list. `asked`: 'best' (relevance), a sort list, or nothing (default). */
async function results(q, rows, asked) {
  const best = asked === 'best';
  const explicit = best ? [] : parseSorts(asked);
  let sorts = explicit;
  if (!best && !sorts.length) {
    let cats = [];
    try { cats = await shelves(); } catch { /* no shelf list: protein, below */ }
    sorts = [searchDefaultSort(rows, cats)];
  }
  // all=1: stay on search even when the words name a shelf ("paneer")
  const hrefFor = (next) => `#/search?q=${encodeURIComponent(q)}&all=1&sort=${next.length ? next.join(',') : 'best'}`;
  const shown = best ? rows : sortRows(rows, sorts);
  return `<p class="note" role="status">${rows.length} result${rows.length > 1 ? 's' : ''} for “${esc(q)}”${
      rows.length === 50 ? ' (the 50 best matches)' : ''}</p>
    ${sortChips(sorts, hrefFor, { implicit: !explicit.length, bestMatch: { href: hrefFor([]), active: best } })}
    <p class="note">Tip: long-press a product to drop it in the Compare tray.</p>
    <ol class="rows" style="margin-top:10px">${shown.map((p) => productRow(p, best ? {} : { sorts })).join('')}</ol>`;
}

/** "oats" means the Oats leaderboard. Returns true when it navigated there. */
async function openShelf(q) {
  let shelf = null;
  let sub = null;
  try {
    const all = await shelves();
    ({ shelf, sub } = matchSubtype(q, all) ?? { shelf: matchShelf(q, all), sub: null });
  } catch {
    return false; // shelves unavailable: fall back to a plain product search
  }
  if (!shelf) return false;
  const subPart = sub ? `sub=${encodeURIComponent(sub)}&` : ''; // "whey protein": the Whey chip
  location.replace(`#/shelf/${encodeURIComponent(shelf)}?${subPart}from=search&q=${encodeURIComponent(q)}`);
  return true;
}
