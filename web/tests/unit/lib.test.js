import { describe, expect, it } from 'vitest';
import {
  NA, NUTRIENTS, energySplit, matchShelf, matchSubtype, brandOf, shortLabel, doubtful, missingEverywhere, relativeMaxes, winCounts, esc, fingerprint, formatValue, looksLikeBarcode, normalizeBarcode, perServing, winners, parseSorts, toggleSort, sortRows, searchDefaultSort,
} from '../../src/lib.js';
import { iosInstallTip } from '../../src/pwa.js';

describe('formatValue: missing is N/A, never 0', () => {
  it.each([null, undefined, '', 'abc', Number.NaN])('%s -> N/A', (v) => {
    expect(formatValue(v, 'g')).toBe(NA);
  });
  it('keeps a real zero', () => expect(formatValue(0, 'g')).toBe('0 g'));
  it('rounds by size', () => {
    expect(formatValue(28.11, 'g')).toBe('28.1 g');
    expect(formatValue(0.058825, 'g')).toBe('0.06 g');
    expect(formatValue(122.4, 'mg')).toBe('122 mg');
    expect(formatValue(1027.4, 'mg')).toBe('1,027 mg');
  });
});

describe('perServing', () => {
  it('scales per-100 g values', () => expect(perServing(28, 50)).toBe(14));
  it('is unknown when the serving size is unknown', () => expect(perServing(28, null)).toBeNull());
  it('is unknown when the value is unknown', () => expect(perServing(null, 50)).toBeNull());
});

describe('barcodes', () => {
  it.each([
    ['8901234567890', '8901234567890'],
    ['012345678905', '012345678905'],
    ['8901-2345 6789 0', '8901234567890'],
    ['12345678', '12345678'],
  ])('%s -> %s', (input, out) => expect(normalizeBarcode(input)).toBe(out));
  it.each(['123', '12345678901', 'abc'])('rejects %s', (input) => {
    expect(normalizeBarcode(input)).toBeNull();
  });
  it('tells barcodes from words', () => {
    expect(looksLikeBarcode('8901234567890')).toBe(true);
    expect(looksLikeBarcode('paneer')).toBe(false);
    expect(looksLikeBarcode('7up')).toBe(false);
    expect(looksLikeBarcode('1234567')).toBe(true); // a mistyped barcode, not words
  });
});

describe('esc: OFF names are untrusted', () => {
  it('escapes markup', () => {
    expect(esc('<img src=x onerror="alert(1)">')).toBe(
      '&lt;img src=x onerror=&quot;alert(1)&quot;&gt;',
    );
  });
  it('handles null', () => expect(esc(null)).toBe(''));
});

describe('winners', () => {
  const a = { protein_100g: 28, sugars_100g: 0, sodium_mg_100g: 122, fiber_100g: null };
  const b = { protein_100g: 18, sugars_100g: 1, sodium_mg_100g: 20, fiber_100g: 1 };
  it('higher protein, lower sodium win; unknowns never win', () => {
    const w = winners([a, b]);
    expect(w.protein_100g).toBe(0);
    expect(w.sodium_mg_100g).toBe(1);
    expect(w.fiber_100g).toBe(1);
  });
  it('a tie crowns nobody', () => {
    expect(winners([a, { ...b, protein_100g: 28 }]).protein_100g).toBe(-1);
  });
  it('a value flagged implausible never wins (0 mg sodium noodles)', () => {
    const bogus = { sodium_mg_100g: 0, dq_warnings: ['implausible_low_sodium'] };
    expect(winners([bogus, { sodium_mg_100g: 900 }]).sodium_mg_100g).toBe(1);
    expect(doubtful(bogus, 'sodium_mg_100g')).toBe(true);
    expect(doubtful(bogus, 'sugars_100g')).toBe(false);
  });
  it('all unknown crowns nobody', () => {
    expect(winners([{}, {}]).protein_100g).toBe(-1);
  });
});

describe('fingerprint', () => {
  it('scales known values and caps at the rim', () => {
    const fp = fingerprint({ protein_100g: 80, sugars_100g: 0, sodium_mg_100g: 600 });
    const byField = Object.fromEntries(fp.spokes.map((s) => [s.field, s]));
    expect(byField.protein_100g.share).toBe(1);
    expect(byField.sodium_mg_100g.share).toBe(0.5);
    expect(byField.sugars_100g.known).toBe(true);
  });
  it('marks unknown spokes instead of drawing them as zero', () => {
    const fp = fingerprint({ protein_100g: 20 });
    expect(fp.spokes.find((s) => s.field === 'fiber_100g').known).toBe(false);
    expect(fp.spokes.find((s) => s.field === 'fiber_100g').value).toBeNull();
  });
  it('halves red-flag scales for liquids (per 100 ml)', () => {
    const solid = fingerprint({ sugars_100g: 11.25 });
    const liquid = fingerprint({ sugars_100g: 11.25 }, { liquid: true });
    const share = (fp) => fp.spokes.find((s) => s.field === 'sugars_100g').share;
    expect(share(liquid)).toBe(2 * share(solid));
  });
  it('draws a doubtful value as unknown, not as a real 0', () => {
    const fp = fingerprint({ sodium_mg_100g: 0, dq_warnings: ['implausible_low_sodium'] });
    expect(fp.spokes.find((s) => s.field === 'sodium_mg_100g').known).toBe(false);
  });
  it('always yields five points', () => {
    expect(fingerprint({}).points.split(' ')).toHaveLength(5);
  });
});

