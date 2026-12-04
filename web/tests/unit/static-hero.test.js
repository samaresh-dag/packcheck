import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

// index.html ships Home's hero as plain HTML so it paints before any JS (Lighthouse LCP ~1 s).
// home.js re-renders the same hero; if the two ever differ, the page visibly jumps on load.
const hero = (text) => {
  const start = text.indexOf('<section class="hero">');
  const end = text.indexOf('</section>', start);
  expect(start, 'hero section present').toBeGreaterThan(-1);
  return text.slice(start, end).replace(/\s+/g, ' ').trim();
};

describe('static hero', () => {
  it('index.html matches the hero home.js renders', () => {
    const html = readFileSync(new URL('../../index.html', import.meta.url), 'utf8');
    const js = readFileSync(new URL('../../src/views/home.js', import.meta.url), 'utf8');
    expect(hero(html)).toBe(hero(js));
  });
});
