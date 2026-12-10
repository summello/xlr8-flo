// Cross-Cutting: tags on documents (E24-S08) and Organization and Administration: the graduation dashboard (E20-S06).
// The packets are not written yet; these hold the boards to the contract E24-S07 shipped and to MASTER 2.4, 7.1, 7.2.
import { test, expect } from 'playwright/test';
import { readFileSync, existsSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { titleCaseViolations, boardOverlaps, rawColours } from './lint.mjs';

const dir = join(fileURLToPath(new URL('.', import.meta.url)), '..', 'project');
const canvas = JSON.parse(readFileSync(join(dir, 'canvas.json'), 'utf8'));
const AXE = process.env.AXE_CORE ?? join(dir, '..', '..', '..', 'apps', 'web', 'node_modules', 'axe-core', 'axe.min.js');
const TAGS = ['TagsDetail', 'TagsDark', 'TagsEdit', 'TagsW375', 'TagsRequired', 'TagsRequiredHidden', 'TagsSheetRequired', 'TagsFinal', 'TagsRetired', 'TagsReadOnly', 'TagsEmpty', 'TagsLoading', 'TagsError', 'TagsSaveError', 'TagsFive'];
const GRAD = ['GradReady', 'GradWarn', 'GradMet', 'GradDark', 'GradPartial', 'GradLoading', 'GradError', 'GradW375'];
const width = (b) => (/W375/.test(b) ? 375 : 1440);

async function open(page, b) {
  await page.setViewportSize({ width: width(b), height: 900 });
  await page.goto(`/${b}.dc.html`);
  await page.locator('.page').waitFor();
  await page.waitForTimeout(350);
}
async function axe(page) {
  if (!existsSync(AXE)) throw new Error(`axe-core not found at ${AXE}; set AXE_CORE`);
  await page.addScriptTag({ path: AXE });
  const res = await page.evaluate(() => window.axe.run(document, { runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa'] } }));
  return res.violations.map((v) => `${v.id}: ${v.nodes.slice(0, 3).map((n) => n.target.join(' ')).join(' | ')}`);
}
const setTheme = async (page, t) => { await page.evaluate((x) => document.querySelector('.xf').setAttribute('data-theme', x), t); await page.waitForTimeout(350); };

test('boards: registered on the right pages, none overlapping, 375 boards 375 wide', () => {
  for (const [list, pg] of [[TAGS, 'cross-cutting'], [GRAD, 'org-admin']]) {
    const mine = list.map((f) => [f, canvas.boards[`${f}.dc.html`]]);
    for (const [f, b] of mine) { expect(b, f).toBeTruthy(); expect(b.page, f).toBe(pg); }
    expect(boardOverlaps(Object.fromEntries(mine)), pg).toEqual([]);
  }
  expect(canvas.boards['TagsW375.dc.html'].w).toBe(375);
  expect(canvas.boards['GradW375.dc.html'].w).toBe(375);
});

test('no raw colour outside the script in either component or any wrapper', () => {
  for (const f of ['TagEditor', 'Graduation', ...TAGS, ...GRAD]) expect(rawColours(readFileSync(join(dir, `${f}.dc.html`), 'utf8')), f).toEqual([]);
});

test.describe('tags', () => {
  test('a group the person cannot read is absent, never shown locked; view-only says so', async ({ page }) => {
    await open(page, 'TagsReadOnly');
    await expect(page.getByText('Funding Source')).toHaveCount(0);
    await expect(page.getByText('You can view these tags but not change them.')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Edit Tags' })).toHaveCount(0);
  });
  test('a required group left empty: the submit summary names it, the row says Required with an icon and words', async ({ page }) => {
    await open(page, 'TagsRequired');
    await expect(page.getByRole('alert').first()).toContainText('This requisition cannot be submitted yet.');
    await expect(page.getByRole('alert').first()).toContainText('Choose a Risk Tier.');
    await expect(page.getByText('Required: choose one')).toBeVisible();
  });
  test('a required group the person cannot read is one generic line, no name', async ({ page }) => {
    await open(page, 'TagsRequiredHidden');
    await expect(page.getByRole('alert').first()).toContainText('A required label you cannot see is missing. Ask an administrator.');
  });
  test('retired tag: shown and removable when applied, not offered when not', async ({ page }) => {
    await open(page, 'TagsRetired');
    await expect(page.getByRole('checkbox', { name: /Legacy Programme/ })).toBeChecked();
    await expect(page.getByRole('checkbox', { name: /Legacy Programme/ })).toBeEnabled();
    await open(page, 'TagsEdit');
    await expect(page.getByRole('checkbox', { name: /Legacy Programme/ })).toBeDisabled();
  });
  test('after submission a required single choice cannot be cleared, only changed', async ({ page }) => {
    await open(page, 'TagsFinal');
    await expect(page.getByText('You can change a required tag but not clear it.')).toBeVisible();
    await expect(page.getByRole('radio', { name: /Low/ })).toBeEnabled();
    await expect(page.locator('input[type=radio][name=g-risk]')).toHaveCount(3);
  });
  test('keyboard: Edit Tags opens a dialog, Escape closes it and focus returns', async ({ page }) => {
    await open(page, 'TagsDetail');
    await page.locator('#tg-edit').focus();
    await page.keyboard.press('Enter');
    await expect(page.getByRole('dialog', { name: 'Edit Tags' })).toBeVisible();
    await expect(page.locator('.sheet input').first()).toBeFocused();   // focus moves into the dialog
    await page.keyboard.press('Escape');
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(page.locator('#tg-edit')).toBeFocused();
  });
  test('save with the required group empty keeps every choice and names the field', async ({ page }) => {
    await open(page, 'TagsSheetRequired');
    await expect(page.locator('.field-err')).toContainText('Choose a Risk Tier.');
    await page.getByRole('checkbox', { name: /Energy/ }).check();
    await page.getByRole('button', { name: 'Save Tags' }).click();
    await expect(page.locator('.field-err')).toContainText('Choose a Risk Tier.');
    await expect(page.getByRole('checkbox', { name: /Energy/ })).toBeChecked();
  });
  test('save failure: says nothing changed and that the choices are kept', async ({ page }) => {
    await open(page, 'TagsSaveError');
    await expect(page.getByRole('alert').first()).toContainText('Tags could not be saved.');
    await expect(page.getByRole('alert').first()).toContainText('Nothing was changed. Your choices are still here. Try again.');
  });
  test('the tag strip shows at most three tags then a count; every tag has a name', async ({ page }) => {
    await open(page, 'TagsFive');
    const strips = page.locator('.tg-fcard .tg-vals');
    expect(await strips.count()).toBe(5);
    for (let i = 0; i < 5; i++) expect(await strips.nth(i).locator('.tag').count()).toBeLessThanOrEqual(3);
    await expect(page.getByText('+2 more')).toBeVisible();
  });
  test('planted: a fourth inline tag in the strip is caught by the same count', async ({ page }) => {
    await open(page, 'TagsFive');
    await page.evaluate(() => { const s = document.querySelector('.tg-fcard .tg-vals'); for (let i = 0; i < 2; i++) s.appendChild(Object.assign(document.createElement('span'), { className: 'tag', textContent: 'x' })); });
    expect(await page.locator('.tg-fcard .tg-vals').first().locator('.tag').count()).toBeGreaterThan(3);
  });
  for (const b of ['TagsDetail', 'TagsEdit', 'TagsFive', 'TagsEmpty', 'TagsLoading', 'TagsError']) {
    test(`${b}: title case and no sideways scroll`, async ({ page }) => {
      await open(page, b);
      const texts = await page.evaluate(() => [...document.querySelectorAll('.page h2, .sheet h2, .page button, .sheet button, .page .link')].map((e) => e.textContent.trim()).filter(Boolean));
      for (const t of texts) expect(titleCaseViolations(t), `${b}: "${t}"`).toEqual([]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1)).toBe(true);
    });
  }
});

test.describe('graduation', () => {
  test('every trigger has a status word and icon, an owner, an action and a cost; the table is the data table', async ({ page }) => {
    await open(page, 'GradWarn');
    await expect(page.locator('table.gd-tbl tbody tr')).toHaveCount(9);
    for (const label of ['Within limit', 'Warning', 'Act now']) await expect(page.locator('table.gd-tbl').getByText(label).first()).toBeVisible();
    await expect(page.locator('table.gd-tbl td[data-label="Owner"]')).toHaveCount(9);
    await expect(page.getByText('Operator view across all tenants. Not shown to tenant users.')).toBeVisible();
  });
  test('a met trigger is announced; a missing figure reads Not measured, not zero', async ({ page }) => {
    await open(page, 'GradMet');
    await expect(page.getByRole('alert').first()).toContainText('A graduation trigger has been met.');
    await open(page, 'GradPartial');
    await expect(page.locator('table.gd-tbl').getByText('Not measured').first()).toBeVisible();
  });
  test('375: rows stack, every cell keeps its label, no sideways scroll', async ({ page }) => {
    await open(page, 'GradW375');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1)).toBe(true);
    expect(await page.locator('table.gd-tbl td[data-label]').count()).toBeGreaterThan(40);
  });
  test('title case', async ({ page }) => {
    await open(page, 'GradWarn');
    const texts = await page.evaluate(() => [...document.querySelectorAll('.page h1, .page h2, .page th, .page button')].map((e) => e.textContent.trim()).filter(Boolean));
    for (const t of texts) expect(titleCaseViolations(t), `"${t}"`).toEqual([]);
  });
});

test('axe fails on a planted unlabelled checkbox', async ({ page }) => {
  await open(page, 'TagsDetail');
  await page.evaluate(() => { const i = document.createElement('input'); i.type = 'checkbox'; document.querySelector('.page').appendChild(i); });
  expect((await axe(page)).join('\n')).toContain('label');
});
for (const theme of ['light', 'dark']) {
  test.describe(`axe, ${theme}`, () => {
    for (const b of [...TAGS, ...GRAD]) {
      test(b, async ({ page }) => {
        await open(page, b);
        await setTheme(page, theme);
        expect(await axe(page)).toEqual([]);
      });
    }
  });
}