describe('winCounts', () => {
  const a = { protein_100g: 31, sugars_100g: null, fat_100g: null };
  const b = { protein_100g: 28, sugars_100g: 5.6, fat_100g: 2 };
  const c = { protein_100g: 28, sugars_100g: 4.5, fat_100g: 3 };
  it('counts crowns per product out of the nutrients that had a winner', () => {
    expect(winCounts([a, b, c])).toEqual([
      { wins: 1, of: 3 }, // protein
      { wins: 1, of: 3 }, // fat
      { wins: 1, of: 3 }, // sugar
    ]);
  });
  it('gives no wins when nothing is comparable', () => {
    expect(winCounts([{}, {}])).toEqual([{ wins: 0, of: 0 }, { wins: 0, of: 0 }]);
  });
});

describe('missingEverywhere', () => {
  it('lists nutrients no product reports', () => {
    const fields = missingEverywhere([{ protein_100g: 1 }, { protein_100g: 2, fiber_100g: 0 }]).map((n) => n.field);
    expect(fields).toContain('sodium_mg_100g');
    expect(fields).not.toContain('protein_100g');
    expect(fields).not.toContain('fiber_100g'); // a real 0 is a value, not missing
  });
});

describe('relativeMaxes (Compare scales each spoke to the products shown)', () => {
  const a = { protein_100g: 31, fat_100g: null };
  const b = { protein_100g: 28, fat_100g: 2, sodium_mg_100g: 0, dq_warnings: ['implausible_low_sodium'] };
  it('takes the highest trusted value per spoke', () => {
    const m = relativeMaxes([a, b]);
    expect(m.protein_100g).toBe(31);
    expect(m.fat_100g).toBe(2);
    expect(m.sodium_mg_100g).toBeNull(); // only a doubtful value: keep the fixed scale
  });
  it('makes the top product reach the rim', () => {
    const maxes = relativeMaxes([a, b]);
    expect(fingerprint(a, { maxes }).spokes[0].share).toBe(1);
    expect(fingerprint(b, { maxes }).spokes[0].share).toBeCloseTo(28 / 31);
  });
});

describe('brand first', () => {
  it('uses the first brand OFF lists', () => {
    expect(brandOf({ brand: 'Maggi, Nestlé' })).toBe('Maggi');
    expect(brandOf({ brand: ' Yogabar ' })).toBe('Yogabar');
  });
  it('has no brand when OFF has none', () => {
    expect(brandOf({ brand: null })).toBeNull();
    expect(brandOf({ brand: ' , ' })).toBeNull();
  });
  it('labels as "Brand · name", or just the name', () => {
    expect(shortLabel({ brand: 'Yogabar', name: 'High Protein Oats' })).toBe('Yogabar · High Protein Oats');
    expect(shortLabel({ brand: null, name: 'Idiyappam' })).toBe('Idiyappam');
  });
});

