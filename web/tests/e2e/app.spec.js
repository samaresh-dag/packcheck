import AxeBuilder from '@axe-core/playwright';
import { expect, test } from '@playwright/test';
import { KEY, mockApi } from './mock-api.js';

const PAGES = [
  ['home', '/#/'],
  ['shelf', '/#/shelf/Paneer'],
  ['product', '/#/p/8906000000037'],
  ['compare', '/#/compare?c=8906000000037,8906000000044'],
  ['search', '/#/search?q=paneer'],
  ['health', '/#/health'],
  ['about', '/#/about'],
  ['scan', '/#/scan'],
];

async function noHorizontalScroll(page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow, 'page must not scroll sideways at phone width').toBeLessThanOrEqual(1);
}

test.describe('every page', () => {
  for (const [name, path] of PAGES) {
    test(`${name}: renders, fits a phone, passes axe, shows attribution`, async ({ page }) => {
      await mockApi(page);
      await page.goto(path);
      await expect(page.locator('main h1').first()).toBeVisible();
      await expect(page.locator('.loading')).toHaveCount(0);
      await noHorizontalScroll(page);
      await expect(page.getByText('Not medical or nutrition advice.')).toBeVisible();
      await expect(page.getByRole('link', { name: 'Open Food Facts' }).first()).toBeVisible();
      // judge the finished page, not a fade-in halfway through (entrances, About chapters);
      // the marquee loops forever, so only finite animations are awaited
      await page.evaluate(() => Promise.all(document.getAnimations()
        .filter((a) => a.effect?.getComputedTiming().iterations !== Infinity)
        .map((a) => a.finished.catch(() => null))));
      const axe = await new AxeBuilder({ page }).analyze();
      const serious = axe.violations.filter((v) => ['serious', 'critical'].includes(v.impact));
      expect(serious.map((v) => `${v.id}: ${v.nodes[0]?.target}`)).toEqual([]);
      expect(page.cspViolations, 'production CSP must not block anything').toEqual([]);
    });
  }
});

test('home: search, scan and shelves need no scrolling; the story is not on home', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/');
  for (const el of [page.getByRole('searchbox'), page.getByRole('link', { name: /scan a barcode/i })]) {
    await expect(el).toBeInViewport();
  }
  await expect(page.locator('.chapter')).toHaveCount(0);
  await expect(page.locator('#aisles .chip', { hasText: 'Paneer' })).toBeVisible();
  await expect(page.locator('#aisles .chip', { hasText: 'Other' })).toHaveCount(0); // never ranked
  // the featured shelf is Ice Cream (user call), fewest calories first
  await expect(page.locator('#featured-h')).toHaveText('Ice cream shelf');
  await expect(page.getByRole('link', { name: 'See all ice cream →' }))
    .toHaveAttribute('href', /Ice%20Cream%20%26%20Frozen%20Desserts/);
  await page.getByRole('link', { name: 'About us' }).click();
  await expect(page.locator('.chapter')).toHaveCount(6);
});

test('only the anon key is ever sent', async ({ page }) => {
  const seen = await mockApi(page);
  await page.goto('/#/health');
  await expect(page.locator('.tile').first()).toBeVisible();
  expect(seen.length).toBeGreaterThan(0);
  for (const r of seen) expect(r.headers.apikey).toBe(KEY);
});

test('shelf: default sort comes from the shelf; filters reach the API', async ({ page }) => {
  const seen = await mockApi(page);
  await page.goto('/#/shelf/Noodles');
  await expect(page.getByRole('navigation', { name: 'Sort' }).getByRole('link', { name: /sodium/i }))
    .toHaveAttribute('aria-current', 'true');
  const body = () => seen.filter((r) => r.path.endsWith('rpc/leaderboard')).at(-1).body;
  expect(body()).toMatchObject({ shelf: 'Noodles', sorts: ['sodium_asc'], strict: false });
  await page.getByRole('link', { name: /strict/i }).click();
  await expect.poll(() => body().strict).toBe(true);
});

