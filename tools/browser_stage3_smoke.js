// The Systembolaget entry point. Works with or without provider access: only the search itself needs it.
async page => {
  const assert = (condition, message) => { if (!condition) throw new Error(message); };
  const base = new URL(page.url()).origin;
  await page.goto(base + '/');
  if (await page.locator('#id_username').count()) {
    await page.locator('#id_username').fill('demo');
    await page.locator('#id_password').fill('demo');
    await page.getByRole('button', {name: 'Logga in', exact: true}).click();
  }
  await page.getByRole('link', {name: 'Viner', exact: true}).click();
  assert(await page.getByRole('link', {name: 'Importera från Systembolaget', exact: true}).count() === 0, 'Wines offers a separate import entry');
  await page.getByRole('link', {name: 'Lägg till vin', exact: true}).click();
  const search = page.getByRole('button', {name: 'Sök på Systembolaget', exact: true});
  assert(await search.count() === 1, 'Add wine has no Systembolaget search');
  assert(await page.locator('#import-q').count() === 0, 'A second search field exists');
  const row = page.locator('#id_name').locator('xpath=ancestor::*[contains(@class,"name-with-action")]');
  assert(await row.getByRole('button', {name: 'Sök på Systembolaget', exact: true}).count() === 1, 'Search is not beside the name field');
  for (const width of [390, 320]) {
    await page.setViewportSize({width, height: 844});
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Phone layout overflow at ' + width);
  }
  await page.locator('#id_name').fill('Riesling');
  await search.click();
  await page.waitForURL(/\/wines\/import\//);
  assert(await page.getByRole('link', {name: 'Lägg in vinet manuellt', exact: true}).count() === 1, 'Import page offers no manual fallback');
  const groups = await page.locator('.wine-card select[name=article]').count();
  const notice = await page.locator('.notice').count();
  assert(groups > 0 || notice > 0, 'Import page showed neither results nor an outage message');
  const state = groups > 0 ? `${groups} grouped result row(s)` : 'an outage message';
  return `Stage 3 phone smoke passed: search beside Namn only, no overflow at 390/320 px, search reaches the import page with ${state}, manual fallback present.`;
}
