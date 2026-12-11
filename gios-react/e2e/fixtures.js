// Shared test setup: keeps the browser off the internet and records page errors.
import { test as base, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import zlib from 'node:zlib';

export const HERE = path.dirname(fileURLToPath(import.meta.url));
export const ADMIN = { username: 'admin', password: process.env.E2E_ADMIN_PASSWORD || 'tiepoint-e2e-password' };

// A 256x256 light grey PNG, served in place of every outside map tile so the
// basemap draws without the internet.
function greyTile() {
  const size = 256;
  const raw = Buffer.alloc((size * 3 + 1) * size, 0xd6);
  for (let y = 0; y < size; y += 1) raw[y * (size * 3 + 1)] = 0; // filter byte per row
  const crcTable = Array.from({ length: 256 }, (_, n) => {
    let c = n;
    for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    return c >>> 0;
  });
  const crc = (buf) => {
    let c = 0xffffffff;
    for (const b of buf) c = crcTable[(c ^ b) & 0xff] ^ (c >>> 8);
    return (c ^ 0xffffffff) >>> 0;
  };
  const chunk = (type, data) => {
    const len = Buffer.alloc(4); len.writeUInt32BE(data.length);
    const td = Buffer.concat([Buffer.from(type), data]);
    const sum = Buffer.alloc(4); sum.writeUInt32BE(crc(td));
    return Buffer.concat([len, td, sum]);
  };
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0); ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8; ihdr[9] = 2; // 8-bit RGB
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', ihdr), chunk('IDAT', zlib.deflateSync(raw)), chunk('IEND', Buffer.alloc(0)),
  ]);
}
const GREY_TILE = greyTile();

export const test = base.extend({
  // Every request to another host is answered here: map tiles get a grey tile,
  // everything else (fonts, analytics, CDNs) is refused. The list of hosts that
  // were asked for is kept so a test can check the basemap really loaded.
  page: async ({ page, baseURL }, use, testInfo) => {
    const own = new URL(baseURL).host;
    const outside = [];
    const pageErrors = [];
    await page.route('**/*', (route) => {
      const url = new URL(route.request().url());
      if (url.host === own || url.protocol === 'data:' || url.protocol === 'blob:') return route.continue();
      outside.push(url.href);
      if (/\/tile\/\d+\/\d+\/\d+|\/\d+\/\d+\/\d+\.(png|jpg|jpeg|webp)/.test(url.pathname)) {
        return route.fulfill({ status: 200, contentType: 'image/png', body: GREY_TILE });
      }
      return route.abort('blockedbyclient');
    });
    page.on('pageerror', (err) => pageErrors.push(err));
    page.outsideRequests = outside;
    page.pageErrors = pageErrors;
    await use(page);
    if (pageErrors.length) {
      await testInfo.attach('page-errors', { body: pageErrors.map((e) => e.stack || String(e)).join('\n\n') });
    }
    // On CI, also print what the page showed when a test failed, so the job log alone
    // is enough to see why (the HTML report is an artifact that has to be downloaded).
    if (process.env.CI && testInfo.status !== testInfo.expectedStatus && !page.isClosed()) {
      const snapshot = await page.locator('body').ariaSnapshot({ timeout: 5000 }).catch((e) => `(no snapshot: ${e.message})`);
      console.log(`\n--- Page at failure: ${page.url()} ---\n${snapshot.slice(0, 6000)}\n--- end of page ---`);
      if (pageErrors.length) console.log(pageErrors.map((e) => e.stack || String(e)).join('\n\n'));
    }
  },
});

export { expect };

/** Three small JPEGs named like the photos in fixtures/gcp_list.txt. */
export function dronePhotos(names = ['IMG_0001.JPG', 'IMG_0002.JPG', 'IMG_0003.JPG']) {
  const jpeg = fs.readFileSync(path.join(HERE, 'fixtures', 'photo.jpg'));
  return names.map((name) => ({ name, mimeType: 'image/jpeg', buffer: jpeg }));
}

export const GCP_FILE = path.join(HERE, 'fixtures', 'gcp_list.txt');

/** Saves a full-page picture next to the test results, for the PR and for review. */
export async function snap(page, testInfo, name) {
  const file = testInfo.outputPath(`${name}.png`);
  await page.screenshot({ path: file });
  await testInfo.attach(name, { path: file, contentType: 'image/png' });
}
