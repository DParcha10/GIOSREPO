// Signing in and out, and what a signed-out visitor can reach.
import { test, expect, ADMIN } from './fixtures.js';

test.describe('signed out', () => {
  test.use({ storageState: { cookies: [], origins: [] } });

  test('the map sends a signed-out visitor to the sign-in page', async ({ page }) => {
    await page.goto('/map');
    await expect(page).toHaveURL(/\/login$/);
    await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible();
  });

  test('a wrong password says so and stays on the sign-in page', async ({ page }) => {
    await page.goto('/login');
    await page.getByLabel('Username').fill(ADMIN.username);
    await page.getByLabel('Password').fill('not-the-password');
    await page.getByRole('button', { name: 'Sign in' }).click();
    await expect(page.getByText('That username and password don’t match.')).toBeVisible();
    await expect(page).toHaveURL(/\/login$/);
  });

  test('the API refuses requests without a session', async ({ request }) => {
    const res = await request.get('/api/v1/drone/photogrammetry/tasks');
    expect(res.status()).toBe(401);
  });
});

test('signing out ends the session', async ({ page }) => {
  await page.goto('/map');
  await expect(page.locator('.leaflet-container').first()).toBeVisible();
  await page.getByRole('button', { name: 'Sign out' }).click();
  await page.goto('/map');
  await expect(page).toHaveURL(/\/login$/);
});
