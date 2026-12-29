// Building blocks of the Compare page. Each product keeps one "series" (colour + line style +
// number) everywhere: verdict card, fingerprint shape, table column. Colour is never the only cue.
import {
  FLAG_LABELS, NA, brandOf, relativeMaxes, shortLabel, NUTRIENTS, SORTS, doubtful, esc, fingerprint, formatValue,
  missingEverywhere, notRankedReason, perServing, winCounts, winners,
} from '../lib.js';
import { productHref } from '../ui.js';

export const SERIES = [
  { color: '#1B1035', dash: '', name: 'solid line' },
  { color: '#D6246E', dash: '9 5', name: 'dashed line' },
  { color: '#0E7C4A', dash: '2 5', name: 'dotted line' },
  { color: '#B45309', dash: '12 4 2 4', name: 'dash-dot line' },
];

/** Values on screen: per 100 g, or per serving (unknown serving size = N/A, never a guess). */
export const valuesOf = (list, perServingMode) => list.map((p) => ({
  ...Object.fromEntries(NUTRIENTS.map((n) => [
    n.field, perServingMode ? perServing(p[n.field], p.serving_quantity_g) : p[n.field],
  ])),
  dq_warnings: p.dq_warnings,
}));

/** One sticker card per product: rank on its shelf, nutrients won, flags. No invented score. */
export function verdictCards(list, values, ranks) {
  const counts = winCounts(values);
  const card = (p, i) => {
    const r = ranks[i];
    const why = notRankedReason(p);
    const rankText = why ? `Not ranked: ${why}`
      : r ? `#${Number(r.rank).toLocaleString('en-IN')} of ${Number(r.ranked).toLocaleString('en-IN')} on ${esc(p.category)} · ${esc(SORTS[r.sort].label.toLowerCase())}`
        : 'Not ranked on its shelf';
    const red = p.red_flags?.length ?? 0;
    const unknown = p.unknown_flags?.length ?? 0;
    return `<li class="verdict" style="--series:${SERIES[i].color}">
      <span class="series-badge" aria-hidden="true">${i + 1}</span>
      <button type="button" class="verdict-x" data-remove="${esc(p.code)}" aria-label="Remove ${esc(shortLabel(p))} from the comparison">✕</button>
      <a class="verdict-name ${brandOf(p) ? 'is-brand' : ''}" href="${productHref(p.code)}">${esc(brandOf(p) ?? p.name)}</a>
      ${brandOf(p) ? `<span class="verdict-brand">${esc(p.name)}</span>` : ''}
      <span class="verdict-line">${rankText}</span>
      <span class="verdict-line">${counts[i].of ? `♛ best on ${counts[i].wins} of ${counts[i].of}` : 'No nutrient to compare'}</span>
      <span class="verdict-line"><b class="${red ? 'red-text' : ''}">${red} red flag${red === 1 ? '' : 's'}</b>${unknown ? ` · ${unknown} unverified` : ' · all checks verified'}</span>
    </li>`;
  };
  return `<ol class="verdicts" aria-label="Summary per product">${list.map(card).join('')}</ol>`;
}

/** Every product's nutrient fingerprint on one chart. Tap a name to bring its shape forward. */
export function overlay(list) {
  const rim = fingerprint({});
  const ring = rim.spokes.map((s) => `${s.tipX},${s.tipY}`).join(' ');
  const maxes = relativeMaxes(list);
  const shapes = list.map((p, i) => {
    const fp = fingerprint(p, { maxes });
    return `<polygon class="ov-shape" data-series="${i}" points="${fp.points}" fill="${SERIES[i].color}"
      fill-opacity="0.10" stroke="${SERIES[i].color}" stroke-width="3" stroke-dasharray="${SERIES[i].dash}" stroke-linejoin="round"></polygon>`;
  }).join('');
  const labels = rim.spokes.map((s) => `<text x="${s.labelX}" y="${s.labelY + 4}" text-anchor="middle">${esc(s.label.toUpperCase())}</text>`).join('');
  const legend = list.map((p, i) => `<button type="button" class="legend" data-series="${i}" aria-pressed="false" style="--series:${SERIES[i].color}">
      <svg width="28" height="10" aria-hidden="true"><line x1="1" y1="5" x2="27" y2="5" stroke="${SERIES[i].color}" stroke-width="3" stroke-dasharray="${SERIES[i].dash}"></line></svg>
      ${i + 1} · ${esc(brandOf(p) ?? p.name)}</button>`).join('');
  const describe = list.map((p, i) => `${i + 1}: ${SERIES[i].name}`).join(', ');
  return `<section class="overlay-card" aria-labelledby="ov-h">
    <h2 id="ov-h" class="ov-title">Nutrient shapes</h2>
    <p class="note">Each spoke is scaled to the highest value among these products, so the shapes show who has more of what. Reaching out on protein and fibre is good; on sugar, sodium and fat it is bad. A missing value sits at the centre.</p>
    <svg class="ov" viewBox="-24 -16 248 232" role="img" aria-label="Fingerprints overlaid, ${esc(describe)}. Same numbers as the table below.">
      <polygon points="${ring}" fill="#FFF6D6" stroke="#E8DDB5" stroke-width="1.5"></polygon>
      ${rim.spokes.map((s) => `<line x1="100" y1="100" x2="${s.tipX}" y2="${s.tipY}" stroke="#E8DDB5" stroke-width="1.5"></line>`).join('')}
      <g class="ov-shapes">${shapes}</g>${labels}
    </svg>
    <div class="legends">${legend}</div>
  </section>`;
}

