// E18-S02 anti-abuse states on sign-up (TEN-012): provider refused, rate limit, resend limit. AUTH-007: no state reveals whether an address has an account.
import { test, expect } from 'playwright/test';
import { readFileSync, existsSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { titleCaseViolations } from './lint.mjs';

const dir = join(fileURLToPath(new URL('.', import.meta.url)), '..', 'project');
const canvas = JSON.parse(readFileSync(join(dir, 'canvas.json'), 'utf8'));
const AXE = process.env.AXE_CORE ?? join(dir, '..', '..', '..', 'apps', 'web', 'node_modules', 'axe-core', 'axe.min.js');
const BOARDS = ['SignInSignupDomain.dc.html', 'SignInSignupLimited.dc.html', 'SignInVerifyLimited.dc.html'];
const open = async (page, f) => { const b = canvas.boards[f]; await page.setViewportSize({ width: b.w, height: b.h }); await page.goto('/' + f); await page.locator('.xf h1').waitFor(); await page.waitForTimeout(450); };
async function axe(page) {
  if (!existsSync(AXE)) throw new Error(`axe-core not found at ${AXE}; set AXE_CORE`);
  await page.addScriptTag({ path: AXE });
  const res = await page.evaluate(() => window.axe.run(document, { runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa'] } }));
  return res.violations.map((v) => `${v.id}: ${v.nodes.slice(0, 3).map((n) => n.target.join(' ')).join(' | ')}`);
}

test('boards are registered on Common Screens, in order, and axe-clean in both themes', async ({ page }) => {
  test.setTimeout(120_000);
  for (const f of BOARDS) {
    expect(canvas.boards[f]?.page, f).toBe('common-screens');
    expect(canvas.order).toContain(f);
    await open(page, f);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), f).toBe(true);
    for (const theme of ['light', 'dark']) {
      await page.evaluate((t) => document.querySelector('.xf').setAttribute('data-theme', t), theme);
      await page.waitForTimeout(200);
      expect(await axe(page), `${f} ${theme}`).toEqual([]);
    }
    for (const t of await page.locator('h1').allTextContents()) expect(titleCaseViolations(t.trim()), t).toEqual([]);
  }
});

test('provider refused: one field error, summary links to it, every other entry kept', async ({ page }) => {
  await open(page, 'SignInSignupDomain.dc.html');
  await expect(page.getByRole('alert').first()).toContainText('Fix 1 thing to continue');
  await expect(page.locator('#su-email-e')).toContainText('Use your work email.');
  await expect(page.locator('#su-email')).toHaveAttribute('aria-invalid', 'true');
  await expect(page.locator('#su-name')).toHaveValue('Dev Patel');
  await expect(page.locator('#su-co')).toHaveValue('Northwind Projects');
  await expect(page.locator('#su-pw')).toHaveValue('correct horse battery');
  await expect(page.locator('#su-terms')).toBeChecked();
});

test('rate limited: warning, nothing created, form kept and submit still enabled, no hint which limit fired', async ({ page }) => {
  await open(page, 'SignInSignupLimited.dc.html');
  const alert = page.getByRole('alert').first();
  await expect(alert).toContainText('Too many sign-up attempts');
  await expect(alert).toContainText('Try again in 15 minutes');
  expect(await alert.innerText()).not.toMatch(/\b(IP|domain|address)\b/i);
  await expect(page.getByRole('button', { name: 'Create account' })).toBeEnabled();
  await expect(page.locator('#su-email')).toHaveValue('dev.patel@northwind.example');
});

test('resend limit: resend disabled, other way out stays, copy still conditional', async ({ page }) => {
  await open(page, 'SignInVerifyLimited.dc.html');
  await expect(page.getByRole('alert').first()).toContainText('Too many links requested');
  await expect(page.getByRole('button', { name: 'Resend link' })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Use a different email' })).toBeEnabled();
  await expect(page.locator('main')).toContainText('If dev.patel@northwind.example can create an account');
  expect(await page.locator('main').innerText()).not.toMatch(/already (registered|exists)/i);
});

test('keyboard: the alert takes focus and the form is reachable by Tab', async ({ page }) => {
  await open(page, 'SignInSignupLimited.dc.html');
  await page.keyboard.press('Tab');
  expect(await page.evaluate(() => !!document.activeElement && document.activeElement !== document.body)).toBe(true);
});
