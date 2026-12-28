import { useEffect, useState } from 'react';
import { startGoogle, type Purpose, type Started } from './google';
import '../../styles/google.css';

type Props = {
    purpose: Purpose;
    /** Kept for the trip to Google (never the password). */
    beforeLeave?: () => void;
    onAnswer: (answer: Exclude<Started, { kind: 'left' }>) => void;
    divider?: boolean;
    label?: string;
};

/** trial.md section 1. The logo is bundled: nothing is requested from Google until this is pressed. */
export default function GoogleButton({ purpose, beforeLeave, onAnswer, divider = true, label = 'Continue with Google' }: Props) {
    const [leaving, setLeaving] = useState(false);
    // Back from Google's page, the browser may show this one as it was left.
    useEffect(() => {
        const shown = (event: PageTransitionEvent) => { if (event.persisted) setLeaving(false); };
        window.addEventListener('pageshow', shown);
        return () => window.removeEventListener('pageshow', shown);
    }, []);
    async function press() {
        setLeaving(true);
        beforeLeave?.();
        const answer = await startGoogle(purpose);
        if (answer.kind === 'left')
            return;
        setLeaving(false);
        onAnswer(answer);
    }
    return <div className="google-block">
        <button type="button" className="google-button" disabled={leaving} aria-busy={leaving} onClick={() => void press()}>
            <svg viewBox="0 0 48 48" aria-hidden="true" focusable="false">
                <path className="google-red" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"/>
                <path className="google-blue" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"/>
                <path className="google-yellow" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59 s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"/>
                <path className="google-green" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"/>
            </svg>
            <span>{leaving ? 'Opening Google' : label}</span>
        </button>
        {divider && <p className="google-divider">or use your work email</p>}
    </div>;
}
