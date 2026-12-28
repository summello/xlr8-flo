import type { Failure } from './Screens';

/** trial.md section 4, by the callback's query value. Any other value shows nothing. */
const EXPIRED: Failure = { title: 'Your Google sign-in took too long', body: 'For your security it lasts 10 minutes. Nothing was created. Continue with Google to start again.' };
export const SIGN_UP_GOOGLE: Record<string, Failure> = {
    cancelled: { title: 'You left Google before finishing', body: 'Nothing was created. Continue with Google again, or use your work email below.' },
    expired: EXPIRED,
    failed: EXPIRED,
    down: { title: 'We could not reach Google', body: 'Nothing was created. Try again in a few minutes, or use your work email below.' },
    address: { title: 'We need to verify this email ourselves', body: 'Google could not confirm it for us. Nothing was created. Fill in the form and we will send you a link.' },
};
export const SIGN_IN_GOOGLE: Record<string, Failure> = {
    password: { title: 'This email already has an account', body: 'You confirmed it with Google, but the account was made with a password. Sign in with the password once, then connect Google in Your Preferences.' },
    trial_used: { title: 'You have already had a trial', body: 'Nothing new was created. If that trial is still open, sign in to use it. To keep using XLR8 FLO after a trial, contact XLR8 FLO support.' },
    no_account: { title: 'No account uses this Google address', body: 'Nothing was changed. Sign in with your work email, or ask your organization administrator for an invitation.' },
    trial_ready: { title: 'Your trial is ready', body: 'Continue with Google to open it.' },
    failed: { title: 'Google sign-in did not finish', body: 'Nothing was changed. Continue with Google again, or use your work email and password.' },
};

export function takeGoogleAnswer(table: Record<string, Failure>): Failure | null {
    const value = new URLSearchParams(window.location.search).get('google') ?? '';
    return Object.hasOwn(table, value) ? { ...table[value]!, reference: null } : null;
}

// What was typed before leaving for Google. Never the password (P6).
const DRAFT = 'xlr8flo.signup-draft';
export type Draft = { full_name: string; company: string; email: string };
export function keepSignupDraft(draft: Draft): void {
    try {
        sessionStorage.setItem(DRAFT, JSON.stringify(draft));
    }
    catch { /* Storage refused: the fields are typed again. */ }
}
export function readSignupDraft(): Draft {
    const empty = { full_name: '', company: '', email: '' };
    try {
        const stored = JSON.parse(sessionStorage.getItem(DRAFT) ?? 'null') as Partial<Draft> | null;
        return { full_name: String(stored?.full_name ?? ''), company: String(stored?.company ?? ''), email: String(stored?.email ?? '') };
    }
    catch {
        return empty;
    }
}
export function forgetSignupDraft(): void {
    try {
        sessionStorage.removeItem(DRAFT);
    }
    catch { /* nothing stored */ }
}