test('shelf: sorts combine in tap order; the 1st tap replaces the default', async ({ page }) => {
  const seen = await mockApi(page);
  const body = () => seen.filter((r) => r.path.endsWith('rpc/leaderboard')).at(-1).body;
  const chip = (name) => page.getByRole('navigation', { name: 'Sort' }).getByRole('link', { name });
  await page.goto('/#/shelf/Paneer'); // default: protein
  await chip(/^fat/i).click(); // replaces the default
  await expect.poll(() => body().sorts).toEqual(['fat_asc']);
  await chip(/^protein/i).click(); // adds a tie-breaker
  await expect.poll(() => body().sorts).toEqual(['fat_asc', 'protein_desc']);
  await expect(chip(/^protein/i)).toHaveAccessibleName(/sort 2/);
  await expect(chip(/^fat/i).locator('.prio')).toHaveText('1');
  await expect(chip(/^protein/i).locator('.prio')).toHaveText('2');
  await chip(/^fat/i).click(); // removing the 1st promotes the 2nd
  await expect.poll(() => body().sorts).toEqual(['protein_desc']);
  await expect(page).toHaveURL(/strict=0/); // other controls survive
});

test('protein source: "whey protein" opens the shelf on Whey; "protein powder" shows every source', async ({ page }) => {
  await mockApi(page); // M7c (user): whey shows only whey; plant and yeast likewise
  await page.goto('/#/search?q=whey%20protein');
  await expect(page).toHaveURL(/#\/shelf\/Protein%20Powders\?sub=Whey/);
  await expect(page.getByRole('navigation', { name: 'Type' }).getByRole('link', { name: 'Whey' })).toHaveAttribute('aria-current', 'true');
  await expect(page.locator('.row')).toHaveCount(1);
  await expect(page.locator('.row')).toContainText('Raw Whey Isolate');
  await page.goto('/#/search?q=yeast%20protein');
  await expect(page.locator('.row')).toContainText('Fermented Yeast Protein');
  await expect(page.locator('.row')).toHaveCount(1);
  await page.goto('/#/search?q=protein%20powder');
  await expect(page).toHaveURL(/#\/shelf\/Protein%20Powders\?from=search/);
  await expect(page.locator('.row')).toHaveCount(4); // every source, the unknown one too
  await page.getByRole('navigation', { name: 'Type' }).getByRole('link', { name: 'Plant' }).click();
  await expect(page.locator('.row')).toHaveCount(1);
  await expect(page.locator('.row')).toContainText('Pea Protein');
});

test('a filtered shelf says its numbers are positions within the filter', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/shelf/Paneer');
  await expect(page.locator('.row').first()).toBeVisible();
  await expect(page.getByText(/Numbered within these filters/)).toHaveCount(0);
  await page.getByRole('link', { name: 'Hide red flags' }).click();
  await expect(page.getByText(/Numbered within these filters/)).toBeVisible();
});

test('search: results are sorted like a shelf, never numbered, and can go back to best match', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/search?q=paneer&all=1'); // all results sit on Paneer: its default, protein
  const chip = (name) => page.getByRole('navigation', { name: 'Sort' }).getByRole('link', { name });
  await expect(chip(/^protein/i)).toHaveAttribute('aria-current', 'true');
  const values = async () => (await page.locator('.row-value').allInnerTexts()).map((t) => parseFloat(t));
  const known = (await values()).filter((v) => !Number.isNaN(v));
  expect(known).toEqual([...known].sort((a, b) => b - a)); // most protein first, N/A last
  await expect(page.locator('.row .rank').first()).toHaveText('•'); // spans shelves: no ranks
  await chip(/^best match/i).click();
  await expect(page).toHaveURL(/sort=best/);
  await expect(chip(/^best match/i)).toHaveAttribute('aria-current', 'true');
});

test('shelf: a doubtful 0 mg sodium is labelled, and unknown is N/A, never 0', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/shelf/Noodles');
  await expect(page.locator('.row').first()).toContainText('Atta Noodles'); // a real value wins
  await expect(page.locator('.row').last()).toContainText('doubtful'); // the 0 mg sorts after it
  await page.goto('/#/shelf/Paneer?sort=sodium_asc');
  await expect(page.locator('.row').last()).toContainText('N/A');
});

test('untrusted product names are rendered as text, not HTML', async ({ page }) => {
  await mockApi(page);
  let dialog = false;
  page.on('dialog', () => { dialog = true; });
  await page.goto('/#/p/0012345678905');
  await expect(page.locator('h1')).toContainText('<img src=x onerror=alert(1)>');
  await expect(page.locator('main img')).toHaveCount(0);
  expect(dialog).toBe(false);
});

