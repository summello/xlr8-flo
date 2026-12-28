import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Page } from '@playwright/test';
import { resetToken, stubReset } from './reset-fixture';

const PASSWORD = 'a disposable long passphrase';
const newPassword = (page: Page) => page.getByLabel('New password', { exact: true });
async function openLink(page: Page) {
    await page.goto(`/reset?token=${resetToken}`);
    await expect(page.getByRole('heading', { name: 'Set a New Password', level: 1 })).toBeFocused();
}
async function tokenAbsent(page: Page) {
    await expect(page).toHaveURL(/\/reset$/);
    expect(await page.evaluate(() => JSON.stringify(history.state) + JSON.stringify(localStorage) + JSON.stringify(sessionStorage) + document.documentElement.innerHTML)).not.toContain(resetToken);
}

test('sign-in links to the request, and a known and an unknown address read the same', async ({ page }) => {
    const sent = await stubReset(page); const shown: string[] = [];
    for (const email of ['known@example.test', 'unknown@example.test']) {
        await page.goto('/sign-in');
        await page.getByRole('link', { name: 'Forgot your password?' }).click();
        await expect(page.getByRole('heading', { name: 'Reset Your Password', level: 1 })).toBeVisible();
        await page.getByLabel('Email', { exact: true }).fill(email);
        await page.getByRole('button', { name: 'Send the link' }).click();
        await expect(page.getByRole('heading', { name: 'Check Your Email', level: 1 })).toBeFocused();
        await expect(page).toHaveTitle('Check Your Email');
        shown.push(await page.locator('main').innerHTML());
    }
    expect(shown[0]).toBe(shown[1]);
    expect(sent.map(s => s.body)).toEqual([{ email: 'known@example.test' }, { email: 'unknown@example.test' }]);
});

// Plant: take /reset out of the early return in __root.tsx, and every one of these lands on a sign-in page.
for (const access of ['signin', 'verify', 'enroll', 'choose', 'verified'] as const) test(`the emailed link opens for a browser whose session is: ${access}`, async ({ page }) => {
    const logs: string[] = []; page.on('console', message => logs.push(message.text()));
    const sent = await stubReset(page, { access });
    await openLink(page); await tokenAbsent(page);
    await page.waitForLoadState('networkidle'); await tokenAbsent(page); // no late redirect
    await newPassword(page).fill(PASSWORD);
    await page.getByRole('button', { name: 'Set password' }).click();
    await expect.poll(() => sent).toEqual([{ path: '/api/v1/auth/reset', body: { token: resetToken, password: PASSWORD } }]);
    if (access === 'signin') {
        await expect(page).toHaveURL(/\/sign-in\?reset=1$/);
        await expect(page.getByRole('alert')).toContainText('Your password was changed');
    }
    expect(logs.join('')).not.toContain(resetToken);
});

test('an expired or used link says so and offers a new one', async ({ page }) => {
    await stubReset(page, { reset: 400 }); await openLink(page);
    await newPassword(page).fill(PASSWORD); await page.getByRole('button', { name: 'Set password' }).click();
    await expect(page.getByRole('heading', { name: 'Link Expired', level: 1 })).toBeFocused();
    await page.getByRole('button', { name: 'Send a new link' }).click();
    await expect(page).toHaveURL(/\/forgot-password$/);
    await page.goto('/reset'); // no token at all, as after a reload
    await expect(page.getByRole('heading', { name: 'Link Expired', level: 1 })).toBeVisible();
});

test('leaving the screen forgets the link: Back does not bring it to life again', async ({ page }) => {
    const sent = await stubReset(page); await openLink(page);
    await page.getByRole('button', { name: 'Back to sign in' }).click();
    await expect(page).toHaveURL(/\/sign-in$/);
    await page.goBack();
    await expect(page.getByRole('heading', { name: 'Link Expired', level: 1 })).toBeVisible();
    await expect(newPassword(page)).toHaveCount(0); await tokenAbsent(page); expect(sent).toEqual([]);
});

