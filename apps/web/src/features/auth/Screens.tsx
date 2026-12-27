import { Buildings, ChartLine, CheckCircle, CircleNotch, ShieldCheck, Warning, XCircle } from '@phosphor-icons/react';
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import qrcode from 'qrcode-generator';
import { apiClient } from '../../api/client';
import { destination, ensureCsrf, loadSignupConfig, probe, safeReturn, signOut, writeHeaders, type Enrollment } from './api';
import GoogleButton from './GoogleButton';
import { loadGoogle, type Started } from './google';
import { SIGN_IN_GOOGLE, takeGoogleAnswer, forgetSignupDraft } from './messages';
import OrganizationChooser from './OrganizationChooser';
import Backdrop from './Backdrop';
import ErrorReference from "../../components/ui/ErrorReference";
import { setPageTitle } from '../../lib/page-title';
import '../../styles/auth.css';
const UNIFORM = 'The email or password is incorrect, or the account is locked. Try again or reset your password.';
export const NETWORK = 'Nothing was submitted. Your email is kept. Check your connection and try again.';
const PROBE_FAILURE = { title: 'We could not reach the server', body: 'Your input is kept. Check your connection and try again.' };
type Props = {
    path: string;
    probeFailed?: boolean;
    navigate: (path: string) => void;
};
export type Failure = {
    title: string;
    body?: string;
    fields?: Record<string, string>;
    /** Null when no request caused this, or none answered: it must not quote another request's id (SUP-001). */
    reference?: string | null;
};
/** What the form itself found missing. Pass `reference` when the server said it. */
export function fix(fields: Record<string, string>, reference: string | null = null): Failure {
    const count = Object.keys(fields).length;
    return { title: `Fix ${count} ${count === 1 ? 'thing' : 'things'} to continue`, fields, reference };
}
export function Summary({ failure }: {
    failure: Failure | null;
}) {
    const ref = useRef<HTMLDivElement>(null);
    useEffect(() => { if (failure)
        ref.current?.focus(); }, [failure]);
    if (!failure)
        return null;
    return <div className="auth-summary" role="alert" tabIndex={-1} ref={ref}><Warning aria-hidden="true"/><strong>{failure.title}</strong>{failure.body && <p>{failure.body}</p>}{failure.fields && <ul>{Object.entries(failure.fields).map(([id, message]) => <li key={id}><a href={`#${id}`} onClick={event => { event.preventDefault(); document.getElementById(id)?.focus(); }}>{message}</a></li>)}</ul>}<ErrorReference reference={failure.reference} /></div>;
}
export function FieldError({ id, message }: {
    id: string;
    message?: string;
}) {
    return message ? <p id={`${id}-error`} className="auth-field-error"><XCircle aria-hidden="true"/>{message}</p> : null;
}
export function Password({ value, setValue, label, error, autoComplete = "current-password", hint, required }: {
    value: string;
    setValue: (value: string) => void;
    label: string;
    error?: string;
    autoComplete?: string;
    hint?: string;
    required?: boolean;
}) {
    const [shown, setShown] = useState(false);
    return <div className={required ? 'req-field' : undefined}><label htmlFor="password">{label}{required && <span className="req-tag" aria-hidden="true"><span className="rq-need">Required</span><span className="rq-done">Done</span></span>}</label><div className="auth-password"><input id="password" required={required} autoComplete={autoComplete} type={shown ? 'text' : 'password'} value={value} onChange={e => setValue(e.target.value)} aria-invalid={Boolean(error)} aria-describedby={[error ? 'password-error' : '', hint ? 'password-hint' : ''].filter(Boolean).join(' ') || undefined}/><button type="button" aria-pressed={shown} onClick={() => setShown(!shown)}>{shown ? 'Hide' : 'Show'}</button></div>{hint && <p id="password-hint">{hint}</p>}<FieldError id="password" message={error}/></div>;
}
export function BusyButton({ busy, busyLabel = 'Signing in', children }: {
    busy: boolean;
    busyLabel?: string;
    children: ReactNode;
}) {
    return <button className="auth-primary" disabled={busy} aria-busy={busy} type="submit">{busy && <CircleNotch className="auth-spinner" aria-hidden="true"/>}{busy ? busyLabel : children}</button>;
}
function Qr({ uri }: {
    uri: string;
}) {
    const qr = qrcode(0, 'M');
    qr.addData(uri);
    qr.make();
    const size = qr.getModuleCount();
    const path: string[] = [];
    for (let row = 0; row < size; row++)
        for (let col = 0; col < size; col++)
            if (qr.isDark(row, col))
                path.push(`M${col + 4},${row + 4}h1v1h-1z`);
    return <svg className="auth-qr" viewBox={`0 0 ${size + 8} ${size + 8}`} role="img" aria-label="QR code for your authenticator app"><path d={path.join('')}/></svg>;
}
export default function Screens({ path, navigate, probeFailed }: Props) {
    const back = safeReturn(new URLSearchParams(window.location.search).get('return'));
    const [email, setEmail] = useState('');
    const [password, setPassword] = useState('');
    const [code, setCode] = useState('');
    const [busy, setBusy] = useState(false);
    const [failure, setFailure] = useState<Failure | null>(() => path === '/sign-in' && takeGoogleAnswer(SIGN_IN_GOOGLE) || (new URLSearchParams(window.location.search).has('ended') ? { title: 'Your session ended', body: 'Sign in again to pick up where you left off.', reference: null } : new URLSearchParams(window.location.search).has('reset') ? { title: 'Your password was changed', body: 'Sign in with your new password.', reference: null } : null));
    // All enrollment material stays in component memory. Reload discards it and returns to password confirmation.
    const [enrollment, setEnrollment] = useState<Enrollment | null>(null);
    const [confirmed, setConfirmed] = useState(false);
    const [saved, setSaved] = useState(false);
    const [notice, setNotice] = useState('');
    const isChoose = path === '/sign-in/organization';
    const isEnroll = path === '/sign-in/mfa/enroll';
    const isLogin = path === '/sign-in';
    const headingRef = useRef<HTMLHeadingElement>(null);
    const [signup, setSignup] = useState(false);
    const [google, setGoogle] = useState<'on' | 'off' | 'gone'>('off');
    // Unknown (null) keeps asking for the password, as before (P10).
    const [hasPassword, setHasPassword] = useState<boolean | null | undefined>(isEnroll ? undefined : null);
    const [again, setAgain] = useState(false);
    const passwordless = hasPassword === false;
    useEffect(() => {
        if (!isLogin && !isEnroll)
            return;
        let active = true;
        void loadGoogle().then(status => {
            if (!active)
                return;
            setHasPassword(status?.has_password ?? null);
            setGoogle(status?.enabled ? 'on' : 'off');
        });
        if (isLogin)
            void loadSignupConfig().then(config => { if (active) setSignup(config?.enabled === true); });
        return () => { active = false; };
    }, [isLogin, isEnroll]);
    useEffect(() => {
        if (!isLogin || !new URLSearchParams(window.location.search).has('google'))
            return;
        forgetSignupDraft();
        const url = new URL(window.location.href);
        url.searchParams.delete('google');
        window.history.replaceState(window.history.state, '', url.pathname + url.search);
    }, [isLogin]);
    function googleAnswered(answer: Exclude<Started, { kind: 'left' }>) {
        if (answer.kind === 'off') {
            setGoogle('gone');
            setFailure(null);
        }
        else if (answer.kind === 'limited')
            setFailure({ title: 'Too many tries with Google', body: `Nothing was changed. Try again ${answer.wait}, or use your work email.` });
        else
            setFailure({ title: 'We could not reach the server', body: NETWORK, reference: answer.kind === 'network' ? answer.reference : undefined });
    }
    async function signInAgain() {
        // The session still owes enrolment, so it must end first or /sign-in sends the person straight back.
        if (await signOut())
            navigate('/sign-in');
        else
            setFailure({ title: 'We could not reach the server', body: 'Nothing was changed. Check your connection and try again.' });
    }
    // E13-S33: arriving here (sign out, session end) must not leave focus on the body; the next Tab reaches Email.
    useEffect(() => { if (isLogin && (!document.activeElement || document.activeElement === document.body)) headingRef.current?.focus(); }, [isLogin]);
    // The verify form unmounts when the chooser takes its place: the heading takes focus rather than the body (2.4.3).
    useEffect(() => { if (isChoose) headingRef.current?.focus(); }, [isChoose]);
    const heading = isChoose ? 'Choose an Organization' : isLogin ? 'Sign In' : isEnroll ? confirmed ? 'Save Your Recovery Codes' : 'Secure Your Account' : 'Two-Step Verification';
    const subline = isChoose ? 'Your account belongs to more than one. Pick where to work. You can switch later from the menu.' : isLogin ? 'Use your work email and password.' : isEnroll ? confirmed ? 'Each code works once if you lose your device. We show them only now.' : 'Your organization requires a second step. It takes a minute.' : 'Enter the 6-digit code from your authenticator app.';
    useEffect(() => setPageTitle(heading), [heading]);
    async function finish() {
        const access = await probe();
        if (access === 'error') {
            setFailure({ title: 'We could not reach the server', body: 'Your input is kept. Check your connection and try again.' });
            return;
        }
        const target = destination(access, back);
        navigate(target + (access === 'verified' ? '' : `?return=${encodeURIComponent(back)}`));
    }
    async function submit(event: FormEvent) {
        event.preventDefault();
        setFailure(null);
        const fields: Record<string, string> = {};
        if (isLogin && !email)
            fields.email = 'Enter your email address.';
        if ((isLogin || (isEnroll && !enrollment && !passwordless)) && !password)
            fields.password = 'Enter your password.';
        if (!isLogin && (!isEnroll || enrollment) && !/^\d{6}$/.test(code))
            fields.code = 'Enter the 6-digit verification code.';
        if (Object.keys(fields).length) {
            setFailure(fix(fields));
            return;
        }
        setBusy(true);
        try {
            await ensureCsrf();
            if (isLogin) {
                const { response } = await apiClient.POST('/api/v1/auth/login', { body: { email, password }, headers: writeHeaders() });
                setPassword('');
                if (response.status !== 204) {
                    setFailure({ title: 'We could not sign you in', body: response.status === 401 ? UNIFORM : 'Something went wrong on our side. Nothing was changed and your email is kept. Try again.' });
                    return;
                }
                await finish();
            }
            else if (isEnroll && !enrollment) {
                const { response, data } = await apiClient.POST('/api/v1/auth/mfa/enroll', { body: passwordless ? {} : { password }, headers: writeHeaders() });
                setPassword('');
                if (response.status === 200 && data)
                    setEnrollment(data);
                else if (passwordless && response.status === 401) {
                    setAgain(true);
                    setFailure({ title: 'Sign in with Google again to continue', body: 'For your security this step has 10 minutes.' });
                }
                else if (passwordless)
                    setFailure({ title: 'We could not start two-step verification', body: 'Your setup was not changed. Try again.' });
                else
                    setFailure({ title: 'We could not confirm your password', body: response.status === 401 ? 'That password is not correct.' : 'Your setup was not changed. Try again.' });
            }
            else {
                const result = isEnroll ? await apiClient.POST('/api/v1/auth/mfa/confirm', { body: { code }, headers: writeHeaders() }) : await apiClient.POST('/api/v1/auth/mfa/verify', { body: { code }, headers: writeHeaders() });
                if (result.response.status !== 204) {
                    setFailure({ title: 'We could not verify your code', fields: { code: 'That code is not valid or has expired. Enter the newest code.' } });
                    return;
                }
                if (isEnroll) {
                    const access = await probe();
                    if (access === 'verified')
                        setConfirmed(true);
                    else if (access === 'error')
                        setFailure({ title: 'We could not reach the server', body: 'Check your connection and try again.' });
                    else
                        navigate(`${destination(access, back)}?return=${encodeURIComponent(back)}`);
                }
                else
                    await finish();
            }
        }
        catch {
            setFailure({ title: 'We could not reach the server', body: NETWORK, reference: null });
        }
        finally {
            setPassword('');
            setBusy(false);
        }
    }
    async function copy(value: string) {
        try {
            await navigator.clipboard.writeText(value);
            setNotice('Copied.');
        }
        catch {
            setNotice('Copy did not complete. Select the text and copy it, or download the codes.');
        }
    }
    function download() {
        if (!enrollment)
            return;
        const url = URL.createObjectURL(new Blob([enrollment.recovery_codes.join('\n')], { type: 'text/plain' }));
        const link = document.createElement('a');
        link.href = url;
        link.download = 'xlr8flo-recovery-codes.txt';
        link.click();
        URL.revokeObjectURL(url);
    }
    return <AuthLayout><main className="auth-main"><h1 ref={headingRef} tabIndex={-1}>{heading}</h1><p className="auth-subline">{subline}</p><Summary failure={failure ?? (probeFailed ? PROBE_FAILURE : null)}/>{isLogin && google === 'on' && <div className="auth-form"><GoogleButton purpose="sign_in" onAnswer={googleAnswered}/></div>}{isLogin && google === 'gone' && <p>Google sign-in is off. Use your work email.</p>}{isEnroll && !enrollment && hasPassword === undefined ? <p role="status">Loading</p> : again ? <div className="auth-form"><button className="auth-primary" type="button" onClick={() => void signInAgain()}>Sign in with Google again</button></div> : isChoose ? <OrganizationChooser back={back} navigate={navigate} /> : confirmed && enrollment ? <div className="auth-form"><div className="auth-codes" role="list" aria-label="Recovery codes">{enrollment.recovery_codes.map(value => <span key={value} role="listitem">{value}</span>)}</div><div className="auth-actions"><button onClick={() => void copy(enrollment.recovery_codes.join('\n'))}>Copy codes</button><button onClick={download}>Download</button></div><label className="auth-check"><input type="checkbox" checked={saved} onChange={e => setSaved(e.target.checked)}/>I saved these codes somewhere safe.</label><button className="auth-primary" disabled={!saved || busy} onClick={() => void finish()}>Continue to XLR8 FLO</button></div> : <form className="auth-form" noValidate onSubmit={event => void submit(event)}>{isLogin && <div><label htmlFor="email">Email</label><input id="email" type="email" autoComplete="username" value={email} onChange={e => setEmail(e.target.value)} aria-invalid={Boolean(failure?.fields?.email)} aria-describedby={failure?.fields?.email ? 'email-error' : undefined}/><FieldError id="email" message={failure?.fields?.email}/></div>}{(isLogin || (isEnroll && !enrollment && !passwordless)) && <Password value={password} setValue={setPassword} label={isLogin ? 'Password' : 'Confirm your password'} error={failure?.fields?.password}/>}{isEnroll && !enrollment && !passwordless && <p>We ask again before showing your setup key.</p>}{isLogin && <a className="auth-link auth-footer-link" href="/forgot-password">Forgot your password?</a>}{enrollment && <ol><li>Scan this code with an authenticator app.<Qr uri={enrollment.otpauth_uri}/><p>Or enter this key by hand</p><code className="auth-key">{enrollment.secret.match(/.{1,4}/g)?.join(' ')}</code><button type="button" onClick={() => void copy(enrollment.secret)}>Copy key</button></li><li>Enter the 6-digit code it shows.</li></ol>}{!isLogin && (!isEnroll || enrollment) && <div><label htmlFor="code">Verification code</label><input className="auth-code" id="code" inputMode="numeric" maxLength={6} autoComplete="one-time-code" autoFocus value={code} onChange={e => setCode(e.target.value)} aria-invalid={Boolean(failure?.fields?.code)} aria-describedby={failure?.fields?.code ? 'code-error' : undefined}/><FieldError id="code" message={failure?.fields?.code}/></div>}<BusyButton busy={busy}>{isLogin ? 'Sign in' : isEnroll ? enrollment ? 'Turn on and continue' : passwordless ? 'Set up two-step verification' : 'Continue' : 'Verify'}</BusyButton>{!isLogin && <><button className="auth-link" type="button" onClick={() => setNotice('Recovery-code sign-in is planned. Contact your administrator for help.')}>Use a recovery code</button><button className="auth-link" type="button" onClick={() => navigate(`/sign-in?return=${encodeURIComponent(back)}`)}>Back to sign in</button></>}</form>}<p role="status">{notice}</p>{isLogin && signup && <p>New to XLR8 FLO? <a className="auth-footer-link" href="/sign-up">Create an account</a></p>}{isLogin && <p className="auth-footer-links"><a className="auth-footer-link" href="/status">Service Status</a><a className="auth-footer-link" href="/terms">Terms of Service</a><a className="auth-footer-link" href="/privacy">Privacy Policy</a><a className="auth-footer-link" href="/subprocessors">Subprocessors</a></p>}<p aria-live="polite" className="visually-hidden">{heading}</p></main></AuthLayout>;
}

export function AuthLayout({ children, aside }: { children: ReactNode; aside?: ReactNode }) {
    return <div className="auth-root"><Backdrop /><div className="auth-card">{aside ?? (<aside className="auth-aside"><p className="auth-brand"><Buildings aria-hidden="true"/>XLR8 FLO</p><h2>One Record for Every Capital Dollar</h2><p className="auth-aside-copy">Plan, approve and buy with one traceable system of record.</p><ul className="auth-points"><li><ChartLine aria-hidden="true"/><span>Plan With Real Budgets<small>Reserved, committed and actual in one ledger.</small></span></li><li><ShieldCheck aria-hidden="true"/><span>Approve With Confidence<small>Every decision is recorded and cannot be edited.</small></span></li><li><CheckCircle aria-hidden="true"/><span>Buy Through a Completed RFQ<small>No purchase order without one.</small></span></li></ul></aside>)} {children}</div></div>;
}
