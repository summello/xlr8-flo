import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { apiClient } from '../../api/client';
import type { components } from '../../api/generated/schema';
import KeyValue from '../../components/help/KeyValue';
import ReqField from '../../components/requisitions/ReqField';
import NotFound from '../../components/shell/NotFound';
import { NOT_FOUND_TITLE, setPageTitle } from '../../lib/page-title';
import { referenceOf } from '../../lib/support';
import { megabytes } from '../../lib/trial';
import '../../styles/auth.css';
import '../../styles/requisitions.css';
import { destination, ensureCsrf, loadSignupConfig, probe, signOut, writeHeaders, type Access, type SignupConfig } from './api';
import GoogleButton from './GoogleButton';
import { isLimit, loadGoogle, waitPhrase, type Started } from './google';
import { forgetSignupDraft, keepSignupDraft, readSignupDraft, SIGN_UP_GOOGLE, takeGoogleAnswer } from './messages';
import { AuthLayout, BusyButton, FieldError, NETWORK, fix, Password, Summary, type Failure } from './Screens';

type Props = { path: string; navigate: (href: string) => void };
type Offer = components['schemas']['TrialOffer'];
type Problem = { errors?: { field: string; message: string }[] | null; checks?: { problem?: string } | null } | undefined;

const UNREACHABLE: Failure = { title: 'We could not reach the server', body: NETWORK };
const OFFLINE: Failure = { ...UNREACHABLE, reference: null };
const HINT = 'At least 15 characters. A passphrase works well; pasting from a password manager is fine.';
const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const RESEND_SECONDS = 60;

// These live in memory only: a reload forgets them.
let sent = { full_name: '', company: '', email: '' };
let again: typeof sent | null = null;
let token: string | null = null;
function takeToken(): string | null {
    const query = new URLSearchParams(window.location.search);
    if (query.has('token')) {
        token = query.get('token') || null;
        window.history.replaceState(window.history.state, '', '/verify');
    }
    return token;
}

const fromServer = (problem: Problem): Failure => fix(Object.fromEntries((problem?.errors ?? []).map(item => [item.field.split('.').pop()!, item.message])), referenceOf(problem));
const limited = (response: Response, lead = 'Nothing was created. Everything you entered is kept.'): Failure => ({ title: 'Too many sign-up attempts', body: `${lead} Try again ${waitPhrase(response)}.` });