test('product: the name links to a Google search for brand + name (user request)', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/p/8906000000037');
  const link = page.getByRole('heading', { level: 1 }).getByRole('link');
  await expect(link).toHaveAttribute('href', /^https:\/\/www\.google\.com\/search\?q=iD%20High%20Protein%20Paneer/);
  await expect(link).toHaveAttribute('target', '_blank');
  await expect(link).toHaveAttribute('rel', /noopener/);
});

test('product: shows total fat and trans fat (not sat fat) in facts and radar; missing trans fat is N/A', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/p/8901000000099'); // ghee: fat 99.7 g, trans fat 2.5 g
  const fact = (label) => page.locator('.facts > div', { has: page.locator('dt', { hasText: new RegExp(`^${label}$`) }) }).locator('dd');
  await expect(fact('Fat')).toHaveText('99.7 g');
  await expect(fact('Trans fat')).toHaveText('2.5 g');
  await expect(page.locator('.facts dt', { hasText: /^Sat fat$/ })).toHaveCount(0);
  await expect(page.getByRole('button', { name: /^Fat:/ })).toHaveCount(1); // radar spoke is total fat
  await expect(page.getByRole('button', { name: /^Sat fat:/ })).toHaveCount(0);
  await page.goto('/#/p/8906000000044'); // trans fat not on the label
  await expect(fact('Trans fat')).toHaveText('N/A');
});

test('product: label panel nests sugar + fibre under carbs and trans fat under fat; calorie split', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/p/8901000000099'); // ghee: carbs 0 g, fat 99.7 g
  const lines = page.locator('.facts > div');
  await expect(lines.locator('dt')).toHaveText(['Energy', 'Protein', 'Carbs', 'Sugar', 'Fibre', 'Fat', 'Trans fat', 'Sodium']);
  await expect(page.locator('.facts > div.sub dt')).toHaveText(['Sugar', 'Fibre', 'Trans fat']);
  await expect(page.locator('.facts > div', { has: page.locator('dt', { hasText: /^Carbs$/ }) }).locator('dd')).toHaveText('0 g');
  await expect(page.getByRole('img', { name: 'Calories from: Fat 100%' })).toBeVisible();
  await page.goto('/#/p/8906000000044'); // carbs not on the label: no guessed split
  await expect(page.locator('.split')).toHaveCount(0);
});

test('product: N/A for missing values; per-serving; spoke, rank sticker, unverified flip', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/p/8906000000020');
  await expect(page.locator('.facts')).toContainText('N/A');
  await page.getByRole('button', { name: /unverified/ }).click();
  await expect(page.getByText(/didn't give us/)).toBeVisible();

  await page.goto('/#/p/8906000000037');
  await expect(page.getByText('No red flags · all 7 checks verified')).toBeVisible();
  await page.getByRole('button', { name: /^Protein:/ }).locator('.fp-hit').click(); // tap the point itself
  await expect(page.locator('#readout')).toHaveText('Protein: 28 g');
  await page.locator('.rank-sticker').click();
  await expect(page.locator('.peel')).toContainText('31 g'); // the shelf's #1, Farm Connect
  await page.getByRole('link', { name: /per serving/i }).click();
  await expect(page.locator('.facts')).toContainText('14 g'); // 28 g per 100 g x 50 g serving
});

test('a product moved by its shelf cap says so, like a name-rule shelf', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/p/8906000000044');
  await expect(page.locator('.crumbs .badge')).toHaveAttribute('title', /fat or protein/);
});

test('a product shelved by the LLM is badged AI-shelved, saying why', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/p/0012345678905');
  const badge = page.locator('.crumbs .badge');
  await expect(badge).toHaveText('AI-shelved');
  await expect(badge).toHaveAttribute('title', /an AI picked the shelf/);
});

test('incomplete product: badge + help-fill-it-in link to OFF, never a rank', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/p/8906000000051');
  await expect(page.getByRole('link', { name: /help fill this in/i }))
    .toHaveAttribute('href', 'https://in.openfoodfacts.org/product/8906000000051');
  await expect(page.locator('.rank-sticker')).toHaveCount(0);
});

