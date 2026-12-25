import { expect, type Page } from '@playwright/test';
import type { Access } from '../a11y/invitation-fixture';
export const resetToken = 'disposable-reset-fixture';
/** The reset endpoints and a session in the given state; `reset` is the status `/auth/reset` answers. */
export async function stubReset(page: Page, options: { access?: Access; reset?: 204 | 400 | 422 | 500 } = {}) {
    const sent: { path: string; body: unknown }[] = [];
    const headers = { 'Content-Type': 'application/json', 'Set-Cookie': 'flo_csrf=test-csrf; Path=/; SameSite=Lax' };
    await page.route('**/api/v1/**', async route => {
        const request = route.request(); const path = new URL(request.url()).pathname;
        const answer = (status: number, extra = {}) => route.fulfill({ status, headers: { ...headers, ...extra }, body: status === 204 ? undefined : JSON.stringify({ type: '/fixture', status }) });
        if (path.endsWith('/sessions')) {
            const access = options.access ?? 'signin';
            if (access === 'verified') return route.fulfill({ status: 200, headers, body: '[]' });
            if (access === 'signin') return answer(401);
            const [type, challenge] = access === 'choose' ? ['organization-selection-required', 'org-select'] : access === 'verify' ? ['mfa-verification-required', 'mfa'] : ['mfa-enrollment-required', 'mfa-enroll'];
            return route.fulfill({ status: 403, headers: { ...headers, 'WWW-Authenticate': challenge! }, body: JSON.stringify({ type: `/${type}`, status: 403 }) });
        }
        if (path.endsWith('/reset-request') || path.endsWith('/auth/reset')) {
            expect(request.headers()['x-csrf-token']).toBe('test-csrf');
            sent.push({ path, body: request.postDataJSON() });
            return answer(path.endsWith('/reset') ? options.reset ?? 204 : 202);
        }
        return answer(204);
    });
    return sent;
}
