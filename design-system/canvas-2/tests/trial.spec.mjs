// E30-S08 to E30-S10, 30-day trial: Google button, company step, emailed link, Google problems, days left, ended, first run.
import { test, expect } from 'playwright/test';
import { readFileSync, readdirSync, existsSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { titleCaseViolations } from './lint.mjs';

const dir = join(fileURLToPath(new URL('.', import.meta.url)), '..', 'project');
const canvas = JSON.parse(readFileSync(join(dir, 'canvas.json'), 'utf8'));
const css = readFileSync(join(dir, 'xlr8flo.css'), 'utf8');
const AXE = process.env.AXE_CORE ?? join(dir, '..', '..', '..', 'apps', 'web', 'node_modules', 'axe-core', 'axe.min.js');
const boards = readdirSync(dir).filter((f) => /^Tr\w+\.dc\.html$/.test(f));
const open = async (page, name) => { const f = `${name}.dc.html`, b = canvas.boards[f]; await page.setViewportSize({ width: b.w, height: b.h }); await page.goto('/' + f); await page.locator('.xf h1').waitFor(); await page.waitForTimeout(450); };
const strip = (page) => page.getByRole('region', { name: 'Organization status' });
const google = (page) => page.getByRole('button', { name: 'Continue with Google' });
async function axe(page) {
  if (!existsSync(AXE)) throw new Error(`axe-core not found at ${AXE}; set AXE_CORE`);
  await page.addScriptTag({ path: AXE });
  const res = await page.evaluate(() => window.axe.run(document, { runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa'] } }));
  return res.violations.map((v) => `${v.id}: ${v.nodes.slice(0, 3).map((n) => n.target.join(' ')).join(' | ')}`);
}

test('the full set is present', () => expect(boards).toHaveLength(39));
for (const f of boards) test(`${f}: listed, no sideways scroll, title case, axe in light and dark`, async ({ page }) => {
  expect(canvas.boards[f].page).toBe('common-screens');
  await open(page, f.replace('.dc.html', ''));
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  for (const theme of ['light', 'dark']) {
    await page.evaluate((t) => document.querySelector('.xf').setAttribute('data-theme', t), theme);
    await page.waitForTimeout(450);
    expect(await axe(page), theme).toEqual([]);
  }
  for (const t of await page.locator('h1, h2, h3').allTextContents()) expect(titleCaseViolations(t.trim()), t).toEqual([]);
});

// E-5: the brand colours live on the Google button and its logo, nowhere else
const strayGoogle = (text) => text.split('\n').filter((l) => /#(FFFFFF|747775|1F1F1F|131314|8E918F|E3E3E3|4285F4|34A853|FBBC05|EA4335)\b/i.test(l) && !/\.btn\.google|^\.g-[bgyr] /.test(l.trim()) && !/^\s*--/.test(l));
test('Google colours are used by the Google button only', () => {
  expect(strayGoogle(css)).toEqual([]);
  expect(strayGoogle('.card { border-color: #747775; }')).toHaveLength(1);   // planted
});

test('without the trial, the original sign-in and sign-up boards show no Google button', async ({ page }) => {
  for (const f of ['SignIn', 'SignInSignup']) { await open(page, f); await expect(google(page)).toHaveCount(0); await expect(page.locator('main')).not.toContainText('30 days'); }
});

test('Google path: button, opening, company step, errors, then two-step setup', async ({ page }) => {
  await open(page, 'TrSignUp');
  await google(page).focus(); await page.keyboard.press('Enter');
  await expect(page.getByRole('button', { name: 'Opening Google' })).toBeDisabled();
  await expect(page.locator('h1')).toHaveText('Name Your Company');
  await page.getByRole('button', { name: 'Start 30-day trial' }).click();
  await expect(page.getByRole('alert')).toContainText('Fix 2 things to continue');
  await expect(page.getByRole('alert')).toBeFocused();
  await expect(page.locator('#tc-co')).toHaveAttribute('aria-invalid', 'true');
  await page.locator('#tc-co').fill('Northwind Projects'); await page.locator('#tc-terms').check();
  await page.getByRole('button', { name: 'Start 30-day trial' }).click();
  await expect(page.locator('h1')).toHaveText('Secure Your Account');
});

test('each Google problem says nothing was created, keeps typed input and never the password', async ({ page }) => {
  for (const [f, text] of [['TrGCancelled', 'You left Google before finishing'], ['TrGExpired', 'took too long'], ['TrGDown', 'We could not reach Google'], ['TrGAddress', 'verify this email ourselves']]) {
    await open(page, f);
    await expect(page.getByRole('alert')).toContainText(text); await expect(page.getByRole('alert')).toContainText('Nothing was created');
    await expect(page.locator('#su-name')).toHaveValue('Dev Patel'); await expect(page.locator('#su-email')).toHaveValue('dev.patel@northwind.example');
    await expect(page.locator('#su-pw')).toHaveValue('');
  }
  await open(page, 'TrGRegistered'); await expect(page.locator('#si-email')).toHaveValue('dev.patel@northwind.example'); await expect(page.locator('#si-pw')).toHaveValue('');
});

test('days left: absent at 30, info at 14, warning at 3, nothing in the strip can be operated', async ({ page }) => {
  await open(page, 'TrHome'); await expect(strip(page)).toHaveCount(0);
  await open(page, 'TrDays14'); await expect(strip(page)).toContainText('Your Trial Ends in 14 Days'); await expect(strip(page).locator('.is-info')).toHaveCount(1);
  await expect(page.getByRole('button', { name: 'New Requisition' })).toBeVisible();
  await open(page, 'TrDays3'); await expect(strip(page).locator('.is-warn')).toHaveCount(1);
  expect(await strip(page).locator('a, button, input, [tabindex]').count()).toBe(0);
});

test('ended: read and export stay, writes are absent, copy differs by role, access-ended names the deletion date', async ({ page }) => {
  for (const f of ['TrEnded', 'TrEndedMember']) {
    await open(page, f); await expect(strip(page)).toContainText('Your data is safe');
    await expect(page.getByRole('button', { name: 'Export' })).toBeVisible(); await expect(page.getByRole('button', { name: 'New Requisition' })).toHaveCount(0);
  }
  await expect(strip(page)).toContainText('Ask your organization administrator');
  await open(page, 'TrOver'); await expect(page.locator('main')).toContainText('23 Apr 2027'); await expect(page.getByRole('button', { name: 'Export' })).toHaveCount(0);
});

test('first run: three steps, ticks follow the data, one line when complete', async ({ page }) => {
  await open(page, 'TrHome'); await expect(page.locator('.tn-steps .btn')).toHaveCount(3);
  await open(page, 'TrHomePart'); await expect(page.locator('.tn-steps .btn')).toHaveCount(2); await expect(page.locator('.tn-steps .is-ok')).toContainText('Done');
  await open(page, 'TrHomeDone'); await expect(page.locator('.tn-steps')).toHaveCount(0); await expect(page.locator('main')).toContainText('Setup is complete');
});

test('disconnecting Google is offered only when a password exists', async ({ page }) => {
  await open(page, 'TrPreferences'); await expect(page.getByRole('button', { name: 'Disconnect Google' })).toHaveCount(0); await expect(page.locator('#sign-in-methods')).toContainText('only way to sign in');
  await open(page, 'TrBoth'); await expect(page.getByRole('button', { name: 'Disconnect Google' })).toBeVisible();
});

test('phone: every control in the form is at least 44px tall', async ({ page }) => {
  for (const f of ['TrSignUpW375', 'TrCompanyW375', 'TrHomeW375']) {
    await open(page, f);
    const small = await page.locator('main .btn, main .inp').evaluateAll((els) => els.filter((e) => e.getBoundingClientRect().height < 44).map((e) => e.textContent || e.id));
    expect(small, f).toEqual([]);
  }
});