test('per-serving label in a ranked family: no inherited rank, here or in Compare', async ({ page }) => {
  await mockApi(page); // review finding: it showed "#1 of 2" next to "so it isn't ranked"
  await page.goto('/#/p/8901058000024');
  await expect(page.getByText(/These numbers don't fit/)).toBeVisible();
  await expect(page.locator('.rank-sticker')).toHaveCount(0);
  await page.goto('/#/compare?c=8901058000024,8901058000017');
  await expect(page.locator('.verdict').first()).toContainText('Not ranked: numbers look per serving');
  await expect(page.locator('.verdict').nth(1)).toContainText('#1 of');
});

test('a label whose calories contradict its macros says so, and is not ranked', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/p/8906100000005');
  await expect(page.getByText(/calories on this label don't add up/)).toBeVisible();
  await expect(page.getByText(/per-serving column/)).toHaveCount(0);
  await expect(page.locator('.rank-sticker')).toHaveCount(0);
  await page.goto('/#/compare?c=8906100000005,8906100000001');
  await expect(page.locator('.verdict').first()).toContainText("Not ranked: calories don't add up");
});

test('compare: tray, crowns for the best known value, N/A never wins', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/p/8906000000037');
  await page.getByRole('button', { name: '+ Compare' }).click();
  await page.goto('/#/p/8906000000044');
  await page.getByRole('button', { name: '+ Compare' }).click();
  await page.getByRole('region', { name: 'Compare tray' }).getByRole('link', { name: 'Compare' }).click();
  const sodium = page.locator('tr', { hasText: 'Sodium' });
  await expect(sodium.locator('td').nth(1)).toContainText('♛'); // 31.6 mg beats 122 mg
  const fibre = page.locator('tr', { hasText: 'Fibre' });
  await expect(fibre.locator('.crown')).toHaveCount(1);
});

test('long-press on a shelf row adds it to the tray', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/shelf/Paneer');
  const row = page.locator('.row').nth(2);
  const box = await row.boundingBox();
  await page.mouse.move(box.x + 20, box.y + 20);
  await page.mouse.down();
  await page.waitForTimeout(700);
  await page.mouse.up();
  await expect(page.getByRole('region', { name: 'Compare tray' })).toContainText('1 to compare');
  await expect(page).toHaveURL(/shelf\/Paneer/); // the long-press didn't navigate
});

test('long-press on a search result adds it to the tray too (user report)', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/search?q=paneer&all=1');
  const row = page.locator('.row').first();
  const box = await row.boundingBox();
  await page.mouse.move(box.x + 20, box.y + 20);
  await page.mouse.down();
  await page.waitForTimeout(700);
  await page.mouse.up();
  await expect(page.getByRole('region', { name: 'Compare tray' })).toContainText('1 to compare');
  await expect(page).toHaveURL(/#\/search/); // still on the results
});

test('search: words list results; a barcode with one match opens the product', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/');
  await page.goto('/#/search?q=paneer&all=1'); // "paneer" alone would open the shelf
  await expect(page.locator('.row')).toHaveCount(5);
  await page.goto('/#/search?q=012345678905'); // 12-digit UPC of a 13-digit code
  await expect(page).toHaveURL(/#\/p\/0012345678905/);
  await page.goto('/#/search?q=1234567');
  await expect(page.getByText(/isn't a valid barcode/)).toBeVisible();
});

test('scan without a camera falls back to typing the barcode', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/scan');
  await page.getByPlaceholder(/type the barcode/i).fill('8906000000037');
  await page.getByRole('button', { name: 'Go' }).click();
  await expect(page).toHaveURL(/#\/p\/8906000000037/);
});

test('data health: gates flip to explain themselves; reject counts shown', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/health');
  const tile = page.locator('[data-gate="source_freshness"]');
  await tile.click();
  await expect(tile).toContainText('Saw: 3');
  await expect(page.locator('table').first()).toContainText('macro sum exceeds 100');
  await expect(page.getByText('skipped unchanged').first()).toBeVisible();
});

test('API down: a friendly error, not a blank page', async ({ page }) => {
  await mockApi(page, { 'rpc/leaderboard': (route, json) => json({ message: 'boom' }, 500) });
  await page.goto('/#/shelf/Paneer');
  await expect(page.getByRole('alert')).toContainText("Couldn't load this");
});

test.describe('reduced motion', () => {
  test.use({ reducedMotion: 'reduce' });
  test('no animations run', async ({ page }) => {
    await mockApi(page);
    await page.goto('/#/');
    const anim = await page.locator('.marquee-track').evaluate((el) => getComputedStyle(el).animationName);
    expect(anim).toBe('none');
  });
});

test('a doubtful 0 mg sodium is never crowned, drawn or shown as verified (review I1, I4)', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/compare?c=0012345678905,8901058000017');
  const sodium = page.locator('tr', { hasText: 'Sodium' });
  await expect(sodium.locator('td').nth(0)).toContainText('doubtful');
  await expect(sodium.locator('td').nth(0)).not.toContainText('♛');
  await expect(sodium.locator('td').nth(1)).toContainText('♛'); // the real 900 mg wins by default
  await page.goto('/#/p/0012345678905');
  await expect(page.locator('.facts')).toContainText('doubtful');
  await expect(page.getByRole('button', { name: /^Sodium:/ })).toHaveAttribute('aria-label', 'Sodium: not on the label');
});

test('rank sticker shows the true rank from the server (review I2)', async ({ page }) => {
  const seen = await mockApi(page);
  await page.goto('/#/p/8906000000044');
  await expect(page.locator('.rank-sticker')).toContainText('#4');
  await expect(page.locator('.rank-sticker')).toContainText('of 4');
  expect(seen.some((r) => r.path.endsWith('rpc/product_rank'))).toBe(true);
});

test('a missing barcode is not blamed on Open Food Facts (review I5)', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/p/8909999999999');
  await expect(page.getByText(/failed our quality checks/)).toBeVisible();
});