/** The auth card with a heading that takes focus when it changes, or on another `attempt`, unless a summary has it. */
function Card({ heading, subline, failure = null, attempt = 0, children }: { heading: string; subline?: ReactNode; failure?: Failure | null; attempt?: number; children?: ReactNode }) {
    const ref = useRef<HTMLHeadingElement>(null);
    useEffect(() => setPageTitle(heading), [heading]);
    useEffect(() => {
        if (!failure)
            ref.current?.focus();
        // Nothing else moves focus: a failure has its own.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [heading, attempt]);
    return <AuthLayout><main className="auth-main"><h1 ref={ref} tabIndex={-1}>{heading}</h1>{subline && <p className="auth-subline">{subline}</p>}<Summary failure={failure}/>{children}</main></AuthLayout>;
}

function Terms({ checked, onChange, error }: { checked: boolean; onChange: (value: boolean) => void; error?: string }) {
    return <div className="req-field">
        <label className="auth-check"><input id="accept_terms" type="checkbox" required checked={checked} onChange={event => onChange(event.target.checked)} aria-invalid={error ? true : undefined} aria-describedby={error ? 'accept_terms-error' : undefined}/>I agree to the terms of service and privacy notice.</label>
        <p className="auth-footer-links"><a className="auth-footer-link" href="/terms" target="_blank" rel="noreferrer">Terms of Service</a><a className="auth-footer-link" href="/privacy" target="_blank" rel="noreferrer">Privacy Policy</a></p>
        <FieldError id="accept_terms" message={error}/>
    </div>;
}

function After({ trial }: { trial: Offer }) {
    return <p className="auth-subline">{`After ${trial.days} days your organization becomes read-only for another 30. If you do not continue, we delete its data 90 days after the trial ends and email you first. Financial and audit records stay, with names removed.`}</p>;
}

function Text({ id, label, value, onChange, error, type = 'text', autoComplete }: { id: string; label: string; value: string; onChange: (value: string) => void; error?: string; type?: string; autoComplete: string }) {
    return <ReqField id={id} label={label} help="" error={error}>{props => <input {...props} type={type} autoComplete={autoComplete} value={value} onChange={event => onChange(event.target.value)}/>}</ReqField>;
}

function Create({ trial, navigate, onGone }: { trial: Offer | null; navigate: Props['navigate']; onGone: () => void }) {
    const [draft, setDraft] = useState(() => again ?? readSignupDraft());
    const [failure, setFailure] = useState<Failure | null>(() => {
        const answer = takeGoogleAnswer(SIGN_UP_GOOGLE);
        const typed = new URLSearchParams(window.location.search).get('google') === 'address' && readSignupDraft().email;
        return answer && typed ? { ...answer, body: `${answer.body} Email filled in.` } : answer;
    });
    const [busy, setBusy] = useState(false);
    const [google, setGoogle] = useState<'on' | 'off' | 'gone'>('off');
    useEffect(() => {
        forgetSignupDraft();
        again = null;
        if (new URLSearchParams(window.location.search).has('google'))
            window.history.replaceState(window.history.state, '', window.location.pathname);
    }, []);
    useEffect(() => {
        if (!trial)
            return;
        let active = true;
        void loadGoogle().then(status => { if (active && status?.enabled) setGoogle('on'); });
        return () => { active = false; };
    }, [trial]);
    const set = (key: keyof typeof draft) => (value: string) => setDraft(old => ({ ...old, [key]: value }));

    function answered(answer: Exclude<Started, { kind: 'left' }>) {
        if (answer.kind === 'off') {
            setGoogle('gone');
            setFailure(null);
        }
        else if (answer.kind === 'limited')
            setFailure({ title: 'Too many tries with Google', body: `Nothing was changed. Try again ${answer.wait}, or use your work email.` });
        else
            setFailure({ ...UNREACHABLE, reference: answer.kind === 'network' ? answer.reference : undefined });
    }
    async function submit(event: FormEvent) {
        event.preventDefault();
        const fields: Record<string, string> = {};
        if (!draft.full_name.trim())
            fields.full_name = 'Enter your full name.';
        if (!draft.company.trim())
            fields.company = 'Enter your company name.';
        if (!EMAIL.test(draft.email.trim()))
            fields.email = 'Enter a valid work email.';
        if (Object.keys(fields).length) {
            setFailure(fix(fields));
            return;
        }
        setBusy(true);
        setFailure(null);
        try {
            await ensureCsrf();
            const { response, error } = await apiClient.POST('/api/v1/signup', { body: draft, headers: writeHeaders() });
            if (response.status === 202) {
                sent = { ...draft, email: draft.email.trim() };
                navigate('/sign-up/verify');
            }
            else if (response.status === 404)
                onGone();
            else if (response.status === 422)
                setFailure(fromServer(error as Problem));
            else
                setFailure(isLimit(response) ? limited(response) : UNREACHABLE);
        }
        catch {
            setFailure(OFFLINE);
        }
        finally {
            setBusy(false);
        }
    }
    const errors = failure?.fields;
    const subline = trial ? `Free for ${trial.days} days, with ${trial.users} users, ${trial.projects} projects and ${megabytes(trial.storage_bytes)} MB of files.` : 'Start with your work email. We verify it next.';
    return <Card heading="Create Your Account" subline={subline} failure={failure}>
        {google === 'on' && <div className="auth-form"><GoogleButton purpose="trial" beforeLeave={() => keepSignupDraft(draft)} onAnswer={answered}/></div>}
        {google === 'gone' && <p>Google sign-in is off. Use your work email.</p>}
        <form className="auth-form" noValidate onSubmit={event => void submit(event)}>
            <Text id="full_name" label="Full name" autoComplete="name" value={draft.full_name} onChange={set('full_name')} error={errors?.full_name}/>
            <Text id="company" label="Company" autoComplete="organization" value={draft.company} onChange={set('company')} error={errors?.company}/>
            <Text id="email" label="Work email" type="email" autoComplete="email" value={draft.email} onChange={set('email')} error={errors?.email}/>
            <BusyButton busy={busy} busyLabel="Creating">Create account</BusyButton>
            {trial && <After trial={trial}/>}
        </form>
        <p>Already have an account? <a className="auth-footer-link" href="/sign-in">Sign in</a></p>
    </Card>;
}

function CheckEmail({ navigate, onGone }: { navigate: Props['navigate']; onGone: () => void }) {
    const [email] = useState(sent.email);
    const [failure, setFailure] = useState<Failure | null>(null);
    const [note, setNote] = useState('');
    const [busy, setBusy] = useState(false);
    const [wait, setWait] = useState(0);
    useEffect(() => { if (!email) navigate('/sign-up'); }, [email, navigate]);
    useEffect(() => {
        if (!wait)
            return;
        const timer = window.setTimeout(() => setWait(0), wait * 1000);
        return () => window.clearTimeout(timer);
    }, [wait]);
    function change() {
        again = { ...sent, email: '' };
        navigate('/sign-up');
    }
    async function resend() {
        setBusy(true);
        setFailure(null);
        setNote('');
        try {
            await ensureCsrf();
            const { response } = await apiClient.POST('/api/v1/signup/resend', { body: { email }, headers: writeHeaders() });
            if (response.status === 202) {
                setNote('A new link is on its way. You can resend again in a minute.');
                setWait(RESEND_SECONDS);
            }
            else if (response.status === 404)
                onGone();
            else if (isLimit(response)) {
                setFailure({ title: 'Resend paused', body: `You can ask for another link ${waitPhrase(response)}. Links already sent still work until they expire.` });
                setWait(Number(response.headers.get('Retry-After')) || RESEND_SECONDS);
            }
            else
                setFailure(UNREACHABLE);
        }
        catch {
            setFailure(OFFLINE);
        }
        finally {
            setBusy(false);
        }
    }
    if (!email)
        return null;
    return <Card heading="Check Your Email" subline={`If ${email} can create an account, a verification link is on its way. It expires in 24 hours.`} failure={failure}>
        <div className="auth-form">
            <p className="invite-box">Nothing to do here once you click the link: it brings you back and finishes setup.</p>
            <button className="auth-primary" type="button" disabled={busy || wait > 0} onClick={() => void resend()}>Resend link</button>
            <button type="button" onClick={change}>Use a different email</button>
            <p>You can resend once a minute. Check your spam folder if it does not arrive.</p>
            <p role="status">{note}</p>
        </div>
    </Card>;
}

function Company({ trial, navigate }: { trial: Offer; navigate: Props['navigate'] }) {
    const [who, setWho] = useState<components['schemas']['SignupGoogle'] | null>(null);
    const [attempt, setAttempt] = useState(0);
    const [company, setCompany] = useState('');
    const [terms, setTerms] = useState(false);
    const [busy, setBusy] = useState(false);
    const [failure, setFailure] = useState<Failure | null>(null);
    useEffect(() => { forgetSignupDraft(); }, []);
    useEffect(() => {
        let active = true;
        void apiClient.GET('/api/v1/signup/google').then(({ data, response }) => {
            if (!active)
                return;
            if (data) {
                setFailure(null);
                setWho(data);
            }
            else if (response.status === 404)
                navigate('/sign-up');
            else
                setFailure(isLimit(response) ? { title: 'Too many tries with Google', body: `Nothing was changed. Try again ${waitPhrase(response)}.` } : UNREACHABLE);
        }).catch(() => { if (active) setFailure(OFFLINE); });
        return () => { active = false; };
    }, [attempt, navigate]);
    async function submit(event: FormEvent) {
        event.preventDefault();
        const fields: Record<string, string> = {};
        if (!company.trim())
            fields.company = 'Enter your company name.';
        if (!terms)
            fields.accept_terms = 'Agree to continue.';
        if (Object.keys(fields).length) {
            setFailure(fix(fields));
            return;
        }
        setBusy(true);
        setFailure(null);
        try {
            await ensureCsrf();
            const { response, error } = await apiClient.POST('/api/v1/signup/google', { body: { company, accept_terms: terms }, headers: writeHeaders() });
            const problem = error as Problem;
            if (response.status === 204) {
                const access = await probe();
                if (access !== 'error')
                    navigate(destination(access, '/') + (access === 'verified' ? '' : '?return=%2F'));
                else
                    setFailure(UNREACHABLE);
            }
            else if (response.status === 422)
                setFailure(fromServer(problem));
            else if (response.status === 404)
                navigate('/sign-up?google=expired');
            else if (response.status === 409 && problem?.checks?.problem === 'account_exists')
                navigate('/sign-in?google=password');
            else if (response.status === 409 && problem?.checks?.problem === 'trial_already_used')
                navigate('/sign-in?google=trial_used');
            else if (response.status === 409 && problem?.checks?.problem === 'sign_in_again')
                navigate('/sign-in?google=trial_ready');
            else
                setFailure(isLimit(response) ? limited(response) : UNREACHABLE);
        }
        catch {
            setFailure(OFFLINE);
        }
        finally {
            setBusy(false);
        }
    }
    return <Card heading="Name Your Company" subline="Google confirmed your email. This is the last step." failure={failure} attempt={attempt}>
        {who ? <form className="auth-form" noValidate onSubmit={event => void submit(event)}>
            <dl className="invite-details"><KeyValue label="Name" help={null}>{who.full_name}</KeyValue><KeyValue label="Email" help={null}>{who.email}</KeyValue></dl>
            <Text id="company" label="Company" autoComplete="organization" value={company} onChange={setCompany} error={failure?.fields?.company}/>
            <Terms checked={terms} onChange={setTerms} error={failure?.fields?.accept_terms}/>
            <BusyButton busy={busy} busyLabel="Creating">{`Start ${trial.days}-day trial`}</BusyButton>
            <a className="auth-footer-link" href="/sign-up">Not you? Use a different account</a>
            <After trial={trial}/>
        </form> : failure ? <div className="auth-form"><button type="button" onClick={() => { setFailure(null); setAttempt(n => n + 1); }}>Try again</button></div> : <p role="status">Loading</p>}
    </Card>;
}

type Link = 'form' | 'checking' | 'done' | 'bad' | 'down';
const LINK: Record<Link, [heading: string, subline?: string]> = {
    form: ['Finish Setting Up', 'Choose a password to confirm your email.'],
    checking: ['Confirming Your Email'],
    done: ['Email Confirmed', 'Your email is confirmed. Sign in to continue.'],
    bad: ['This Link No Longer Works', 'It was already used, has expired, or is not complete. If you reloaded this page, open the link in your email again.'],
    down: ['Email Not Confirmed Yet', 'We could not reach the server. Nothing was changed and your link still works.'],
};

function Verify({ held, navigate, onGone }: { held: string | null; navigate: Props['navigate']; onGone: () => void }) {
    const [state, setState] = useState<Link>(held ? 'form' : 'bad');
    const [password, setPassword] = useState('');
    const [terms, setTerms] = useState(false);
    const [failure, setFailure] = useState<Failure | null>(null);
    async function submit(event: FormEvent) {
        event.preventDefault();
        const fields: Record<string, string> = {};
        if (Array.from(password.normalize('NFKC')).length < 15)
            fields.password = 'Use at least 15 characters.';
        if (!terms)
            fields.accept_terms = 'Agree to continue.';
        if (Object.keys(fields).length) {
            setFailure(fix(fields));
            return;
        }
        setFailure(null);
        setState('checking');
        try {
            await ensureCsrf();
            const { response, error } = await apiClient.POST('/api/v1/signup/verify', { body: { token: held!, password, accept_terms: terms }, headers: writeHeaders() });
            setPassword('');
            if (response.status === 200)
                setState('done');
            else if (response.status === 400)
                setState('bad');
            else if (response.status === 404)
                onGone();
            else if (response.status === 422 || isLimit(response)) {
                setFailure(response.status === 422 ? fromServer(error as Problem) : limited(response, 'Nothing was changed.'));
                setState('form');
            }
            else
                setState('down');
        }
        catch {
            setPassword('');
            setState('down');
        }
    }
    const [heading, subline] = LINK[state];
    return <Card heading={heading} subline={subline} failure={failure}>
        {state === 'checking' && <p role="status">Confirming your email</p>}
        {state === 'form' && <form className="auth-form" noValidate onSubmit={event => void submit(event)}>
            <Password value={password} setValue={setPassword} label="Password" autoComplete="new-password" hint={HINT} required error={failure?.fields?.password}/>
            <Terms checked={terms} onChange={setTerms} error={failure?.fields?.accept_terms}/>
            <button className="auth-primary" type="submit">Confirm email</button>
        </form>}
        {state === 'down' && <div className="auth-form"><button className="auth-primary" type="button" onClick={() => setState('form')}>Try again</button></div>}
        {state === 'bad' && <p>If you have tried several times, wait 15 minutes and open the link in your email again.</p>}
        {(state === 'done' || state === 'bad') && <div className="auth-form">
            <button className="auth-primary" type="button" onClick={() => navigate('/sign-in')}>Go to sign in</button>
            {state === 'bad' && <button type="button" onClick={() => navigate('/sign-up')}>Sign up again</button>}
        </div>}
    </Card>;
}

/** E30-S10 P1: `/sign-up`, `/sign-up/verify`, `/sign-up/company` and `/verify`, all behind the server's switches. */
export default function SignUp({ path, navigate }: Props) {
    const verifying = path === '/verify';
    const [held] = useState(() => verifying ? takeToken() : null);
    const [access, setAccess] = useState<Access | null>(null);
    const [config, setConfig] = useState<SignupConfig | null | undefined>(undefined);
    const [attempt, setAttempt] = useState(0);
    const [gone, setGone] = useState(false);
    const [failure, setFailure] = useState<Failure | null>(null);
    useEffect(() => () => { token = null; }, []);
    useEffect(() => {
        let active = true;
        // Who is there first: a signed-in session is refused some of the calls below.
        void probe().then(async found => {
            if (!active)
                return;
            if (!verifying && found !== 'signin' && found !== 'error') {
                navigate(destination(found, '/') + (found === 'verified' ? '' : '?return=%2F'));
                return;
            }
            setAccess(found);
            if (found === 'signin') {
                const answer = await loadSignupConfig();
                if (active)
                    setConfig(answer);
            }
        });
        return () => { active = false; };
    }, [attempt, navigate, verifying]);
    const notFound = gone || config?.enabled === false || (path === '/sign-up/company' && config != null && !config.trial);
    useEffect(() => { if (notFound) setPageTitle(NOT_FOUND_TITLE); }, [notFound]);
    const retry = () => { setFailure(null); setAccess(null); setConfig(undefined); setAttempt(n => n + 1); };
    async function leave() {
        setFailure(null);
        if (await signOut())
            retry();
        else
            setFailure({ title: 'We could not reach the server', body: 'You are still signed in. Check your connection and try again.' });
    }

    if (notFound)
        return <main><NotFound navigate={navigate} standalone/></main>;
    if (access === 'error' || config === null)
        return <Card heading={verifying ? 'Email Not Confirmed Yet' : 'We could not load this page'} failure={UNREACHABLE}><div className="auth-form"><button type="button" onClick={retry}>Try again</button></div></Card>;
    if (verifying && access !== null && access !== 'signin')
        return <Card heading="You are signed in" subline="Sign out to finish setting up the new account." failure={failure}><div className="auth-form"><button className="auth-primary" type="button" onClick={() => void leave()}>Sign out and continue</button></div></Card>;
    if (!config)
        return <AuthLayout><main className="auth-main"><div role="status"><h1>Loading</h1></div></main></AuthLayout>;
    const trial = config.trial ?? null;
    const onGone = () => setGone(true);
    if (verifying)
        return <Verify held={held} navigate={navigate} onGone={onGone}/>;
    if (path === '/sign-up/verify')
        return <CheckEmail navigate={navigate} onGone={onGone}/>;
    if (path === '/sign-up/company')
        return <Company trial={trial!} navigate={navigate}/>;
    return <Create trial={trial} navigate={navigate} onGone={onGone}/>;
}
