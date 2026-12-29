// Pure helpers: no DOM, no network. Everything here is unit-tested (tests/unit).

export const NA = 'N/A';

// The leaderboard sorts (DESIGN §7). `better` is the direction a healthier product moves.
// Several can be combined: the 1st decides, the 2nd breaks ties on the 1st, and so on.
export const SORTS = {
  kcal_asc: { field: 'kcal_100g', label: 'Energy', unit: 'kcal', better: 'lower' },
  protein_desc: { field: 'protein_100g', label: 'Protein', unit: 'g', better: 'higher' },
  fibre_desc: { field: 'fiber_100g', label: 'Fibre', unit: 'g', better: 'higher' },
  sugar_asc: { field: 'sugars_100g', label: 'Sugar', unit: 'g', better: 'lower' },
  sodium_asc: { field: 'sodium_mg_100g', label: 'Sodium', unit: 'mg', better: 'lower' },
  fat_asc: { field: 'fat_100g', label: 'Fat', unit: 'g', better: 'lower' },
};
export const MAX_SORTS = 6;

/** "protein_desc,fat_asc" -> ['protein_desc', 'fat_asc']: known keys only, no repeats, at most 6. */
export function parseSorts(text) {
  const keys = String(text ?? '').split(',').map((k) => k.trim()).filter((k) => Object.hasOwn(SORTS, k));
  return [...new Set(keys)].slice(0, MAX_SORTS);
}

/**
 * A tap on a sort chip. While the page shows its DEFAULT order (`implicit`), the first tap
 * replaces it; after that each tap adds a tie-breaker, and tapping an active sort removes it.
 */
export function toggleSort(sorts, key, { implicit = false } = {}) {
  if (implicit) return [key];
  if (sorts.includes(key)) return sorts.filter((k) => k !== key);
  return [...sorts, key].slice(0, MAX_SORTS);
}

// The nutrients shown on product and compare screens, in display order.
// Label order, like a printed nutrition panel. `parent` nests a row under its total
// (sugar and fibre are part of carbs, trans fat is part of fat) on the product page and Compare.
export const NUTRIENTS = [
  { field: 'kcal_100g', label: 'Energy', unit: 'kcal', better: null },
  { field: 'protein_100g', label: 'Protein', unit: 'g', better: 'higher' },
  { field: 'carbs_100g', label: 'Carbs', unit: 'g', better: null },
  { field: 'sugars_100g', label: 'Sugar', unit: 'g', better: 'lower', parent: 'carbs_100g' },
  { field: 'fiber_100g', label: 'Fibre', unit: 'g', better: 'higher', parent: 'carbs_100g' },
  { field: 'fat_100g', label: 'Fat', unit: 'g', better: 'lower' },
  { field: 'trans_fat_100g', label: 'Trans fat', unit: 'g', better: 'lower', parent: 'fat_100g' },
  { field: 'sodium_mg_100g', label: 'Sodium', unit: 'mg', better: 'lower' },
];

/**
 * Share of energy from protein, carbs and fat (4 / 4 / 9 kcal per g), in whole percent summing
 * to 100; null when any of the three is missing or doubtful (no guessed split).
 */
export function energySplit(p) {
  const parts = [['protein_100g', 4], ['carbs_100g', 4], ['fat_100g', 9]];
  if (parts.some(([f]) => isMissing(p?.[f]) || doubtful(p, f))) return null;
  const kcal = parts.map(([f, k]) => Number(p[f]) * k);
  const total = kcal.reduce((a, b) => a + b, 0);
  if (!(total > 0)) return null;
  const pct = kcal.map((v) => Math.round((v / total) * 100));
  pct[pct.indexOf(Math.max(...pct))] += 100 - pct.reduce((a, b) => a + b, 0); // rounding lands on the largest
  return { protein: pct[0], carbs: pct[1], fat: pct[2] };
}

export const FLAG_LABELS = {
  high_sugar: 'High sugar',
  high_sodium: 'High sodium',
  high_sat_fat: 'High sat fat',
  ultra_processed: 'Ultra-processed',
  contains_palm_oil: 'Palm oil',
  contains_trans_fat: 'Trans fat',
  high_additives: '5+ additives',
  high_fibre: 'High fibre',
  source_of_fibre: 'Source of fibre',
};

const isMissing = (v) => v === null || v === undefined || v === '' || !Number.isFinite(Number(v));