test('a shelf with no meaningful ranking lists its products unranked, not an empty page', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/shelf/Ghee');
  await expect(page.getByText(/not ranked by default/i)).toBeVisible();
  await expect(page.locator('.row')).toHaveCount(1); // listed straight away (user report: looked empty)
  await expect(page.locator('.row .rank')).toHaveText('•'); // but not numbered
  await page.getByRole('link', { name: /protein/i }).first().click(); // the user may still rank
  await expect(page.locator('.row .rank')).toHaveText('1');
});

test('the marquee can be paused (WCAG 2.2.2)', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/');
  const toggle = page.getByRole('button', { name: /pause the moving shelf names/i });
  await toggle.click();
  await expect(page.locator('#marquee')).toHaveClass(/paused/);
  await expect(toggle).toHaveAttribute('aria-pressed', 'true');
  // it sits below the band, not on top of it
  const band = await page.locator('#marquee').boundingBox();
  expect((await toggle.boundingBox()).y).toBeGreaterThan(band.y + band.height - 1);
});

test('a broken link shows an error, not a blank page', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/shelf/%E0%A4');
  await expect(page.getByRole('alert')).toContainText('broken');
});

test.describe('laptop', () => {
  test.use({ viewport: { width: 1440, height: 900 }, isMobile: false, hasTouch: false });

  test('About: one colour per screen, snapping, chapter dots; Home untouched', async ({ page }) => {
    await mockApi(page);
    await page.goto('/#/about');
    await expect(page.locator('html')).toHaveClass(/about-mode/);
    const heights = await page.locator('.chapter').evaluateAll((els) => els.map((e) => e.getBoundingClientRect().height));
    for (const h of heights) expect(h).toBeGreaterThanOrEqual(900); // each chapter fills the screen
    await page.getByRole('button', { name: 'Go to: Red flags' }).click();
    await expect(page.locator('#chapter-4')).toHaveClass(/in/);
    await expect(page.getByRole('button', { name: 'Go to: Red flags' })).toHaveAttribute('aria-current', 'true');
    // the headline follows the live share (the mock has 17% missing), never a stale claim
    await expect(page.locator('[data-missing-headline]')).toHaveText('17% of labels skip a number.');
    await page.getByRole('link', { name: 'About us' }).first().evaluate((a) => { location.hash = '#/'; });
    await expect(page.locator('html')).not.toHaveClass(/about-mode/); // snapping only on About
  });

  test('no stray focus line around the page after navigation', async ({ page }) => {
    await mockApi(page);
    await page.goto('/#/shelf/Paneer');
    await expect(page.locator('.row').first()).toBeVisible();
    expect(await page.locator('#main').evaluate((m) => getComputedStyle(m).outlineStyle)).toBe('none');
  });

  test('the "Ranked daily" sticker never covers the headline words', async ({ page }) => {
    await mockApi(page);
    await page.goto('/#/');
    const sticker = await page.locator('.hero .sticker').boundingBox();
    const mark = await page.locator('.hero mark').boundingBox();
    const overlaps = !(sticker.x > mark.x + mark.width || sticker.x + sticker.width < mark.x
      || sticker.y > mark.y + mark.height || sticker.y + sticker.height < mark.y);
    expect(overlaps).toBe(false);
  });
});

