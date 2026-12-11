// Real drone processing from the browser: upload photos with a GCP file, follow the
// run on the stand-in node, check the results and the checkpoint accuracy report,
// download every export and put the orthophoto on the map.
import { test, expect, snap, dronePhotos, GCP_FILE } from './fixtures.js';

async function openProcessing(page) {
  await page.goto('/map');
  await expect(page.locator('.leaflet-container').first()).toBeVisible();
  // Drone processing lives in the Tools drawer, which lists the map's tools by name.
  await page.getByRole('button', { name: /^Tools/ }).click();
  const tools = page.getByRole('dialog', { name: 'Tools' });
  await tools.getByPlaceholder(/Search tools/).fill('drone');
  await tools.getByRole('button', { name: 'ODM Drone Queue' }).click();
  await page.getByRole('button', { name: 'Process My Photos' }).click();
  await expect(page.getByText(/Processing node ready: ODM 3\.5\.6, 8 CPU cores/)).toBeVisible();
}

test('needs at least three photos', async ({ page }) => {
  await openProcessing(page);
  await page.getByLabel(/^Drone photos/).setInputFiles(dronePhotos(['IMG_0001.JPG', 'IMG_0002.JPG']));
  await page.getByRole('button', { name: 'Upload and process' }).click();
  await expect(page.getByText('Pick at least 3 overlapping photos.')).toBeVisible();
});

test('photos without GPS and without a GCP file are refused before processing', async ({ page }) => {
  await openProcessing(page);
  await page.getByLabel(/^Drone photos/).setInputFiles(dronePhotos());
  await page.getByRole('button', { name: 'Upload and process' }).click();
  await expect(page.getByText(/have no GPS position tags and no GCP file was given/)).toBeVisible();
});

test('upload, process, check accuracy, download and show on the map', async ({ page }, testInfo) => {
  await openProcessing(page);

  await page.getByLabel('Project name').fill('E2E field survey');
  await page.getByLabel(/^Drone photos/).setInputFiles(dronePhotos());
  await expect(page.getByText(/^3 photos, /)).toBeVisible();
  await page.getByLabel(/^Ground control points/).setInputFiles(GCP_FILE);
  await page.getByLabel(/^Names of points in the GCP file/).fill('CP1, CP2, CP3');
  await page.getByLabel('Feature quality').selectOption('low');
  await snap(page, testInfo, 'processing-form');

  await page.getByRole('button', { name: 'Upload and process' }).click();

  const run = page.locator('div.rounded-xl', { has: page.getByText('E2E field survey', { exact: true }) }).last();
  await expect(run).toBeVisible();
  // The panel polls every few seconds; the mock node finishes in about five.
  await expect(run.getByText('Processing completed')).toBeVisible({ timeout: 60_000 });
  await expect(run.getByText('100%')).toBeVisible();
  await expect(run.getByText('5.00 cm/px')).toBeVisible();
  await expect(run.getByText('48,213')).toBeVisible();

  // Every export link answers with the right kind of file (the session cookie carries the login).
  const expected = {
    'Orthophoto (COG)': 'image/tiff',
    'DSM (COG)': 'image/tiff',
    'DTM (COG)': 'image/tiff',
    'Point cloud (LAZ)': 'application/octet-stream',
    'Quality report (PDF)': 'application/pdf',
  };
  for (const [label, type] of Object.entries(expected)) {
    const href = await run.getByRole('link', { name: label }).getAttribute('href');
    const res = await page.request.get(href);
    expect(res.status(), `${label} download`).toBe(200);
    expect(res.headers()['content-type']).toContain(type);
  }

  // Checkpoint accuracy (ASPRS Edition 2): vertical comes from the DSM straight away.
  const accuracy = page.locator('div.space-y-3', { has: page.getByText('Checkpoint accuracy', { exact: true }) }).last();
  await expect(accuracy.getByText('Vertical RMSE (DSM)')).toBeVisible();
  await expect(accuracy.getByText('2.2 cm', { exact: true })).toBeVisible();
  await expect(accuracy.getByText('2.5 cm class')).toBeVisible();
  await expect(accuracy.getByText('3 checkpoints', { exact: true })).toBeVisible();
  await expect(accuracy.getByText(/this test was performed using ONLY 3 checkpoints/).first()).toBeVisible();
  await expect(accuracy.getByText(/At least 30 checkpoints/).first()).toBeVisible();

  // Horizontal needs the targets marked on the orthophoto: mark CP1 a little off its surveyed spot.
  const miniMap = accuracy.locator('.leaflet-container');
  await expect(miniMap).toBeVisible();
  await expect(miniMap.locator('.leaflet-tile-loaded').first()).toBeVisible();
  const cp1Row = accuracy.locator('tr', { hasText: 'CP1' });
  await cp1Row.getByRole('button', { name: 'Mark', exact: true }).click();
  await expect(accuracy.getByText(/Click the centre of target/)).toBeVisible();
  const box = await miniMap.boundingBox();
  // FlyTo centres the map on CP1; click 15 px to its right.
  await page.waitForTimeout(800);
  await page.mouse.click(box.x + box.width / 2 + 15, box.y + box.height / 2);
  await expect(cp1Row.getByRole('button', { name: 'Re-mark' })).toBeVisible();
  await expect(cp1Row.locator('td').nth(1)).not.toHaveText('–');
  await snap(page, testInfo, 'accuracy-report');

  // The checkpoint survey's own accuracy is folded in on Recompute.
  await accuracy.getByLabel(/survey RMSE, vertical/).fill('0.5');
  await accuracy.getByRole('button', { name: 'Recompute' }).click();
  await expect(accuracy.getByText(/Checkpoint survey at least twice as accurate as the product, vertical/).first()).toBeVisible();

  for (const [label, type] of [['PDF', 'application/pdf'], ['CSV', 'text/csv']]) {
    const href = await accuracy.getByRole('link', { name: label }).getAttribute('href');
    const res = await page.request.get(href);
    expect(res.status(), `accuracy ${label}`).toBe(200);
    expect(res.headers()['content-type']).toContain(type);
  }
  const csv = await (await page.request.get(await accuracy.getByRole('link', { name: 'CSV' }).getAttribute('href'))).text();
  expect(csv).toContain('CP1');

  // Putting the orthophoto on the main map closes the queue and zooms to the survey.
  const odmTile = page.waitForResponse((r) => /\/photogrammetry\/tasks\/[^/]+\/tiles\/\d+\/\d+\/\d+\.png/.test(r.url()) && r.status() === 200);
  await run.getByRole('button', { name: 'Show ORTHOPHOTO on map' }).click();
  await expect(page.getByRole('button', { name: 'Process My Photos' })).toBeHidden();
  await odmTile;
  await page.waitForTimeout(1500); // let the fly-to animation finish for the picture
  await snap(page, testInfo, 'orthophoto-on-map');
  expect(page.pageErrors, page.pageErrors.map(String).join('\n')).toEqual([]);
});