// Gold flags a label value it can't trust (honey at 0.9 g sugar, instant noodles at 0 mg sodium).
// Such a value is shown with a warning but is never "best", never ranked and never drawn as real.
const DOUBT = {
  sugars_100g: ['implausible_low_sugar'],
  sodium_mg_100g: ['implausible_low_sodium', 'implausible_high_sodium'], // 0 mg noodles; 50,000 mg curd
};

/** The label's energy can't be right: too little for its shelf (per-serving numbers typed as per
 *  100 g, or the wrong shelf), or less than its own macros hold (MACROS_EXCEED_ENERGY comes with
 *  it then). Every value on the label is doubtful, and it is never ranked. */
export const LOW_ENERGY = 'implausible_energy_density';
export const MACROS_EXCEED_ENERGY = 'macros_exceed_energy';

/** Why a product holds no rank of its own, or null if it's ranked. A per-serving label in a
 *  family would otherwise show the family's rank next to "isn't ranked" (M6 review). */
export const notRankedReason = (p) =>
  p.is_incomplete ? 'label incomplete'
    : p.dq_warnings?.includes(MACROS_EXCEED_ENERGY) ? "calories don't add up"
      : p.dq_warnings?.includes(LOW_ENERGY) ? 'numbers look per serving'
        : null;

/** True when the pipeline flagged this product's value for `field` as implausible. */
export const doubtful = (product, field) => Boolean(
  product?.dq_warnings?.includes(LOW_ENERGY) || DOUBT[field]?.some((w) => product?.dq_warnings?.includes(w)),
);

/**
 * One sort key as a number where SMALLER is better; null = unknown (missing, or doubtful when
 * `trusted`). Mirrors sort_value() in sql/schema.sql, so search sorts like the leaderboards.
 * One difference: a per-serving label (LOW_ENERGY) is doubtful on every field here, while SQL
 * never needs that because shelf_ranking drops such rows before sorting.
 */
export function sortValue(product, key, trusted = true) {
  const s = SORTS[key];
  const v = product?.[s.field];
  if (isMissing(v) || (trusted && doubtful(product, s.field))) return null;
  return s.better === 'higher' ? -Number(v) : Number(v);
}

const nullsLast = (a, b) => (a === b ? 0 : a === null ? 1 : b === null ? -1 : a - b);

/** Rows ordered by several sort keys in priority order (search results). Stable: equal rows
 *  keep their incoming order, which for search is best match first. */
export function sortRows(rows, sorts) {
  return rows
    .map((row, i) => ({ row, i }))
    .sort((a, b) => {
      for (const k of sorts) {
        const c = nullsLast(sortValue(a.row, k), sortValue(b.row, k))
          || nullsLast(sortValue(a.row, k, false), sortValue(b.row, k, false)); // doubtful before missing
        if (c) return c;
      }
      return a.i - b.i;
    })
    .map(({ row }) => row);
}

/** Search results span shelves: default to the sort of the shelf most of them sit on
 *  (every shelf opens on lowest calories). Lowest calories when nothing is on a ranked shelf. */
export function searchDefaultSort(rows, shelves) {
  const counts = new Map();
  for (const r of rows) if (r.category && r.category !== 'Other') counts.set(r.category, (counts.get(r.category) ?? 0) + 1);
  let best = null;
  for (const [cat, n] of counts) if (!best || n > counts.get(best)) best = cat; // ties: first seen
  return shelves.find((s) => s.category === best)?.default_sort ?? 'kcal_asc';
}

/** A nutrient value for display. Missing is "N/A", never 0 (CLAUDE.md rule 2). */
export function formatValue(value, unit = '') {
  if (isMissing(value)) return NA;
  const n = Number(value);
  const abs = Math.abs(n);
  const digits = unit === 'mg' || unit === 'kcal' || abs >= 100 ? 0 : abs >= 10 ? 1 : abs >= 1 ? 1 : 2;
  const text = n.toLocaleString('en-IN', { maximumFractionDigits: digits, minimumFractionDigits: 0 });
  return unit ? `${text} ${unit}` : text;
}

/** Per-serving value from a per-100 g value; N/A when either side is unknown. */
export function perServing(value100, servingGrams) {
  if (isMissing(value100) || isMissing(servingGrams) || Number(servingGrams) <= 0) return null;
  return (Number(value100) * Number(servingGrams)) / 100;
}

