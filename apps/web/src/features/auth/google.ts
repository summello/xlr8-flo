import { apiClient } from '../../api/client';
import type { components } from '../../api/generated/schema';
import { ensureCsrf, writeHeaders } from './api';

export type GoogleStatus = components['schemas']['GoogleStatusResponse'];
export type Purpose = components['schemas']['GoogleStartRequest']['purpose'];

export async function loadGoogle(): Promise<GoogleStatus | null> {
    try {
        const { data } = await apiClient.GET('/api/v1/auth/google');
        return data ?? null;
    }
    catch { return null; }
}

/** `Retry-After` as words: seconds up to a minute, then whole minutes rounded up (P14). */
export function waitPhrase(response: Response): string {
    const seconds = Number(response.headers.get('Retry-After'));
    if (!Number.isFinite(seconds) || seconds <= 0)
        return 'later';
    if (seconds > 60)
        return `in ${Math.ceil(seconds / 60)} minutes`;
    return seconds === 1 ? 'in 1 second' : `in ${seconds} seconds`;
}

/** A 401 with Retry-After is a limit, not a wrong password; so is the edge's 429. */
export const isLimit = (response: Response) => response.status === 429 || (response.status === 401 && response.headers.has('Retry-After'));

export type Started =
    | { kind: 'left' }
    | { kind: 'limited'; wait: string }
    | { kind: 'off' }
    | { kind: 'step-up' }
    | { kind: 'network' };

/** Asks our server where to go, then goes. Nothing is asked of Google before this. */
export async function startGoogle(purpose: Purpose): Promise<Started> {
    try {
        await ensureCsrf();
        const { data, response } = await apiClient.POST('/api/v1/auth/google/start', { body: { purpose }, headers: writeHeaders() });
        if (data) {
            window.location.assign(data.authorization_url);
            return { kind: 'left' };
        }
        if (isLimit(response))
            return { kind: 'limited', wait: waitPhrase(response) };
        if (response.status === 404)
            return { kind: 'off' };
        if (response.status === 403 && response.headers.get('WWW-Authenticate') === 'step-up')
            return { kind: 'step-up' };
    }
    catch { /* said by the caller */ }
    return { kind: 'network' };
}

export async function signOut(): Promise<boolean> {
    try {
        await ensureCsrf();
        const { response } = await apiClient.POST('/api/v1/auth/logout', { headers: writeHeaders() });
        return response.ok || response.status === 401;
    }
    catch { return false; }
}
