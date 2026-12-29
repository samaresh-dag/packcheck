import { readFileSync } from 'node:fs';

// A fake Supabase REST API for browser tests. Rows mirror real Gold data (Paneer shelf, Dec 2026)
// so the screens are exercised with the same shapes and edge cases: missing values, unknown
// flags, an incomplete label, an implausible-sodium noodle.
export const API = 'http://mock.supabase.test';
export const KEY = 'test-anon-key';

const base = {
  aisle: 'Dairy', category: 'Paneer', category_source: 'off_tag', is_liquid: false,
  red_flags: [], unknown_flags: [], good_flags: [], dq_warnings: [], is_incomplete: false,
  fiber_100g: null, sat_fat_100g: null, fat_100g: null, trans_fat_100g: null, kcal_100g: null, serving_size: null, serving_quantity_g: null,
  countries: ['en:india'], data_source: 'openfoodfacts', is_active: true,
  family_id: null, family_size: 1, is_family_rep: true,
};

export const PRODUCTS = [
  { ...base, code: '8906000000013', name: 'High Protein Paneer', brand: 'Farm Connect', protein_100g: 31,
    sugars_100g: null, sodium_mg_100g: null, kcal_100g: 173,
    unknown_flags: ['high_sugar', 'high_sodium', 'high_sat_fat', 'ultra_processed', 'contains_palm_oil', 'contains_trans_fat', 'high_additives'] },
  { ...base, code: '8906000000020', name: 'Paneer Low Fat', brand: 'Namdharis', protein_100g: 28.11,
    sugars_100g: 5.6, sodium_mg_100g: null, sat_fat_100g: 2, kcal_100g: 174,
    unknown_flags: ['high_sodium', 'ultra_processed', 'contains_palm_oil', 'high_additives'] },
  { ...base, code: '8906000000037', name: 'High Protein Paneer', brand: 'iD', protein_100g: 28,
    sugars_100g: 0, sodium_mg_100g: 122.4, sat_fat_100g: 2.5, fiber_100g: 0.058825, kcal_100g: 163,
    serving_size: '1 piece (100 g)', serving_quantity_g: 50, family_id: '8906000000037', family_size: 2 },
  { ...base, code: '8906000000068', name: 'High Protein Paneer 500g', brand: 'iD', protein_100g: 28,
    sugars_100g: 0, sodium_mg_100g: 122.4, sat_fat_100g: 2.5, fiber_100g: 0.058825, kcal_100g: 163,
    family_id: '8906000000037', family_size: 2, is_family_rep: false },
  { ...base, code: '8906000000044', name: 'High Protein Paneer', brand: 'Akshayakalpa', protein_100g: 28,
    sugars_100g: 0.5, sodium_mg_100g: 31.6, sat_fat_100g: 7.66, fiber_100g: 0, kcal_100g: 213,
    red_flags: ['high_sat_fat'], unknown_flags: ['contains_trans_fat'],
    category_source: 'cap_reroute' }, // as if a fat cap had moved it here (badge test)
  { ...base, code: '8906000000051', name: 'Mystery Paneer', brand: null, protein_100g: null,
    sugars_100g: null, sodium_mg_100g: null, is_incomplete: true,
    unknown_flags: ['high_sugar', 'high_sodium'] },
  { ...base, code: '0012345678905', name: '<img src=x onerror=alert(1)> Masala Noodles', brand: 'Wai Wai',
    aisle: 'Breakfast & Staples', category: 'Noodles', protein_100g: 10, sugars_100g: 2.3,
    sodium_mg_100g: 0, sat_fat_100g: 9.3, kcal_100g: 484, red_flags: ['high_sat_fat'],
    unknown_flags: ['high_sodium'], dq_warnings: ['implausible_low_sodium'],
    category_source: 'llm' }, // no rule placed it; an LLM picked the shelf (M7c badge test)
  { ...base, code: '8901058000017', name: 'Atta Noodles', brand: 'Maggi', aisle: 'Breakfast & Staples',
    category: 'Noodles', protein_100g: 9, sugars_100g: 2, sodium_mg_100g: 900, kcal_100g: 400,
    red_flags: ['high_sodium'], family_id: '8901058000017', family_size: 2 },
  // an older label of the same noodles typed per serving: in the family, never ranked itself
  { ...base, code: '8901058000024', name: 'Atta Noodles', brand: 'Maggi', aisle: 'Breakfast & Staples',
    category: 'Noodles', protein_100g: 2.3, sugars_100g: 0.5, sodium_mg_100g: 230, kcal_100g: 100,
    unknown_flags: ['high_sugar', 'high_sodium', 'high_sat_fat'], dq_warnings: ['implausible_energy_density'],
    family_id: '8901058000017', family_size: 2, is_family_rep: false },
  // 90 g protein is 360 kcal, but the label says 20: contradicts itself, never ranked
  { ...base, code: '8906100000005', name: 'Mislabelled Whey', brand: 'Test', aisle: 'Protein & Fitness',
    category: 'Protein Powders', protein_100g: 90, carbs_100g: 5, fat_100g: 1, kcal_100g: 20,
    unknown_flags: ['high_sugar', 'high_sodium', 'high_sat_fat', 'contains_trans_fat'],
    dq_warnings: ['implausible_energy_density', 'macros_exceed_energy'], is_family_rep: false },
  { ...base, code: '8901000000099', name: 'Cow Ghee', brand: 'Amul', category: 'Ghee',
    protein_100g: 0, carbs_100g: 0, sugars_100g: 0, sodium_mg_100g: 0, sat_fat_100g: 60, fat_100g: 99.7, trans_fat_100g: 2.5,
    kcal_100g: 897, red_flags: ['high_sat_fat', 'contains_trans_fat'] },
  // M7c: Protein Powders with a protein source (subtype); one source unknown
  ...[['8906100000001', 'Raw Whey Isolate', 'Whey', 90], ['8906100000002', 'Pea Protein', 'Plant', 80],
    ['8906100000003', 'Fermented Yeast Protein', 'Yeast', 78], ['8906100000004', 'Gourmet Protein Powder', null, 75]]
    .map(([code, name, subtype, protein]) => ({ ...base, code, name, brand: 'Test', aisle: 'Protein & Fitness',
      category: 'Protein Powders', protein_100g: protein, sugars_100g: 1, sodium_mg_100g: 200, kcal_100g: 380, subtype })),
];