test.describe('compare, improved', () => {
  const URL3 = '/#/compare?c=8906000000013,8906000000020,8906000000037';

  test('verdict cards: shelf rank, nutrients won, flags; the ranking nutrient is starred', async ({ page }) => {
    await mockApi(page);
    await page.goto(URL3);
    const cards = page.locator('.verdict');
    await expect(cards).toHaveCount(3);
    await expect(cards.nth(0)).toContainText('#1 of 4 on Paneer · protein');
    await expect(cards.nth(2)).toContainText('all checks verified');
    await expect(cards.nth(0)).toContainText('♛ best on');
    await expect(page.locator('.key-row')).toContainText('Protein');
    await expect(page.locator('.key-row')).toContainText('sets the shelf rank');
    await expect(page.locator('tbody th', { hasText: /^Sugar/ })).toContainText('less is better');
  });

  test('rows nobody reports fold into one note (no wall of N/A)', async ({ page }) => {
    await mockApi(page);
    await page.goto('/#/compare?c=8906000000013,8906000000020'); // neither lists carbs, fibre, fat, trans fat or sodium
    await expect(page.locator('tr', { hasText: 'Sodium' })).toHaveCount(0);
    await expect(page.getByText(/Not on any of these labels: carbs, fibre, fat, trans fat, sodium/)).toBeVisible();
  });

  test('flags are named, unverified ones expandable', async ({ page }) => {
    await mockApi(page);
    await page.goto('/#/compare?c=8906000000037,8906000000044');
    const flags = page.locator('tr', { hasText: 'Flags' });
    await expect(flags.locator('td').nth(0)).toContainText('All clear');
    await expect(flags.locator('td').nth(1)).toContainText('High sat fat');
    await flags.getByText('1 unverified').click();
    await expect(flags.locator('td').nth(1)).toContainText('Trans fat');
  });

  test('overlaid fingerprints: one shape per product; a legend brings it forward', async ({ page }) => {
    await mockApi(page);
    await page.goto(URL3);
    await expect(page.locator('.ov-shape')).toHaveCount(3);
    const legend = page.locator('.legend').nth(1);
    await legend.click();
    await expect(legend).toHaveAttribute('aria-pressed', 'true');
    await expect(page.locator('.ov-shape.front')).toHaveAttribute('data-series', '1');
  });

  test('remove and add right on Compare; the URL (and tray) follow', async ({ page }) => {
    await mockApi(page);
    await page.goto(URL3);
    await page.getByRole('button', { name: /Remove Namdharis · Paneer Low Fat/ }).click();
    await expect(page).toHaveURL(/c=8906000000013,8906000000037$/);
    await expect(page.locator('.verdict')).toHaveCount(2);
    await page.getByRole('searchbox', { name: /search a product to add/i }).fill('akshayakalpa');
    await page.getByRole('button', { name: 'Search' }).click();
    await page.getByRole('button', { name: /^Add Akshayakalpa · High Protein Paneer/ }).click();
    await expect(page.locator('.verdict')).toHaveCount(3);
    await expect(page).toHaveURL(/8906000000044/);
  });

  test('share copies the link when the share sheet is unavailable', async ({ page, context }) => {
    await context.grantPermissions(['clipboard-read', 'clipboard-write']);
    await mockApi(page);
    await page.goto(URL3);
    await page.evaluate(() => { delete navigator.share; Object.defineProperty(navigator, 'share', { value: undefined }); });
    await page.getByRole('button', { name: 'Share ↗' }).click();
    await expect(page.getByText('Link copied')).toBeVisible();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toContain('#/compare?c=');
  });

  test('starting from an empty Compare: search and add', async ({ page }) => {
    await mockApi(page);
    await page.goto('/#/compare');
    await expect(page.getByRole('heading', { name: 'Pick products to compare' })).toBeVisible();
  });
});

