import { useEffect, useRef, useState, type FormEvent } from 'react';
import { apiClient } from '../../api/client';
import { setPageTitle } from '../../lib/page-title';
import { ensureCsrf, writeHeaders } from './api';
import { AuthLayout, BusyButton, FieldError, fix, Password, Summary, type Failure } from './Screens';

const SERVICE = { title: 'Something went wrong on our side', body: 'Nothing was changed. Try again.' };
const NETWORK = { title: 'We could not reach the server', body: 'Nothing was submitted. What you typed is kept. Check your connection and try again.', reference: null };

// The reset token lives in memory only: it leaves the address bar before anything renders, and leaving the screen or a
// reload forgets it. It is kept here, not only in state, because React may run the state initializer twice.
let token: string | null = null;
function takeToken(): string | null {
    const query = new URLSearchParams(window.location.search);
    if (query.has('token')) {
        token = query.get('token') || null;
        window.history.replaceState(null, '', '/reset');
    }
    return token;
}

type Props = { path: string; navigate: (href: string) => void };
type State = 'request' | 'sent' | 'password' | 'expired';
const COPY: Record<State, [heading: string, subline: string]> = {
    request: ['Reset Your Password', 'Enter your work email. We send a link to set a new password.'],
    sent: ['Check Your Email', 'If an account uses that address, a link is on its way. It works once and only for a short time.'],
    password: ['Set a New Password', 'This signs you out everywhere else.'],
    expired: ['Link Expired', 'This link was already used, has expired, or is not complete. Nothing was changed.'],
};

export default function Reset({ path, navigate }: Props) {
    const [held] = useState(() => path === '/reset' ? takeToken() : null);
    const [state, setState] = useState<State>(path !== '/reset' ? 'request' : held ? 'password' : 'expired');
    const [email, setEmail] = useState('');
    const [password, setPassword] = useState('');
    const [failure, setFailure] = useState<Failure | null>(null);
    const [busy, setBusy] = useState(false);
    const headingRef = useRef<HTMLHeadingElement>(null);
    const [heading, subline] = COPY[state];
    useEffect(() => () => { token = null; }, []);
    useEffect(() => setPageTitle(heading), [heading]);
    // The form goes away when the state changes; the heading takes the focus it had (2.4.3).
    useEffect(() => headingRef.current?.focus(), [state]);

    async function submit(event: FormEvent) {
        event.preventDefault();
        if (busy) return;
        if (state === 'request' && !email.trim()) { setFailure(fix({ email: 'Enter your email address.' })); return; }
        if (state === 'password' && Array.from(password.normalize('NFKC')).length < 15) { setFailure(fix({ password: 'Use at least 15 characters.' })); return; }
        setBusy(true); setFailure(null);
        try {
            await ensureCsrf();
            if (state === 'request') {
                const { response } = await apiClient.POST('/api/v1/auth/reset-request', { body: { email: email.trim() }, headers: writeHeaders() });
                if (response.status === 202) setState('sent');
                else setFailure(response.status === 422 ? fix({ email: 'Enter a valid email address.' }, response.headers.get('x-correlation-id')) : SERVICE);
                return;
            }
            const { response } = await apiClient.POST('/api/v1/auth/reset', { body: { token: held!, password }, headers: writeHeaders() });
            if (response.status === 204) navigate('/sign-in?reset=1');
            else if (response.status === 400) { setPassword(''); setState('expired'); }
            else if (response.status === 422) { setPassword(''); setFailure(fix({ password: 'This password is too common or has appeared in a breach. Choose another.' }, response.headers.get('x-correlation-id'))); }
            else setFailure(SERVICE);
        } catch { setFailure(NETWORK); }
        finally { setBusy(false); }
    }

    const error = failure?.fields?.email;
    return <AuthLayout><main className="auth-main"><h1 ref={headingRef} tabIndex={-1}>{heading}</h1><p className="auth-subline">{subline}</p><Summary failure={failure}/>
        {state === 'request' || state === 'password' ? <form className="auth-form" noValidate onSubmit={event => void submit(event)}>
            {state === 'request' ? <div><label htmlFor="email">Email</label><input id="email" type="email" autoComplete="username" value={email} onChange={e => setEmail(e.target.value)} aria-invalid={Boolean(error)} aria-describedby={error ? 'email-error' : undefined}/><FieldError id="email" message={error}/></div>
                : <Password value={password} setValue={setPassword} label="New password" autoComplete="new-password" hint="Use at least 15 characters." error={failure?.fields?.password}/>}
            <BusyButton busy={busy} busyLabel={state === 'request' ? 'Sending' : 'Saving'}>{state === 'request' ? 'Send the link' : 'Set password'}</BusyButton>
            <button className="auth-link" type="button" onClick={() => navigate('/sign-in')}>Back to sign in</button>
        </form> : <div className="auth-form">
            {state === 'expired' && <button className="auth-primary" type="button" onClick={() => navigate('/forgot-password')}>Send a new link</button>}
            <button className={state === 'sent' ? 'auth-primary' : 'auth-link'} type="button" onClick={() => navigate('/sign-in')}>Back to sign in</button>
        </div>}
    </main></AuthLayout>;
}