describe('matchShelf: a search that names a shelf opens its leaderboard', () => {
  const shelves = ['Oats', 'Muesli', 'Namkeen', 'Chips & Nachos', 'Popcorn', 'Cookies', 'Cream Biscuits',
    'Biscuits', 'Rusks', 'Flours & Atta', 'Curd', 'Butter', 'Peanut & Nut Butters', 'Protein Bars',
    'Protein Powders', 'Milk', 'Flavoured Milk', 'Juices', 'Soft Drinks', 'Energy Drinks', 'Noodles',
    'Cup Noodles', 'Ketchup & Tomato Sauces', 'Pickles', 'Other'].map((category) => ({ category }));
  it.each([
    ['oats', 'Oats'], ['Oat', 'Oats'], ['  OATS ', 'Oats'],
    ['chips', 'Chips & Nachos'], ['namkeen', 'Namkeen'], ['bhujia', 'Namkeen'], ['popcorn', 'Popcorn'],
    ['cookies', 'Cookies'], ['cookie', 'Cookies'], ['rusk', 'Rusks'], ['rusks', 'Rusks'],
    ['atta', 'Flours & Atta'], ['flour', 'Flours & Atta'],
    ['dahi', 'Curd'], ['butter', 'Butter'], ['juices', 'Juices'], ['milk', 'Milk'], ['juice', 'Juices'],
    ['cold drinks', 'Soft Drinks'], ['soda', 'Soft Drinks'], ['soft drink', 'Soft Drinks'],
    ['energy drink', 'Energy Drinks'], ['noodles', 'Noodles'], ['cup noodles', 'Cup Noodles'],
    ['ketchup', 'Ketchup & Tomato Sauces'], ['pickle', 'Pickles'], ['achar', 'Pickles'],
    ['protein bars', 'Protein Bars'], ['protein powder', 'Protein Powders'],
  ])('%s -> %s', (q, shelf) => expect(matchShelf(q, shelves)).toBe(shelf));
  it('"biscuits" opens the shelf named Biscuits (plain and savoury, merged M7c); an exact name wins', () => {
    expect(matchShelf('biscuits', shelves)).toBe('Biscuits');
  });
  it.each([
    ['whey protein', 'Whey'], ['whey', 'Whey'], ['plant protein', 'Plant'], ['vegan protein', 'Plant'],
    ['yeast protein', 'Yeast'], ['casein', 'Casein'],
  ])('%s -> Protein Powders, %s only', (q, sub) => {
    expect(matchSubtype(q, shelves)).toEqual({ shelf: 'Protein Powders', sub });
  });
  it('a subtype search needs its shelf to exist, and "protein powder" is the whole shelf', () => {
    expect(matchSubtype('whey protein', [{ category: 'Oats' }])).toBeNull();
    expect(matchSubtype('protein powder', shelves)).toBeNull();
  });
  it.each(['protein', 'maggi', 'high protein oats with honey', '8901234567890', '', 'other'])(
    '%s stays a product search', (q) => expect(matchShelf(q, shelves)).toBeNull(),
  );
});

describe('multi-sort (user: 1st tap decides, the next ones break ties)', () => {
  it('parses a sort list: known keys, no repeats, at most 5', () => {
    expect(parseSorts('protein_desc,fat_asc')).toEqual(['protein_desc', 'fat_asc']);
    expect(parseSorts('fat_asc,price_asc,fat_asc')).toEqual(['fat_asc']);
    expect(parseSorts(null)).toEqual([]);
  });
  it('the 1st tap replaces the default; later taps append; an active tap removes', () => {
    expect(toggleSort(['sodium_asc'], 'protein_desc', { implicit: true })).toEqual(['protein_desc']);
    expect(toggleSort(['protein_desc'], 'fat_asc')).toEqual(['protein_desc', 'fat_asc']);
    expect(toggleSort(['protein_desc', 'fat_asc'], 'protein_desc')).toEqual(['fat_asc']);
  });
  const rows = [
    { name: 'a', protein_100g: 25, fat_100g: 9, dq_warnings: [] },
    { name: 'b', protein_100g: null, fat_100g: 1, dq_warnings: [] },
    { name: 'c', protein_100g: 25, fat_100g: 7, dq_warnings: [] },
    { name: 'd', protein_100g: 28, fat_100g: null, dq_warnings: [] },
  ];
  it('sorts by the 1st key, breaks ties with the 2nd, unknown always last', () => {
    expect(sortRows(rows, ['protein_desc', 'fat_asc']).map((r) => r.name)).toEqual(['d', 'c', 'a', 'b']);
    expect(sortRows(rows, ['fat_asc']).map((r) => r.name)).toEqual(['b', 'c', 'a', 'd']);
    expect(sortRows(rows, ['protein_desc']).map((r) => r.name)).toEqual(['d', 'a', 'c', 'b']); // stable
  });
  it('a doubtful value is never best, but sorts before no value at all', () => {
    const s = [
      { name: 'flagged', sugars_100g: 0, dq_warnings: ['implausible_low_sugar'] },
      { name: 'none', sugars_100g: null, dq_warnings: [] },
      { name: 'real', sugars_100g: 5, dq_warnings: [] },
    ];
    expect(sortRows(s, ['sugar_asc']).map((r) => r.name)).toEqual(['real', 'flagged', 'none']);
  });
  it('search defaults to the sort of the shelf most results sit on', () => {
    const shelves = [{ category: 'Noodles', default_sort: 'sodium_asc' }, { category: 'Paneer', default_sort: 'protein_desc' }];
    const r = [{ category: 'Noodles' }, { category: 'Other' }, { category: 'Noodles' }, { category: 'Paneer' }];
    expect(searchDefaultSort(r, shelves)).toBe('sodium_asc');
    expect(searchDefaultSort([{ category: 'Other' }], shelves)).toBe('kcal_asc');
  });
});