/**
 * Digits-only barcode, or null. DESIGN §11: 8, 12, 13 and 14 digits are valid; the server tries
 * the 12- and 13-digit forms of a UPC-A, so nothing is padded here.
 */
export function normalizeBarcode(input) {
  const digits = String(input ?? '').replace(/\D/g, '');
  return [8, 12, 13, 14].includes(digits.length) ? digits : null;
}

/** True when a search box holds a barcode rather than words. */
export const looksLikeBarcode = (q) => /^\s*\d[\d\s-]{4,}\d\s*$/.test(String(q ?? ''));

/**
 * The brand people recognise on the shelf: the first of OFF's comma-separated brands
 * ("Maggi, Nestlé" -> "Maggi"), or null. Shown as the headline, the product name under it.
 */
export function brandOf(product) {
  const first = String(product?.brand ?? '').split(',')[0].trim();
  return first || null;
}

/** "Yogabar · High Protein Oats": the short label for trays, legends and aria text. */
export const shortLabel = (p) => (brandOf(p) ? `${brandOf(p)} · ${p.name}` : p.name);

// Everyday words for shelves whose names don't contain them.
export const SHELF_SYNONYMS = {
  dahi: 'Curd', chaas: 'Buttermilk', ketchup: 'Ketchup & Tomato Sauces', mayo: 'Mayonnaise & Dips',
  'cold drink': 'Soft Drinks', soda: 'Soft Drinks', cola: 'Soft Drinks', 'energy drink': 'Energy Drinks',
  bhujia: 'Namkeen', 'soy sauce': 'Soy & Chilli Sauces', achar: 'Pickles', 'gainer': 'Mass Gainers',
};

/** M7c: shelves split into finer types (products.subtype). Order = chip order on the shelf. */
export const SUBTYPES = { 'Protein Powders': ['Whey', 'Plant', 'Casein', 'Yeast'] };
const SUBTYPE_SYNONYMS = {
  whey: 'Whey', 'whey protein': 'Whey', 'whey isolate': 'Whey',
  'plant protein': 'Plant', 'vegan protein': 'Plant', 'pea protein': 'Plant',
  casein: 'Casein', 'casein protein': 'Casein',
  'yeast protein': 'Yeast',
};

/** "whey protein" -> { shelf: 'Protein Powders', sub: 'Whey' }; null when the words name no subtype.
 *  ("protein powder" names the whole shelf: matchShelf handles it.) */
export function matchSubtype(query, shelves) {
  const sub = SUBTYPE_SYNONYMS[words(query).join(' ')];
  if (!sub) return null;
  const shelf = Object.keys(SUBTYPES).find((s) => SUBTYPES[s].includes(sub));
  return shelves.some((s) => s.category === shelf) ? { shelf, sub } : null;
}

const singular = (w) => (w.length > 3 && w.endsWith('s') && !w.endsWith('ss') ? w.slice(0, -1) : w); // juices -> juice, oats -> oat
const words = (text) => String(text).toLowerCase().replace(/&/g, ' ').split(/[^a-z]+/)
  .filter((w) => w && w !== 'and').map(singular);

/**
 * The shelf a search means, or null. "oats" -> Oats, "chips" -> Chips & Nachos, "dahi" -> Curd.
 * An exact shelf name wins ("butter" -> Butter, not Peanut & Nut Butters); a word that names
 * several shelves ("protein") is ambiguous and stays a product search.
 */
export function matchShelf(query, shelves) {
  const q = words(query);
  if (!q.length || q.length > 3) return null;
  const ranked = shelves.filter((s) => s.category !== 'Other');
  const key = q.join(' ');
  const synonym = SHELF_SYNONYMS[key];
  if (synonym && ranked.some((s) => s.category === synonym)) return synonym;
  const exact = ranked.find((s) => words(s.category).join(' ') === key);
  if (exact) return exact.category;
  const partial = ranked.filter((s) => q.every((w) => words(s.category).includes(w)));
  return partial.length === 1 ? partial[0].category : null;
}

