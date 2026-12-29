import { readFileSync, readdirSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { SHELF_SYNONYMS, SUBTYPES } from '../../src/lib.js';

// Shelves are renamed and split in transform/seeds/categories.csv (the taxonomy's source of truth).
// A shelf name typed into the web code doesn't follow along: "Namkeen & Chips" was split into four
// shelves and the About page kept linking to it. Every hard-coded name must be a live shelf.
const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8');

const rows = read('../../../transform/seeds/categories.csv').trim().split(/\r?\n/);
// category is the first column and never quoted; is_family is the last. Families are never published.
const live = new Set(rows.slice(1).filter((r) => r.endsWith(',false')).map((r) => r.split(',')[0]));

const SRC = new URL('../../src/', import.meta.url);
const sources = readdirSync(SRC, { recursive: true }).filter((f) => f.endsWith('.js'));
const linked = sources.flatMap((file) =>
  [...readFileSync(new URL(file, SRC), 'utf8').matchAll(/#\/shelf\/([^"'`?$\s]+)/g)]
    .map((m) => [file, decodeURIComponent(m[1])]));

describe('shelf names in the web code are live shelves', () => {
  it('reads the taxonomy (guards the parsing above)', () => {
    expect(rows[0].startsWith('category,') && rows[0].endsWith(',is_family')).toBe(true);
    expect(live.size).toBeGreaterThan(50);
    expect(live.has('Namkeen') && live.has('Chips & Nachos')).toBe(true);
    expect(live.has('Namkeen & Chips')).toBe(false);
  });

  it('finds the hard-coded links', () => expect(linked.length).toBeGreaterThan(2));

  it.each(linked)('%s links to %s', (_file, shelf) => expect(live).toContain(shelf));

  it.each(Object.entries(SHELF_SYNONYMS))('search word "%s" opens %s', (_word, shelf) =>
    expect(live).toContain(shelf));

  it.each(Object.keys(SUBTYPES))('subtypes belong to %s', (shelf) => expect(live).toContain(shelf));

  it("home's featured shelf", () => {
    const featured = read('../../src/views/home.js').match(/const FEATURED = '([^']+)'/)?.[1];
    expect(live).toContain(featured);
  });
});
