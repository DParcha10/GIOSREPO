// Signs in once through the real sign-in page and saves the session for the other tests.
import { test as setup, expect, ADMIN } from './fixtures.js';

setup('sign in as the admin user', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('link', { name: 'Sign in' }).click();
  await expect(page).toHaveURL(/\/login$/);

  await page.getByLabel('Username').fill(ADMIN.username);
  await page.getByLabel('Password').fill(ADMIN.password);
  await page.getByRole('button', { name: 'Sign in' }).click();

  await expect(page).toHaveURL(/\/map$/);
  await expect(page.locator('.leaflet-container').first()).toBeVisible();
  await page.context().storageState({ path: 'e2e/.auth/admin.json' });
});
