// Pure helpers: no DOM, no network. Everything here is unit-tested (tests/unit).

export const NA = 'N/A';

// The four leaderboard sorts (DESIGN §7). `better` is the direction a healthier product moves.
export const SORTS = {
  protein_desc: { field: 'protein_100g', label: 'Protein', unit: 'g', better: 'higher' },
  fibre_desc: { field: 'fiber_100g', label: 'Fibre', unit: 'g', better: 'higher' },
  sugar_asc: { field: 'sugars_100g', label: 'Sugar', unit: 'g', better: 'lower' },
  sodium_asc: { field: 'sodium_mg_100g', label: 'Sodium', unit: 'mg', better: 'lower' },
};

// The nutrients shown on product and compare screens, in display order.
export const NUTRIENTS = [
  { field: 'protein_100g', label: 'Protein', unit: 'g', better: 'higher' },
  { field: 'sugars_100g', label: 'Sugar', unit: 'g', better: 'lower' },
  { field: 'sodium_mg_100g', label: 'Sodium', unit: 'mg', better: 'lower' },
  { field: 'sat_fat_100g', label: 'Sat fat', unit: 'g', better: 'lower' },
  { field: 'fiber_100g', label: 'Fibre', unit: 'g', better: 'higher' },
  { field: 'kcal_100g', label: 'Energy', unit: 'kcal', better: null },
];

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
const DOUBT = { sugars_100g: 'implausible_low_sugar', sodium_mg_100g: 'implausible_low_sodium' };

/** True when the pipeline flagged this product's value for `field` as implausible. */
export const doubtful = (product, field) => Boolean(DOUBT[field] && product?.dq_warnings?.includes(DOUBT[field]));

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

// ---------------------------------------------------------------------------- fingerprint

// Five spokes, each scaled to a fixed "a lot" so shapes are comparable across products.
// Solids use these; liquids halve the red-flag spokes (per-100 ml thresholds, DESIGN §6.3).
export const FINGERPRINT_AXES = [
  { field: 'protein_100g', label: 'Protein', max: 40 },
  { field: 'fiber_100g', label: 'Fibre', max: 12 },
  { field: 'sugars_100g', label: 'Sugar', max: 45 },
  { field: 'sodium_mg_100g', label: 'Sodium', max: 1200 },
  { field: 'sat_fat_100g', label: 'Sat fat', max: 10 },
];

const R = 80;
const C = 100;

/**
 * Geometry of a product's nutrient fingerprint. Unknown values are reported, not drawn as 0:
 * their spoke gets a hollow "?" marker at the centre ring instead (unknown is not "none").
 */
export function fingerprint(product, { liquid = false } = {}) {
  const spokes = FINGERPRINT_AXES.map((axis, i) => {
    const angle = -Math.PI / 2 + (i * 2 * Math.PI) / FINGERPRINT_AXES.length;
    const max = liquid && axis.field !== 'protein_100g' && axis.field !== 'fiber_100g' ? axis.max / 2 : axis.max;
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
