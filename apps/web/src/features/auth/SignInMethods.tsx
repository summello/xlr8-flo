import { useEffect, useRef, useState } from 'react';
import { apiClient } from '../../api/client';
import KeyValue from '../../components/help/KeyValue';
import { Confirm, needsStepUp, StepUp } from '../../components/ui/StepUp';
import ErrorReference from '../../components/ui/ErrorReference';
import GoogleButton from './GoogleButton';
import { ensureCsrf, writeHeaders } from './api';
import { isLimit, loadGoogle, waitPhrase, type GoogleStatus, type Started } from './google';

const HINT = 'If you use Google, open Your Preferences again after you sign in.';
const limited = (wait: string) => `Too many tries with Google. Nothing was changed. Try again ${wait}.`;
const RETURNED: Record<string, string> = {
    connected: 'Google is connected.',
    failed: 'Google was not connected. Nothing was changed. Try again.',
};

/** trial.md section 7 and P8: shown when Google sign-in is on. No screen offers "confirm with Google". */
export default function SignInMethods() {
    const [status, setStatus] = useState<GoogleStatus | null>(null);
    const [off, setOff] = useState(false);
    const [note, setNote] = useState(() => RETURNED[new URLSearchParams(window.location.search).get('google') ?? ''] ?? '');
    const [problem, setProblem] = useState('');
    const [stepUp, setStepUp] = useState(false);
    const [asking, setAsking] = useState(false);
    const heading = useRef<HTMLHeadingElement>(null);
    // Returned from Google: the card says so and takes focus, once it exists.
    const returned = useRef(note !== '');
    const shown = Boolean(status?.enabled) || off;

    useEffect(() => {
        let active = true;
        void loadGoogle().then(data => { if (active) setStatus(data); });
        return () => { active = false; };
    }, []);
    useEffect(() => {
        if (!shown || !returned.current)
            return;
        returned.current = false;
        window.history.replaceState(window.history.state, '', window.location.pathname + window.location.hash);
        heading.current?.focus();
    }, [shown]);

    async function disconnect() {
        setAsking(false);
        setNote('');
        setProblem('');
        try {
            await ensureCsrf();
            const { response } = await apiClient.POST('/api/v1/auth/google/disconnect', { headers: writeHeaders() });
            if (needsStepUp(response)) {
                setStepUp(true);
                return;
            }
            if (response.status === 204 || response.status === 404 || response.status === 409) {
                // Switched off, or the last way in: say what the server now says.
                const next = await loadGoogle();
                const gone = response.status === 204;
                // Not readable: keep the card, with what is known from the answer itself.
                setStatus(kept => next ?? (kept && gone ? { ...kept, connected: false } : kept));
                setOff(next ? !next.enabled : response.status === 404);
                setNote(gone ? 'Google is disconnected.' : '');
                if (!next && response.status === 409)
                    setProblem('Google was not disconnected. Nothing was changed. Try again.');
                heading.current?.focus();
                return;
            }
            if (isLimit(response)) {
                setProblem(limited(waitPhrase(response)));
                return;
            }
            setProblem('Google was not disconnected. Nothing was changed. Try again.');
        }
        catch {
            setProblem('We could not reach the server. Nothing was changed. Check your connection and try again.');
        }
    }
    function answered(answer: Exclude<Started, { kind: 'left' }>) {
        setNote('');
        setProblem('');
        if (answer.kind === 'step-up')
            setStepUp(true);
        else if (answer.kind === 'off')
            setOff(true);
        else if (answer.kind === 'limited')
            setProblem(limited(answer.wait));
        else
            setProblem('We could not reach the server. Nothing was changed. Check your connection and try again.');
    }

    if (!shown)
        return null;
    return <section aria-labelledby="methods-heading" className="preferences-card" id="sign-in-methods">
        <h2 id="methods-heading" ref={heading} tabIndex={-1}>Sign-In Methods</h2>
        <p role="status">{off ? 'Google sign-in is off.' : note}</p>
        {problem && <p className="field-error" role="alert">{problem}<ErrorReference /></p>}
        {!off && status && <>
            <dl className="project-facts">
                <KeyValue label="Password" help={null}>{status.has_password === false ? 'Not set' : 'Set'}</KeyValue>
                <KeyValue label="Google" help={null}>{status.connected ? 'Connected' : 'Not connected'}</KeyValue>
            </dl>
            {stepUp ? <StepUp className="refused-alert" googleHint={HINT} />
                : !status.connected ? <div className="preferences-actions"><GoogleButton purpose="link" label="Connect Google" divider={false} onAnswer={answered} /></div>
                    : status.has_password === false ? <p>Google is your only way in. To add a password, sign out and choose &quot;Forgot your password?&quot;</p>
                        : <div className="preferences-actions"><button type="button" onClick={() => setAsking(true)}>Disconnect Google</button></div>}
        </>}
        {asking && <Confirm title="Disconnect Google?" body="You will sign in with your email and password." confirm="Disconnect Google" onClose={() => setAsking(false)} onConfirm={() => void disconnect()} />}
    </section>;
}