/** Escape untrusted text (product names come from Open Food Facts volunteers). */
export function esc(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

/** Winner per nutrient: index of the best known, trusted value, or -1 (doubtful never wins). */
export function winners(products) {
  const out = {};
  for (const n of NUTRIENTS) {
    if (!n.better) continue;
    let best = -1;
    const usable = (p) => !isMissing(p[n.field]) && !doubtful(p, n.field);
    products.forEach((p, i) => {
      const v = p[n.field];
      if (!usable(p)) return;
      if (best === -1) best = i;
      else {
        const b = Number(products[best][n.field]);
        if (n.better === 'higher' ? Number(v) > b : Number(v) < b) best = i;
      }
    });
    // a tie on the best value crowns nobody: a crown must mean "better than the others"
    const bestValue = best === -1 ? null : Number(products[best][n.field]);
    const ties = products.filter((p) => usable(p) && Number(p[n.field]) === bestValue);
    out[n.field] = ties.length > 1 ? -1 : best;
  }
  return out;
}

/**
 * Per product: how many nutrients it wins, out of how many had a winner at all. A nutrient with
 * no usable value, or a tie, crowns nobody and isn't counted (no free wins for missing data).
 */
export function winCounts(products) {
  const best = winners(products);
  const decided = Object.values(best).filter((i) => i >= 0).length;
  return products.map((_, i) => ({ wins: Object.values(best).filter((w) => w === i).length, of: decided }));
}

/** Nutrients that no compared product reports: shown once as a note, not as empty rows. */
export function missingEverywhere(products) {
  return NUTRIENTS.filter((n) => products.every((p) => isMissing(p[n.field]))).map((n) => n);
}

// ---------------------------------------------------------------------------- fingerprint

// Five spokes, each scaled to a fixed "a lot" (about 2x the solid "high" level) so shapes are
// comparable across products. Solids use these; liquids halve the "less is better" spokes
// (per-100 ml thresholds, DESIGN §6.3). Fat: 2x the UK front-of-pack "high" of 17.5 g/100 g.
export const FINGERPRINT_AXES = [
  { field: 'protein_100g', label: 'Protein', max: 40 },
  { field: 'fiber_100g', label: 'Fibre', max: 12 },
  { field: 'sugars_100g', label: 'Sugar', max: 45 },
  { field: 'sodium_mg_100g', label: 'Sodium', max: 1200 },
  { field: 'fat_100g', label: 'Fat', max: 35 },
];

const R = 80;
const C = 100;

/**
 * Geometry of a product's nutrient fingerprint. Unknown values are reported, not drawn as 0:
 * their spoke gets a hollow "?" marker at the centre ring instead (unknown is not "none").
 */
export function fingerprint(product, { liquid = false, maxes = null } = {}) {
  const spokes = FINGERPRINT_AXES.map((axis, i) => {
    const angle = -Math.PI / 2 + (i * 2 * Math.PI) / FINGERPRINT_AXES.length;
    const fixed = liquid && axis.field !== 'protein_100g' && axis.field !== 'fiber_100g' ? axis.max / 2 : axis.max;
    const max = maxes?.[axis.field] || fixed; // Compare scales each spoke to the products shown
    const raw = product?.[axis.field];
    const known = !isMissing(raw) && !doubtful(product, axis.field); // doubtful is drawn as unknown
    const share = known ? Math.min(Math.max(Number(raw) / max, 0), 1) : 0;
    const r = Math.max(share, 0.05) * R; // a hair above 0 so the shape never collapses
    return {
      ...axis,
      known,
      value: known ? Number(raw) : null,
      share,
      x: round(C + r * Math.cos(angle)),
      y: round(C + r * Math.sin(angle)),
      tipX: round(C + R * Math.cos(angle)),
      tipY: round(C + R * Math.sin(angle)),
      labelX: round(C + (R + 14) * Math.cos(angle)),
      labelY: round(C + (R + 14) * Math.sin(angle)),
    };
  });
  return { spokes, points: spokes.map((s) => `${s.x},${s.y}`).join(' ') };
}

const round = (n) => Math.round(n * 10) / 10;

/**
 * Per-spoke scale for comparing: the highest trusted value among these products, so their shapes
 * differ visibly (on the fixed scales every paneer is the same thin protein spike). A spoke no
 * product reports keeps its fixed scale.
 */
export function relativeMaxes(products) {
  return Object.fromEntries(FINGERPRINT_AXES.map((a) => {
    const known = products.filter((p) => !isMissing(p[a.field]) && !doubtful(p, a.field)).map((p) => Number(p[a.field]));
    const top = known.length ? Math.max(...known) : 0;
    return [a.field, top > 0 ? top : null];
  }));
}