const DIRECTION = { higher: '↑ more is better', lower: '↓ less is better' };

/** The nutrient table: direction on every row, the nutrient the shelf ranks by starred, empty rows folded. */
export function nutrientTable(list, values, keyField) {
  const best = winners(values);
  const gone = new Set(missingEverywhere(values).map((n) => n.field));
  const rows = NUTRIENTS.filter((n) => !gone.has(n.field)).map((n) => {
    const max = Math.max(...values.map((v) => Number(v[n.field]) || 0), 0);
    const cells = values.map((v, i) => {
      const shown = formatValue(v[n.field], n.unit);
      const isBest = best[n.field] === i;
      const width = shown === NA || !max ? 0 : Math.max((Number(v[n.field]) / max) * 100, 2);
      const doubt = doubtful(v, n.field) ? ' <small>(doubtful)</small>' : '';
      const bar = shown === NA ? '' : `<div class="bar ${isBest ? 'best' : ''} ${n.better ? '' : 'neutral'}" style="width:${width}%;--series:${SERIES[i].color}" aria-hidden="true"></div>`;
      return `<td>${isBest ? '<span class="crown" aria-label="best">♛ </span>' : ''}${esc(shown)}${doubt}${bar}</td>`;
    }).join('');
    const key = n.field === keyField;
    return `<tr class="${key ? 'key-row' : ''} ${n.parent ? 'sub-row' : ''}"><th scope="row">${esc(n.label)}
      <small>${n.better ? DIRECTION[n.better] : 'for reference'}</small>${key ? '<small class="key-tag">★ sets the shelf rank</small>' : ''}</th>${cells}</tr>`;
  }).join('');
  const flags = list.map((p) => `<td>${flagCell(p)}</td>`).join('');
  const head = list.map((p, i) => `<th scope="col"><span class="series-badge small" style="--series:${SERIES[i].color}" aria-hidden="true">${i + 1}</span> <span class="${brandOf(p) ? 'is-brand' : ''}">${esc(brandOf(p) ?? p.name)}</span>${brandOf(p) ? `<small class="col-sub">${esc(p.name)}</small>` : ''}</th>`).join('');
  return `<table class="compare-table">
      <thead><tr><th scope="col"><span class="sr-only">Nutrient</span></th>${head}</tr></thead>
      <tbody>${rows}<tr><th scope="row">Flags <small>7 health checks</small></th>${flags}</tr></tbody>
    </table>
    ${gone.size ? `<p class="note">Not on any of these labels: ${[...gone].map((f) => esc(NUTRIENTS.find((n) => n.field === f).label.toLowerCase())).join(', ')}.</p>` : ''}`;
}

function flagCell(p) {
  const red = (p.red_flags ?? []).map((f) => `<span class="badge red">${esc(FLAG_LABELS[f] ?? f)}</span>`).join(' ');
  const unknown = p.unknown_flags ?? [];
  const more = unknown.length
    ? `<details class="unverified"><summary>${unknown.length} unverified</summary>${unknown.map((f) => esc(FLAG_LABELS[f] ?? f)).join(', ')}</details>`
    : '';
  return red || more ? `${red}${more}` : '<span class="badge good">All clear</span>';
}

/** Search box to add a product without leaving Compare (up to 4). */
export function addBox(count) {
  if (count >= 4) return '<p class="note">Compare holds up to 4 products. Remove one to add another.</p>';
  return `<section class="add-box" aria-labelledby="add-h">
    <h2 id="add-h" class="ov-title">${count ? 'Add a product' : 'Pick products to compare'}</h2>
    <form class="searchbar" id="add-form" role="search">
      <label><span class="sr-only">Search a product to add</span>
        <input name="q" type="search" placeholder="Search by name, brand or barcode" autocomplete="off"></label>
      <button class="btn primary" type="submit">Search</button>
    </form>
    <ul class="rows" id="add-results" aria-live="polite" style="margin-top:12px"></ul>
  </section>`;
}

/** Which nutrient sets the shelf rank: the shared shelf's default sort, if all are on one shelf. */
export function keyFieldFor(list, shelves) {
  const cats = new Set(list.map((p) => p.category));
  if (cats.size !== 1) return null;
  const sort = shelves.find((c) => c.category === list[0].category)?.default_sort;
  return sort ? SORTS[sort].field : null;
}