test('the shelf band drifts slowly, can be swiped, and the pause button stops it', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/');
  const band = page.locator('#marquee');
  await expect(band.locator('a').first()).toBeVisible();
  const at = () => band.evaluate((b) => b.scrollLeft);
  const a = await at();
  await page.waitForTimeout(1000);
  const drift = (await at()) - a;
  expect(drift).toBeGreaterThan(10); // it moves on its own...
  expect(drift).toBeLessThan(80); // ...at a calm ~45 px/s
  await band.evaluate((b) => { b.dispatchEvent(new Event('touchstart')); b.scrollLeft += 60; }); // a swipe
  const swiped = await at();
  await page.waitForTimeout(800);
  expect(Math.abs((await at()) - swiped)).toBeLessThan(3); // holds still while you read
  await page.getByRole('button', { name: /pause the moving shelf names/i }).click();
  await page.waitForTimeout(3000); // past the resume delay
  const p1 = await at();
  await page.waitForTimeout(700);
  expect(Math.abs((await at()) - p1)).toBeLessThan(2); // paused stays paused
});

test('brand first: rows lead with the brand people remember, product name underneath', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/shelf/Paneer');
  const row = page.locator('.row').nth(2); // iD's paneer
  await expect(row.locator('.row-name')).toHaveText(/iD$/);
  await expect(row.locator('.row-name')).toHaveCSS('text-transform', 'uppercase');
  await expect(row.locator('.row-meta')).toContainText('High Protein Paneer');
  await page.goto('/#/p/8906000000037');
  await expect(page.locator('.brand-big')).toHaveText('iD');
  await page.goto('/#/p/8906000000051'); // no brand on record: the name is the headline
  await expect(page.locator('.brand-big')).toHaveCount(0);
});

test('searching a shelf word opens that shelf, ranked; product search is one tap away', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/');
  await page.getByRole('searchbox').fill('Paneer');
  await page.getByRole('searchbox').press('Enter');
  await expect(page).toHaveURL(/#\/shelf\/Paneer\?from=search/);
  await expect(page.locator('h1')).toHaveText('Paneer');
  await expect(page.locator('.row .rank').first()).toHaveText('1'); // a ranked leaderboard
  await page.getByRole('link', { name: /Search all products for/ }).click();
  await expect(page).toHaveURL(/all=1/);
  await expect(page.locator('.row')).toHaveCount(5); // plain product results, not redirected again
  await page.goto('/#/search?q=wai%20wai');
  await expect(page.getByText(/result/)).toBeVisible(); // not a shelf word: product search
});

test('contact: LinkedIn in every footer and on About us, opening a new tab safely', async ({ page }) => {
  await mockApi(page);
  for (const path of ['/#/', '/#/shelf/Paneer']) {
    await page.goto(path);
    const link = page.locator('.site-footer').getByRole('link', { name: /Samaresh M S · LinkedIn/ });
    await expect(link).toHaveAttribute('href', 'https://www.linkedin.com/in/samaresh-m-s-882b931a0/');
    await expect(link).toHaveAttribute('rel', /noopener/);
  }
  await page.goto('/#/about');
  await expect(page.getByRole('link', { name: /Say hi on LinkedIn/ })).toHaveAttribute('target', '_blank');
});

test('pack sizes of one product: one leaderboard row, and the product lists its other packs', async ({ page }) => {
  await mockApi(page);
  await page.goto('/#/shelf/Paneer');
  await expect(page.locator('.row', { hasText: '500g' })).toHaveCount(0); // not a second row
  await expect(page.locator('.row[data-code="8906000000037"]')).toContainText('2 versions');
  await page.goto('/#/p/8906000000037');
  await expect(page.getByRole('heading', { name: 'Other packs and label versions' })).toBeVisible();
  await page.getByRole('link', { name: 'High Protein Paneer 500g' }).click();
  await expect(page).toHaveURL(/8906000000068/);
  await expect(page.locator('.rank-sticker')).toContainText('#3'); // ranked with its family
});