describe('sodium ceiling (user report: a 24,110 mg appalam)', () => {
  it('a too-high sodium is doubtful, like a too-low one, and never sorts as real', () => {
    const rows = [
      { name: 'slip', sodium_mg_100g: 24110, dq_warnings: ['implausible_high_sodium'] },
      { name: 'real', sodium_mg_100g: 1500, dq_warnings: [] },
    ];
    expect(sortRows(rows, ['sodium_asc']).map((r) => r.name)).toEqual(['real', 'slip']);
  });
});

describe('energy-density floor (user report: ghee at 5 g fat "per 100 g")', () => {
  it('a label with too little energy is doubtful on every nutrient and sorts last', () => {
    const rows = [
      { name: 'per-serving ghee', fat_100g: 5, protein_100g: 0, dq_warnings: ['implausible_energy_density'] },
      { name: 'real ghee', fat_100g: 99.7, protein_100g: 0, dq_warnings: [] },
    ];
    expect(sortRows(rows, ['fat_asc']).map((r) => r.name)).toEqual(['real ghee', 'per-serving ghee']);
    expect(doubtful(rows[0], 'protein_100g')).toBe(true);
    expect(doubtful(rows[1], 'fat_100g')).toBe(false);
  });
});

describe('energy sort (user request)', () => {
  it('ranks least kcal first and parses as a sort key', () => {
    expect(parseSorts('kcal_asc,protein_desc')).toEqual(['kcal_asc', 'protein_desc']);
    const rows = [{ name: 'a', kcal_100g: 500, dq_warnings: [] }, { name: 'b', kcal_100g: 120, dq_warnings: [] }];
    expect(sortRows(rows, ['kcal_asc']).map((r) => r.name)).toEqual(['b', 'a']);
  });
});


describe('iPhone install tip (M6b)', () => {
  const ua = {
    safari: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1',
    chromeIos: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/131.0 Mobile/15E148 Safari/604.1',
    linkedin: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 [LinkedInApp]',
    instagram: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Instagram 350.0',
    ipad: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15',
    android: 'Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36',
  };
  it('shows on iPhone Safari and Chrome, and on iPad (which says Macintosh)', () => {
    expect(iosInstallTip(ua.safari, 'iPhone', 5)).toBe(true);
    expect(iosInstallTip(ua.chromeIos, 'iPhone', 5)).toBe(true);
    expect(iosInstallTip(ua.ipad, 'MacIntel', 5)).toBe(true);
  });
  it('never in in-app browsers, on a real Mac, or on Android', () => {
    expect(iosInstallTip(ua.linkedin, 'iPhone', 5)).toBe(false);
    expect(iosInstallTip(ua.instagram, 'iPhone', 5)).toBe(false);
    expect(iosInstallTip(ua.ipad, 'MacIntel', 0)).toBe(false);
    expect(iosInstallTip(ua.android, 'Linux armv8l', 5)).toBe(false);
  });
});

describe('energySplit: calories from protein / carbs / fat', () => {
  it('uses 4 / 4 / 9 kcal per g and sums to exactly 100', () => {
    expect(energySplit({ protein_100g: 10, carbs_100g: 60, fat_100g: 20 })).toEqual({ protein: 9, carbs: 52, fat: 39 }) // 40 + 240 + 180 kcal;
    const s = energySplit({ protein_100g: 1, carbs_100g: 1, fat_100g: 1 });
    expect(s.protein + s.carbs + s.fat).toBe(100);
  });
  it('is null when any macro is missing or doubtful, or all are zero (no guessed split)', () => {
    expect(energySplit({ protein_100g: 10, carbs_100g: null, fat_100g: 20 })).toBeNull();
    expect(energySplit({ protein_100g: 0, carbs_100g: 0, fat_100g: 0 })).toBeNull();
    expect(energySplit({ protein_100g: 10, carbs_100g: 5, fat_100g: 2, dq_warnings: ['implausible_energy_density'] })).toBeNull();
  });
});

describe('NUTRIENTS: label order with nested rows', () => {
  it('nests sugar and fibre under carbs, trans fat under fat, and carbs crowns nobody', () => {
    expect(NUTRIENTS.map((n) => n.label)).toEqual(['Energy', 'Protein', 'Carbs', 'Sugar', 'Fibre', 'Fat', 'Trans fat', 'Sodium']);
    const parentOf = Object.fromEntries(NUTRIENTS.filter((n) => n.parent).map((n) => [n.label, n.parent]));
    expect(parentOf).toEqual({ Sugar: 'carbs_100g', Fibre: 'carbs_100g', 'Trans fat': 'fat_100g' });
    expect(NUTRIENTS.find((n) => n.label === 'Carbs').better).toBeNull();
    expect(NUTRIENTS.some((n) => n.field === 'sat_fat_100g')).toBe(false); // user call: sat fat not shown
  });
});
