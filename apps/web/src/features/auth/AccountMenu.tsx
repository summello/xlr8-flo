import Writable from "../../components/shell/Writable";
import { CheckCircle } from '@phosphor-icons/react';
import { useEffect, useRef, useState } from 'react';
import { apiClient } from '../../api/client';
import { writeHeaders, organizationName, type Organizations, type Session } from './api';
import { formatDateTime } from '../../lib/format';
import ErrorReference from '../../components/ui/ErrorReference';
import FeedbackDialog from '../support/FeedbackDialog';
export default function AccountMenu({ administrator, navigate, onOpenTour }: {
    administrator: boolean;
    navigate: (href: string) => void;
    onOpenTour: (returnFocusTo: HTMLElement | null) => void;
}) {
    const menuRef = useRef<HTMLDetailsElement>(null);
    const summaryRef = useRef<HTMLElement>(null);
    const [organizations, setOrganizations] = useState<Organizations | null>(null);
    const [sessions, setSessions] = useState<Session[] | null>(null);
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);
    const [feedbackOpen, setFeedbackOpen] = useState(false);
    const [thanks, setThanks] = useState(false);
    useEffect(() => {
        let active = true;
        void apiClient.GET('/api/v1/auth/organizations').then(({ data }) => {
            if (active && data) setOrganizations(data);
        }).catch(() => { if (active) setError('Organizations could not be loaded. Try again.'); });
        return () => { active = false; };
    }, []);
    async function switchOrganization(org_id: string) {
        setBusy(true); setError('');
        try {
            const { response } = await apiClient.POST('/api/v1/auth/organization', { body: { org_id }, headers: writeHeaders() });
            if (response.status === 204) window.location.assign('/');
            else setError('Organization could not be selected. Try again or sign out.');
        } catch { setError('Check your connection and try again.'); }
        finally { setBusy(false); }
    }
    async function list() {
        setBusy(true);
        setError('');
        try {
            const { data, response } = await apiClient.GET('/api/v1/auth/sessions');
            if (response.status === 200 && data)
                setSessions(data);
            else
                setError('Sessions could not be loaded. Try again.');
        }
        catch {
            setError('Sessions could not be loaded. Check your connection and try again.');
        }
        finally {
            setBusy(false);
        }
    }
    async function logout() {
        setBusy(true);
        setError('');
        try {
            const { response } = await apiClient.POST('/api/v1/auth/logout', { headers: writeHeaders() });
            if (response.status === 204 || response.status === 401)
                navigate('/sign-in');
            else
                setError('Sign out did not complete. Try again.');
        }
        catch {
            setError('Sign out did not complete. Check your connection and try again.');
        }
        finally {
            setBusy(false);
        }
    }
    async function revoke(id: string, current: boolean) {
        setBusy(true);
        setError('');
        try {
            const { response } = await apiClient.DELETE('/api/v1/auth/sessions/{session_id}', { params: { path: { session_id: id } }, headers: writeHeaders() });
            if (response.status !== 204)
                setError('The session was not revoked. Try again.');
            else if (current)
                navigate('/sign-in');
            else
                await list();
        }
        catch {
            setError('The session was not revoked. Check your connection and try again.');
        }
        finally {
            setBusy(false);
        }
    }
    return <><details className="account-menu" ref={menuRef}><summary ref={summaryRef}>Account menu</summary><div className="account-panel">{organizations && <section aria-label="Your organizations">{organizations.items.map(item => <button key={item.org_id} disabled={busy || item.org_id === organizations.current_org_id} onClick={() => void switchOrganization(item.org_id)}>{organizationName(item)}{item.org_id === organizations.current_org_id && <><CheckCircle aria-hidden="true"/> Current organization</>}</button>)}</section>}<button onClick={() => { if (menuRef.current) menuRef.current.open = false; onOpenTour(summaryRef.current); }}>Take the tour</button><a href="/approvals/availability" onClick={event => { event.preventDefault(); navigate('/approvals/availability'); }}>Approval Availability</a><a href="/settings/preferences" onClick={event => { event.preventDefault(); navigate('/settings/preferences'); }}>Preferences</a><a href="/bin" onClick={event => { event.preventDefault(); navigate('/bin'); }}>Bin</a>{administrator && <a href="/settings/data-export" onClick={event => { event.preventDefault(); navigate('/settings/data-export'); }}>Data Export</a>}<Writable><button onClick={() => { if (menuRef.current) menuRef.current.open = false; setThanks(false); setFeedbackOpen(true); }}>Send Feedback</button></Writable><button disabled={busy} onClick={() => void list()}>Sessions</button><button disabled={busy} onClick={() => void logout()}>Sign out</button>{error && <p role="alert">{error}<ErrorReference /></p>}{sessions && <section aria-label="Sessions"><h2>Sessions</h2>{sessions.length === 0 ? <p>No active sessions.</p> : <ul>{sessions.map(session => <li key={session.id}>{session.user_agent} · Last seen {formatDateTime(session.last_seen_at)}{session.current && ' · Current session'}<Writable><button disabled={busy} onClick={() => void revoke(session.id, session.current)}>Revoke</button></Writable></li>)}</ul>}</section>}</div></details>{feedbackOpen && <FeedbackDialog open onOpenChange={setFeedbackOpen} onSent={() => setThanks(true)} />}{thanks && <p role="status">Thanks — your feedback was sent.</p>}</>;
}