export const CATEGORIES = [
  { category: 'Paneer', aisle: 'Dairy', is_liquid: false, display_order: 40, default_sort: 'protein_desc' },
  { category: 'Noodles', aisle: 'Breakfast & Staples', is_liquid: false, display_order: 170, default_sort: 'sodium_asc' },
  { category: 'Ghee', aisle: 'Dairy', is_liquid: false, display_order: 60, default_sort: null },
  { category: 'Protein Powders', aisle: 'Protein & Fitness', is_liquid: false, display_order: 80, default_sort: 'protein_desc' },
  { category: 'Other', aisle: 'Other', is_liquid: false, display_order: 999, default_sort: null },
];

export const SHELF_HEALTH = [
  { category: 'Paneer', aisle: 'Dairy', display_order: 40, products: 5, incomplete: 1, incomplete_pct: 20, unverified: 3 },
  { category: 'Noodles', aisle: 'Breakfast & Staples', display_order: 170, products: 1, incomplete: 0, incomplete_pct: 0, unverified: 1 },
  { category: 'Other', aisle: 'Other', display_order: 999, products: 0, incomplete: 0, incomplete_pct: null, unverified: 0 },
];

const RUN = 'aaaaaaaa-0000-0000-0000-000000000001';
export const RUNS = [
  { run_id: 'bbbbbbbb-0000-0000-0000-000000000002', started_at: '2026-12-05T12:17:00Z', status: 'skipped_unchanged',
    source_snapshot: null, rows_published: null, rows_inserted: null, rows_updated: null, rows_deactivated: null, duration_s: 2 },
  { run_id: RUN, started_at: '2026-12-04T12:17:00Z', status: 'published', source_snapshot: 'india_raw_2026-12-03',
    rows_published: 26546, rows_inserted: 25, rows_updated: 35, rows_deactivated: 6, rows_rejected: 294, duration_s: 188 },
];
export const CHECKS = [
  { run_id: RUN, check_name: 'dbt_tests', status: 'pass', observed: 0, threshold: 0, detail: '75 data tests passed' },
  { run_id: RUN, check_name: 'source_freshness', status: 'warn', observed: 3, threshold: 2, detail: 'snapshot 2026-12-01' },
  { run_id: RUN, check_name: 'row_count_delta', status: 'pass', observed: 0.3, threshold: 20, detail: '26468 -> 26546 rows' },
];
export const REJECTS = [
  { run_id: RUN, reason: 'macro_out_of_range', rows_rejected: 196 },
  { run_id: RUN, reason: 'macro_sum_exceeds_100', rows_rejected: 41 },
];

const ORDER = {
  protein_desc: ['protein_100g', -1], fibre_desc: ['fiber_100g', -1],
  sugar_asc: ['sugars_100g', 1], sodium_asc: ['sodium_mg_100g', 1], fat_asc: ['fat_100g', 1], kcal_asc: ['kcal_100g', 1],
};
const DOUBTFUL = { sugar_asc: 'implausible_low_sugar', sodium_asc: 'implausible_low_sodium' };

/** Mirrors public.shelf_ranking(): each key in priority order, unknown or doubtful values last
 *  (a doubtful figure before no figure), then by name. */