test('a refused password keeps focus on the summary and names the field', async ({ page }) => {
    const sent = await stubReset(page, { reset: 422 }); await openLink(page);
    await page.getByRole('button', { name: 'Set password' }).click();
    await expect(page.getByRole('alert')).toBeFocused(); await expect(page.getByRole('alert')).toContainText('Use at least 15 characters.');
    expect(sent).toEqual([]);
    await newPassword(page).fill(PASSWORD); await page.getByRole('button', { name: 'Set password' }).click();
    await expect(page.getByRole('alert')).toBeFocused();
    await expect(page.getByRole('alert')).toContainText('This password is too common or has appeared in a breach. Choose another.');
    await expect(newPassword(page)).toHaveValue(''); await expect(newPassword(page)).toHaveAttribute('aria-invalid', 'true');
    await page.getByRole('alert').getByRole('link').press('Enter'); await expect(newPassword(page)).toBeFocused();
});

test('a server or network failure keeps what was typed', async ({ page }) => {
    await stubReset(page, { reset: 500 }); await openLink(page); await newPassword(page).fill(PASSWORD);
    await page.getByRole('button', { name: 'Set password' }).click();
    await expect(page.getByRole('alert')).toContainText('Nothing was changed. Try again.');
    await page.route('**/api/v1/auth/reset', route => route.abort());
    await page.getByRole('button', { name: 'Set password' }).click();
    await expect(page.getByRole('alert')).toContainText('We could not reach the server');
    await expect(newPassword(page)).toHaveValue(PASSWORD);
});

test('keyboard only, from the request to a new password', async ({ page }) => {
    await stubReset(page); await page.goto('/forgot-password');
    await expect(page.getByRole('heading', { name: 'Reset Your Password', level: 1 })).toBeFocused();
    await page.keyboard.press('Enter'); await page.keyboard.press('Tab');
    await expect(page.getByLabel('Email', { exact: true })).toBeFocused();
    await expect.poll(() => page.getByLabel('Email', { exact: true }).evaluate(e => getComputedStyle(e).outlineStyle)).not.toBe('none');
    await page.keyboard.press('Enter'); await expect(page.getByRole('alert')).toContainText('Enter your email address.');
    await page.getByRole('alert').getByRole('link').press('Enter');
    await page.keyboard.type('person@example.test'); await page.keyboard.press('Enter');
    await expect(page.getByRole('heading', { name: 'Check Your Email', level: 1 })).toBeFocused();
    await openLink(page);
    await page.keyboard.press('Tab'); await expect(newPassword(page)).toBeFocused();
    await page.keyboard.type(PASSWORD); await page.keyboard.press('Enter');
    await expect(page).toHaveURL(/\/sign-in\?reset=1$/);
});

for (const theme of ['light', 'dark']) test(`password reset passes axe and fits a phone in ${theme}`, async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' }); await page.setViewportSize({ width: 375, height: 900 });
    await page.addInitScript(value => localStorage.setItem('xlr8flo.theme', value), theme);
    const check = async () => {
        expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
    };
    await stubReset(page, { reset: 422 });
    await page.goto('/forgot-password'); await page.getByRole('button', { name: 'Send the link' }).click();
    await expect(page.getByRole('alert')).toBeVisible(); await check();
    await page.getByLabel('Email', { exact: true }).fill('person@example.test'); await page.getByRole('button', { name: 'Send the link' }).click();
    await expect(page.getByRole('heading', { name: 'Check Your Email' })).toBeVisible(); await check();
    await openLink(page); await newPassword(page).fill(PASSWORD); await page.getByRole('button', { name: 'Set password' }).click();
    await expect(page.getByRole('alert')).toBeVisible(); await check();
    await page.goto('/reset'); await expect(page.getByRole('heading', { name: 'Link Expired' })).toBeVisible(); await check();
});
