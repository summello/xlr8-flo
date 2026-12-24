// Home and Reporting, part one: the notification bell, its panel and /notifications (E24-S01), and /settings/preferences
// (E24-S02). The packets are binding; these tests hold the boards to the packets' copy, states and keyboard rules.
import { test, expect } from 'playwright/test';
import { readFileSync, existsSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { titleCaseViolations } from './lint.mjs';

const dir = join(fileURLToPath(new URL('.', import.meta.url)), '..', 'project');
const canvas = JSON.parse(readFileSync(join(dir, 'canvas.json'), 'utf8'));
const AXE = process.env.AXE_CORE ?? join(dir, '..', '..', '..', 'apps', 'web', 'node_modules', 'axe-core', 'axe.min.js');
const NOTIF = '/Notifications.dc.html', PREFS = '/Preferences.dc.html';
// packet copy, verbatim (E24-S01 P5, P5b; E24-S02 P2)
const COPY = {
  emptyAll: "No notifications yet. You'll see approvals, due dates and other updates here.",
  emptyUnread: "You're all caught up.",
  loadFail: 'Notifications could not be loaded. Nothing was changed. Try again.',
  markFail: 'Notifications were not marked as read. Nothing was changed. Try again.',
  conflict: 'Your profile changed in another tab. Your choices are still here — review and save again.',
  partial: "2 of 3 saved. Email for 'Approval overdue' was not saved — try again.",
};

async function open(page, url, w = 1440) {
  await page.setViewportSize({ width: w, height: 900 });
  await page.goto(url);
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
const noSideways = (page) => page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1);
const bell = (page) => page.locator('#nb-bell');
const panel = (page) => page.locator('#nb-panel');
// planted-violation target: a link the row may follow (E24-S01 P3)
export const safeLink = (l) => typeof l === 'string' && l.startsWith('/') && !l.startsWith('//');

test.describe('the page on the canvas', () => {
  test('twenty-one boards on Home and Reporting, widths right, none overlapping', () => {
    const mine = Object.entries(canvas.boards).filter(([, b]) => b.page === 'home-reporting');
    expect(mine.length).toBe(21);
    for (const [f, w] of [['NotifW375', 375], ['PrefW1920', 1920], ['PrefW1024', 1024], ['PrefW768', 768], ['PrefW375', 375], ['Notifications', 1440], ['Preferences', 1440]]) expect(canvas.boards[`${f}.dc.html`].w, f).toBe(w);
    for (let i = 0; i < mine.length; i++) for (let j = i + 1; j < mine.length; j++) {
      const a = mine[i][1], c = mine[j][1];
      expect(a.x < c.x + c.w && c.x < a.x + a.w && a.y < c.y + c.h && c.y < a.y + a.h, `${mine[i][0]} overlaps ${mine[j][0]}`).toBe(false);
    }
  });
  test('the link guard accepts only same-origin paths, and fails on planted ones', () => {
    expect(safeLink('/requisitions/412')).toBe(true);
    for (const bad of ['//evil.example', 'https://evil.example', 'javascript:alert(1)', '', null]) expect(safeLink(bad), String(bad)).toBe(false);
  });
});

test.describe('bell', () => {
  test('names the count; the badge is the number, and 9+ above nine', async ({ page }) => {
    await open(page, NOTIF);
    await expect(bell(page)).toHaveAttribute('aria-label', 'Notifications, 3 unread');
    await expect(bell(page).locator('.pill')).toHaveText('3');
    await open(page, '/NotifPanel.dc.html');
    await expect(bell(page)).toHaveAttribute('aria-label', 'Notifications, 12 unread');
    await expect(bell(page).locator('.pill')).toHaveText('9+');
    await open(page, '/NotifEmpty.dc.html');
    await expect(bell(page)).toHaveAttribute('aria-label', 'Notifications');
    await expect(bell(page).locator('.pill')).toHaveCount(0);
  });
  test('panel: ten newest, unread rows say Unread in text, footer actions', async ({ page }) => {
    await open(page, '/NotifPanel.dc.html');
    await expect(panel(page).getByRole('heading', { name: 'Notifications' })).toBeVisible();
    await expect(panel(page).locator('li')).toHaveCount(10);
    await expect(panel(page).locator('li').first().locator('.sr-only')).toHaveText('Unread:');
    await expect(panel(page).getByRole('button', { name: 'Mark All as Read' })).toBeEnabled();
    await expect(panel(page).getByRole('link', { name: 'View All' })).toHaveAttribute('href', 'Notifications.dc.html');
  });
  test('keyboard: Enter opens, Tab reaches rows then footer, Escape closes and returns focus to the bell', async ({ page }) => {
    await open(page, NOTIF);
    await bell(page).focus();
    await page.keyboard.press('Enter');
    await expect(bell(page)).toHaveAttribute('aria-expanded', 'true');
    await page.keyboard.press('Tab');
    await expect(panel(page).locator('li a').first()).toBeFocused();
    for (let i = 0; i < 10; i++) await page.keyboard.press('Tab');
    await expect(panel(page).getByRole('button', { name: 'Mark All as Read' })).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(panel(page)).toHaveCount(0);
    await expect(bell(page)).toBeFocused();
  });
  test('activating an unread row drops the count by one with no refetch; Mark All as Read clears it and disables', async ({ page }) => {
    await open(page, NOTIF);
    await bell(page).click();
    await panel(page).locator('li a').first().click();
    await expect(bell(page)).toHaveAttribute('aria-label', 'Notifications, 2 unread');
    await bell(page).click();
    await panel(page).getByRole('button', { name: 'Mark All as Read' }).click();
    await expect(bell(page)).toHaveAttribute('aria-label', 'Notifications');
    await expect(panel(page).getByRole('button', { name: 'Mark All as Read' })).toBeDisabled();
  });
  test('focus leaving the panel closes it, so it never sits open behind the page', async ({ page }) => {
    await open(page, NOTIF);
    await bell(page).click();
    await panel(page).getByRole('link', { name: 'View All' }).focus();
    await page.keyboard.press('Tab');
    await expect(panel(page)).toHaveCount(0);
  });
  test('panel loading shows skeleton rows in a status region and no actionable Mark All', async ({ page }) => {
    await open(page, '/NotifPanelLoading.dc.html');
    await expect(panel(page).getByRole('status', { name: 'Loading notifications' })).toBeVisible();
    await expect(panel(page).locator('.nb-skel')).toHaveCount(3);
    await expect(panel(page).getByRole('button', { name: 'Mark All as Read' })).toBeDisabled();
  });
  test('outside click closes the panel', async ({ page }) => {
    await open(page, NOTIF);
    await bell(page).click();
    await page.locator('.pop-bg').click({ position: { x: 10, y: 400 } });
    await expect(panel(page)).toHaveCount(0);
  });
  test('panel states: empty, load failure with Try Again, mark-all failure changes nothing and stays enabled', async ({ page }) => {
    await open(page, '/NotifPanelEmpty.dc.html');
    await expect(panel(page)).toContainText(COPY.emptyAll);
    await open(page, '/NotifPanelError.dc.html');
    await expect(panel(page).getByRole('alert')).toContainText(COPY.loadFail);
    await panel(page).getByRole('button', { name: 'Try Again' }).click();
    await expect(panel(page).locator('li')).toHaveCount(10);
    await open(page, '/NotifPanelMarkFail.dc.html');
    await expect(panel(page).getByRole('alert')).toHaveText(COPY.markFail);
    await panel(page).getByRole('button', { name: 'Mark All as Read' }).click();
    await expect(bell(page)).toHaveAttribute('aria-label', 'Notifications, 3 unread');
    await expect(panel(page).getByRole('button', { name: 'Mark All as Read' })).toBeEnabled();
    await expect(panel(page).locator('.nb-dot')).toHaveCount(3);
  });
});

test.describe('notifications page', () => {
  test('tabs, toolbar, settings link, twenty rows then Load More appends and announces, then hides', async ({ page }) => {
    await open(page, NOTIF);
    await expect(page.locator('h1')).toHaveText('Notifications');
    expect(await page.getByRole('tab').allInnerTexts()).toEqual(['All', 'Unread']);
    await expect(page.getByRole('link', { name: 'Notification Settings' })).toHaveAttribute('href', 'Preferences.dc.html#notifications');
    const rows = page.locator('.nl-list li');
    await expect(rows).toHaveCount(20);
    await page.getByRole('button', { name: 'Load More' }).click();
    await expect(rows).toHaveCount(26);
    await expect(page.locator('.page > [role=status]')).toHaveText('6 more loaded');
    await expect(page.getByRole('button', { name: 'Load More' })).toHaveCount(0);
  });
  test('Unread tab filters; arrow keys move between tabs', async ({ page }) => {
    await open(page, NOTIF);
    await page.getByRole('tab', { name: 'All' }).focus();
    await page.keyboard.press('ArrowRight');
    await expect(page.getByRole('tab', { name: 'Unread' })).toHaveAttribute('aria-selected', 'true');
    await expect(page.getByRole('tab', { name: 'Unread' })).toBeFocused();
    await expect(page.locator('.nl-list li')).toHaveCount(3);
    await page.getByRole('button', { name: 'Mark All as Read' }).click();
    await expect(page.getByText(COPY.emptyUnread)).toBeVisible();
  });
  for (const [file, check] of [
    ['NotifLoading', (p) => p.getByRole('status', { name: 'Loading notifications' })],
    ['NotifEmpty', (p) => p.getByText(COPY.emptyAll)],
    ['NotifEmptyUnread', (p) => p.getByText(COPY.emptyUnread)],
    ['NotifError', (p) => p.getByRole('alert').filter({ hasText: COPY.loadFail })],
  ]) test(`state: ${file}`, async ({ page }) => { await open(page, `/${file}.dc.html`); await expect(check(page)).toBeVisible(); });
  test('failure: Try Again refetches', async ({ page }) => {
    await open(page, '/NotifError.dc.html');
    await page.getByRole('button', { name: 'Try Again' }).click();
    await expect(page.locator('.nl-list li')).toHaveCount(20);
  });
  test('375: no sideways scroll, the panel fits the screen', async ({ page }) => {
    await open(page, '/NotifW375.dc.html', 375);
    expect(await noSideways(page)).toBe(true);
    await bell(page).click();
    const box = await panel(page).boundingBox();
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(375);
  });
});

test.describe('your preferences', () => {
  test('two cards, each with its own Save; theme radios; locale and zone with (current); live preview', async ({ page }) => {
    await open(page, PREFS);
    await expect(page.locator('h1')).toHaveText('Your Preferences');
    await expect(page.locator('#display h2')).toHaveText('Display');
    await expect(page.locator('#notifications h2')).toHaveText('Notifications');
    for (const t of ['Light', 'Dark', 'Match System']) await expect(page.getByRole('radio', { name: t })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Save Display' })).toBeEnabled();
    await expect(page.getByRole('button', { name: 'Save Notifications' })).toBeEnabled();
    await expect(page.locator('#pf-zone option:checked')).toHaveText('Asia/Calcutta (current)');
    await expect(page.locator('#pf-locale option').first()).toHaveText('Browser Default');
    await expect(page.locator('.pf-preview')).toContainText('Dates will look like');
    const before = await page.locator('.pf-preview strong').first().innerText();
    await page.getByLabel('Language and Region').selectOption('de-DE');
    await expect(page.locator('.pf-preview strong').first()).not.toHaveText(before);
    await expect(page.locator('.pf-preview strong').first()).toContainText('09.12.2026');
    // amounts follow the pending locale too: whole part first, decimals in the lighter span (planner B review)
    await expect(page.locator('.pf-preview')).toContainText('Amounts will look like');
    await expect(page.locator('.pf-preview strong').nth(1)).toHaveText('1.234.567,89');
    await expect(page.locator('.pf-preview .pf-dec')).toHaveText(',89');
  });
  test('a stored locale outside the list is kept as the first option, marked (current)', async ({ page }) => {
    await open(page, '/PrefUnlisted.dc.html');
    await expect(page.locator('#pf-locale option').first()).toContainText('pl-PL (current)');
    await expect(page.locator('#pf-locale option:checked')).toContainText('pl-PL (current)');
    // names are in the interface language, never the stored locale (planner B review)
    await expect(page.locator('#pf-locale option:checked')).toHaveText('Polish (Poland) — pl-PL (current)');
  });
  test('type-to-filter shortens the time zone list and keeps the current one', async ({ page }) => {
    await open(page, PREFS);
    await page.getByLabel('Filter time zones').fill('kolkata');
    expect(await page.locator('#pf-zone option').count()).toBeLessThan(5);
    await expect(page.locator('#pf-zone option:checked')).toHaveText('Asia/Calcutta (current)');
  });
  test('notifications table: groups, a dash for a channel not offered, locked rows say Always On and cannot change', async ({ page }) => {
    await open(page, PREFS);
    const heads = await page.locator('#notifications [role=columnheader]').allInnerTexts();
    expect(heads.map((h) => h.trim().toLowerCase())).toEqual(['event', 'in the app', 'email']);
    const exportRow = page.locator('.pf-row', { hasText: 'Export ready' });
    await expect(exportRow.getByText('Not available')).toHaveCount(1);
    await expect(exportRow.locator('input[type=checkbox]')).toHaveCount(1);
    const locked = page.locator('.pf-row', { hasText: 'New sign-in' });
    await expect(locked).toContainText('Always On');
    await expect(locked.locator('.pf-lock svg')).toHaveCount(1);
    for (const c of await locked.locator('input').all()) await expect(c).toBeDisabled();
  });
  test('saving one card leaves the other card\'s unsaved change alone', async ({ page }) => {
    await open(page, PREFS);
    await page.getByRole('checkbox', { name: 'Email, Delivery due' }).check();
    await expect(page.locator('#notifications .pf-foot [role=status]')).toHaveText('1 unsaved change');
    await page.getByRole('radio', { name: 'Dark' }).check();
    await page.getByRole('button', { name: 'Save Display' }).click();
    await expect(page.locator('#display [role=status]')).toHaveText('Saved.');
    await expect(page.getByRole('checkbox', { name: 'Email, Delivery due' })).toBeChecked();
    await expect(page.locator('#notifications .pf-foot [role=status]')).toHaveText('1 unsaved change');
  });
  test('keyboard path: every control reachable, change theme, save, change one notification, save', async ({ page }) => {
    await open(page, PREFS);
    const seen = [];
    for (let i = 0; i < 60; i++) { await page.keyboard.press('Tab'); seen.push(await page.evaluate(() => document.activeElement.id || document.activeElement.getAttribute('aria-label') || document.activeElement.innerText?.trim().slice(0, 24))); }
    for (const id of ['pf-locale', 'pf-zf', 'pf-zone', 'Save Display', 'pf-c-approval_requested-email', 'Save Notifications']) expect(seen, id).toContain(id);
    await page.getByRole('radio', { name: 'Match System' }).focus();
    await page.keyboard.press('ArrowLeft');
    await expect(page.getByRole('radio', { name: 'Dark' })).toBeChecked();
    await page.getByRole('button', { name: 'Save Display' }).focus();
    await page.keyboard.press('Enter');
    await expect(page.locator('#display [role=status]')).toHaveText('Saved.');
    await page.locator('#pf-c-project_risk-email').focus();
    await page.keyboard.press('Space');
    await page.getByRole('button', { name: 'Save Notifications' }).focus();
    await page.keyboard.press('Enter');
    await expect(page.locator('#notifications [role=status]')).toHaveText('Saved.');
  });
  test('the #notifications anchor focuses the card heading', async ({ page }) => {
    await open(page, PREFS + '#notifications');
    await expect(page.locator('#h-notif')).toBeFocused();
  });
  test('states: saved, conflict keeps choices, partial names the failed event, 422 has a field error and a summary', async ({ page }) => {
    await open(page, '/PrefSaved.dc.html');
    await expect(page.locator('#display [role=status]')).toHaveText('Saved.');
    await open(page, '/PrefConflict.dc.html');
    await expect(page.locator('#pf-d-sum')).toHaveText(COPY.conflict);
    await expect(page.locator('#pf-d-sum')).toBeFocused();
    await expect(page.getByRole('radio', { name: 'Dark' })).toBeChecked();
    await expect(page.locator('#pf-locale')).toHaveValue('de-DE');
    await page.getByRole('button', { name: 'Save Display' }).click();      // the second save, with the fresh ETag, succeeds
    await expect(page.locator('#display [role=status]')).toHaveText('Saved.');
    await open(page, '/PrefPartial.dc.html');
    await expect(page.locator('#pf-n-sum strong')).toHaveText(COPY.partial);
    await expect(page.locator('#pf-c-approval_overdue-email')).toBeChecked();
    await expect(page.getByRole('checkbox', { name: 'Email, Delivery due' })).toBeChecked();
    await open(page, '/PrefInvalid.dc.html');
    await expect(page.locator('#pf-d-sum')).toContainText('1 thing needs attention');
    await expect(page.locator('#pf-zone')).toHaveAttribute('aria-invalid', 'true');
    await expect(page.locator('#pf-zone-err')).toBeVisible();
    await page.locator('#pf-d-sum a').click();
    await expect(page.locator('#pf-zone')).toBeFocused();
  });
  for (const [f, w] of [['PrefW375', 375], ['PrefW768', 768], ['PrefW1024', 1024], ['PrefW1920', 1920]]) {
    test(`${f}: no sideways scroll`, async ({ page }) => { await open(page, `/${f}.dc.html`, w); expect(await noSideways(page)).toBe(true); });
  }
});

test('title case: every heading, tab, button and column head', async ({ page }) => {
  for (const url of [NOTIF, PREFS, '/NotifPanel.dc.html', '/NotifEmpty.dc.html', '/NotifEmptyUnread.dc.html']) {
    await open(page, url);
    if (url === '/NotifPanel.dc.html') await expect(panel(page)).toBeVisible();
    const texts = await page.evaluate(() => [...document.querySelectorAll('.page h1, .page h2, .page h3, .page .t-heading, #nb-panel h2, [role=tab], [role=columnheader], .page button, #nb-panel button, #nb-panel a.btn, .phead a')].map((e) => e.textContent.trim()).filter(Boolean));
    for (const t of texts) expect(titleCaseViolations(t), `${url}: "${t}"`).toEqual([]);
  }
});

const AXE_BOARDS = ['Notifications', 'NotifPanel', 'NotifPanelLoading', 'NotifPanelEmpty', 'NotifPanelError', 'NotifPanelMarkFail', 'NotifLoading', 'NotifEmpty', 'NotifEmptyUnread', 'NotifError', 'NotifW375', 'Preferences', 'PrefSaved', 'PrefConflict', 'PrefPartial', 'PrefInvalid', 'PrefUnlisted', 'PrefW375'];
test.describe('axe', () => {
  test('axe fails on a planted unlabelled checkbox', async ({ page }) => {
    await open(page, PREFS);
    await page.evaluate(() => { const i = document.createElement('input'); i.type = 'checkbox'; document.querySelector('.page').appendChild(i); });
    expect((await axe(page)).join('\n')).toContain('label');
  });
  for (const theme of ['light', 'dark']) {
    test.describe(`axe, ${theme}`, () => {
      for (const b of AXE_BOARDS) {
        test(b, async ({ page }) => {
          await open(page, `/${b}.dc.html`, /W375/.test(b) ? 375 : 1440);
          await setTheme(page, theme);
          expect(await axe(page)).toEqual([]);
        });
      }
    });
  }
});