function ranking(shelf, sorts) {
  if (!Array.isArray(sorts) || !sorts.length || sorts.some((k) => !ORDER[k])) throw new Error(`bad sorts ${sorts}`);
  const keyCmp = (a, b, sort) => {
    const [field, dir] = ORDER[sort];
    const raw = (p) => (p[field] ?? null) === null ? Infinity : dir * p[field];
    const trusted = (p) => (p.dq_warnings.includes(DOUBTFUL[sort]) ? Infinity : raw(p));
    return (trusted(a) - trusted(b)) || (raw(a) - raw(b)) || 0;
  };
  const cmp = (a, b) => {
    for (const k of sorts) { const c = keyCmp(a, b, k); if (c && !Number.isNaN(c)) return c; }
    return a.name.localeCompare(b.name);
  };
  return PRODUCTS
    .filter((p) => p.category === shelf && !p.is_incomplete && p.is_family_rep)
    .sort(cmp);
}

function productRank({ product_code: code }) {
  const member = PRODUCTS.find((x) => x.code === code);
  const p = member?.family_id ? PRODUCTS.find((x) => x.family_id === member.family_id && x.is_family_rep) : member;
  const sort = CATEGORIES.find((c) => c.category === p?.category)?.default_sort;
  if (!p || p.is_incomplete || !sort) return [];
  const board = ranking(p.category, [sort]);
  return [{ rank: board.findIndex((x) => x.code === p.code) + 1, ranked: board.length, sort }]; // the family's rank
}

function leaderboard({ shelf, sorts, strict, exclude_red: excludeRed, max_rows: maxRows, sub }) {
  return ranking(shelf, sorts)
    .filter((p) => !strict || p.unknown_flags.length === 0)
    .filter((p) => !excludeRed || p.red_flags.length === 0)
    .filter((p) => !sub || p.subtype === sub) // unknown (null) never matches, as in SQL
    .slice(0, maxRows ?? 100);
}

function search({ q }) {
  const digits = q.replace(/\D/g, '');
  if (/^\d{8,14}$/.test(q)) return PRODUCTS.filter((p) => [q, `0${q}`].includes(p.code) || p.code === digits);
  const words = q.toLowerCase().split(/\s+/);
  return PRODUCTS.filter((p) => p.is_family_rep && words.every((w) => `${p.name} ${p.brand}`.toLowerCase().includes(w)));
}

// The production Content-Security-Policy from public/_headers, applied to every test page so a
// policy that would break the live site breaks the tests first. Only change: the fake API host.
const CSP = readFileSync(new URL('../../public/_headers', import.meta.url), 'utf8')
  .match(/Content-Security-Policy: (.*)/)[1]
  .replace('connect-src', `connect-src ${API}`);

/** Install the fake API on a Playwright page; returns the list of requests seen (for asserts). */
export async function mockApi(page, overrides = {}) {
  const seen = [];
  const violations = [];
  page.on('console', (m) => { if (/Content Security Policy/i.test(m.text())) violations.push(m.text()); });
  page.cspViolations = violations;
  await page.route(/^http:\/\/localhost:4173\/(\?.*)?$/, async (route) => {
    const res = await route.fetch();
    await route.fulfill({ response: res, headers: { ...res.headers(), 'content-security-policy': CSP } });
  });
  await page.route(`${API}/rest/v1/**`, async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    seen.push({ method: req.method(), path: url.pathname, search: url.search, headers: req.headers(), body: req.postDataJSON?.() ?? null });
    const table = url.pathname.replace('/rest/v1/', '');
    const p = url.searchParams;
    const json = (body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
    if (overrides[table]) return overrides[table](route, json);
    switch (table) {
      case 'categories': return json(CATEGORIES);
      case 'shelf_health': return json(SHELF_HEALTH);
      case 'rpc/leaderboard': return json(leaderboard(req.postDataJSON()));
      case 'rpc/search_products': return json(search(req.postDataJSON()));
      case 'rpc/product_rank': return json(productRank(req.postDataJSON()));
      case 'products': {
        const shelf = p.get('category')?.replace(/^eq\./, '');
        if (shelf) {
          return json(PRODUCTS.filter((x) => x.category === shelf && x.is_active && x.is_family_rep && !x.is_incomplete)
            .sort((a, b) => a.name.localeCompare(b.name)));
        }
        const fam = p.get('family_id')?.replace(/^eq\./, '');
        if (fam) return json(PRODUCTS.filter((x) => x.family_id === fam && x.is_active));
        const eq = p.get('code')?.replace(/^eq\./, '');
        const inList = p.get('code')?.match(/^in\.\((.*)\)$/)?.[1].split(',').map((c) => c.replaceAll('"', ''));
        return json(PRODUCTS.filter((x) => (inList ? inList.includes(x.code) : x.code === eq)));
      }
      case 'etl_runs': return json(RUNS);
      case 'dq_results': return json(CHECKS);
      case 'reject_reason_counts': return json(REJECTS);
      default: return json({ message: `unmocked ${table}` }, 404);
    }
  });
  return seen;
}
