// The map page: it loads, the basemap draws, and the layer switches ask the server
// for the right tiles.
import { test, expect, snap } from './fixtures.js';

test('the map loads with its basemap and no script errors', async ({ page }, testInfo) => {
  await page.goto('/map');
  const map = page.locator('.leaflet-container').first();
  await expect(map).toBeVisible();
  // The default basemap is Esri's light grey canvas; its tiles were requested and drawn.
  await expect.poll(() => page.outsideRequests.some((u) => u.includes('World_Light_Gray_Base'))).toBe(true);
  await expect(map.locator('.leaflet-tile-loaded').first()).toBeVisible();
  await snap(page, testInfo, 'map-default');
  expect(page.pageErrors, page.pageErrors.map(String).join('\n')).toEqual([]);
});

test('the basemap switch changes the tiles', async ({ page }) => {
  await page.goto('/map');
  await expect(page.locator('.leaflet-container').first()).toBeVisible();
  await page.getByRole('button', { name: 'Satellite', exact: true }).click();
  await expect.poll(() => page.outsideRequests.some((u) => u.includes('World_Imagery'))).toBe(true);
  await page.getByRole('button', { name: 'Topo', exact: true }).click();
  await expect.poll(() => page.outsideRequests.some((u) => u.includes('World_Topo_Map'))).toBe(true);
});

test('the terrain layer asks Tiepoint for elevation tiles', async ({ page }) => {
  await page.goto('/map');
  await expect(page.locator('.leaflet-container').first()).toBeVisible();
  const terrainTile = page.waitForRequest((req) => {
    const u = new URL(req.url());
    return u.host === new URL(page.url()).host && /\/tiles?\//.test(u.pathname) && /terrain|dem/i.test(u.pathname + u.search);
  });
  await page.getByRole('button', { name: /^Terrain/ }).click();
  const req = await terrainTile;
  const res = await req.response();
  // Online the tile is Copernicus DEM. Offline the server can't read it, so it either
  // refuses (503) or sends a tile stamped SIMULATED; either way it is labelled.
  expect([200, 503]).toContain(res.status());
  if (res.status() === 200) expect((await res.allHeaders())['x-tiepoint-source']).toBeTruthy();
  expect(page.pageErrors).toEqual([]);
});
