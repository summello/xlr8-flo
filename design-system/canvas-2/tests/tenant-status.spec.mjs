// E18-S06 suspended-tenant notice and E18-S09 demo-tenant banner: persistent strip, absent write controls,
// a refused write that keeps input, markers in the organization chooser, widths, axe in both themes.
import { test, expect } from 'playwright/test';
import { readFileSync, readdirSync, existsSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { titleCaseViolations } from './lint.mjs';

const dir = join(fileURLToPath(new URL('.', import.meta.url)), '..', 'project');
const canvas = JSON.parse(readFileSync(join(dir, 'canvas.json'), 'utf8'));
const AXE = process.env.AXE_CORE ?? join(dir, '..', '..', '..', 'apps', 'web', 'node_modules', 'axe-core', 'axe.min.js');
const boards = readdirSync(dir).filter((f) => /^(TenantStatus|Tn\w+)\.dc\.html$/.test(f));
const open = async (page, f) => { const b = canvas.boards[f]; await page.setViewportSize({ width: b.w, height: b.h }); await page.goto('/' + f); await page.locator('.xf h1').waitFor(); await page.waitForTimeout(450); };
async function axe(page) {
  if (!existsSync(AXE)) throw new Error(`axe-core not found at ${AXE}; set AXE_CORE`);
  await page.addScriptTag({ path: AXE });
  const res = await page.evaluate(() => window.axe.run(document, { runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa'] } }));
  return res.violations.map((v) => `${v.id}: ${v.nodes.slice(0, 3).map((n) => n.target.join(' ')).join(' | ')}`);
}
const strip = (page) => page.getByRole('region', { name: 'Organization status' });
// the two gates: nothing in the strip can be operated, and a suspended page offers no write control
const dismissers = (page) => strip(page).locator('button, a, input, [tabindex]').count();
const WRITES = /^(New |Approve|Reject|Return for|Add |Edit|Delete|Save|Post )/;
const writeControls = (page) => page.locator('main').getByRole('button', { name: WRITES }).count();

test('every board: renders, no sideways scroll, no clipped strip, axe in light and dark', async ({ page }) => {
  test.setTimeout(180_000);
  expect(boards).toHaveLength(22);
  for (const f of boards) {
    await open(page, f);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), f).toBe(true);
    for (const theme of ['light', 'dark']) {
      await page.evaluate((t) => document.querySelector('.xf').setAttribute('data-theme', t), theme);
      await page.waitForTimeout(200);
      expect(await axe(page), `${f} ${theme}`).toEqual([]);
    }
    for (const t of await page.locator('h1, h2, h3, [role=columnheader]').allTextContents()) expect(titleCaseViolations(t.trim()), `${f}: "${t}"`).toEqual([]);
  }
});

test('the strip pins with the header and cannot be dismissed', async ({ page }) => {
  for (const f of ['TenantStatus.dc.html', 'TnDemo.dc.html', 'TnDemoW375.dc.html', 'TnSuspW375.dc.html']) {
    await open(page, f);
    await page.setViewportSize({ width: canvas.boards[f].w, height: 320 });
    await page.evaluate(() => scrollTo(0, 9999));
    await expect(strip(page), f).toBeInViewport({ ratio: 1 });
    expect(await dismissers(page), f).toBe(0);
  }
  // planted: a close button in the strip is caught
  await page.evaluate(() => document.querySelector('.tn').insertAdjacentHTML('beforeend', '<button>Dismiss</button>'));
  expect(await dismissers(page)).toBe(1);
});

test('suspended: writes are absent and say why, export stays, copy differs by role', async ({ page }) => {
  await open(page, 'TenantStatus.dc.html');
  await expect(strip(page)).toContainText('Read-only until 8 Jan 2027. Export what you need');
  expect(await writeControls(page)).toBe(0);
  await page.getByRole('button', { name: 'Export' }).click();
  await expect(page.locator('.toast')).toContainText('Export started');
  await open(page, 'TnSuspMember.dc.html');
  await expect(strip(page)).toContainText('Ask your organization administrator');
  await expect(strip(page)).not.toContainText('support');
  await open(page, 'TnSuspDetail.dc.html');
  expect(await writeControls(page)).toBe(0);
  await expect(page.locator('#tn-why')).toContainText('no decision or comment can be recorded');
  await open(page, 'TnSuspCreate.dc.html');
  await expect(page.getByRole('heading', { name: 'Read-Only Organization' })).toBeVisible();
  // planted: the same detector finds the write controls on a page that is not suspended
  await open(page, 'TnDemo.dc.html');
  expect(await writeControls(page)).toBeGreaterThan(0);
});

test('keyboard: a refused submit takes focus, keeps what was typed, never a disabled button', async ({ page }) => {
  await open(page, 'TnSuspRefused.dc.html');
  await page.getByLabel('Title').fill('Typed before suspension');
  const submit = page.getByRole('button', { name: 'Submit Requisition' });
  await expect(submit).toBeEnabled();
  await submit.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('alert')).toContainText('was not submitted');
  await expect(page.getByRole('alert')).toBeFocused();
  await expect(page.getByLabel('Title')).toHaveValue('Typed before suspension');
});

test('demo, both, ended and chooser states', async ({ page }) => {
  await open(page, 'TnDemo.dc.html');
  await expect(strip(page)).toContainText('Demo Organization');
  await expect(strip(page).locator('svg')).toHaveCount(1);
  await open(page, 'TnDemoSuspended.dc.html');
  await expect(strip(page).locator('.tn-row')).toHaveCount(2);
  await expect(strip(page).locator('.tn-row').first()).toContainText('Suspended');
  await open(page, 'TnSuspEnded.dc.html');
  await expect(page.getByRole('heading', { name: 'Access Ended' })).toBeVisible();
  await expect(page.getByRole('button', { name: /Export/ })).toHaveCount(0);
  await open(page, 'TnOrgs.dc.html');
  await expect(page.getByRole('button', { name: /Contoso Foods/ })).toContainText('Suspended, read-only');
  await expect(page.getByRole('button', { name: /Northwind Demo/ })).toContainText('Demo');
});
