import { useEffect, type ReactNode } from "react";

import Signal from "../../components/ui/Signal";
import { setPageTitle } from "../../lib/page-title";
import "../status/status.css";
import { CONTACT_EMAIL, EFFECTIVE_DATE, ENTITY_NAME, GOVERNING_LAW, IN_FORCE, TO_BE_CONFIRMED } from "./legal";

const entity = ENTITY_NAME || TO_BE_CONFIRMED;
const contact = CONTACT_EMAIL || TO_BE_CONFIRMED;
const law = GOVERNING_LAW || TO_BE_CONFIRMED;
const effective = EFFECTIVE_DATE || TO_BE_CONFIRMED;

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id}>
      <h2 id={id}>{title}</h2>
      {children}
    </section>
  );
}

function Terms() {
  return (
    <>
      <Section id="terms-parties" title="Who These Terms Are Between">
        <p>
          These terms are between {entity} (&quot;we&quot;) and the organization that uses XLR8 FLO (&quot;you&quot;).
          Each person you give access to uses the service on your behalf. You are responsible for who you invite, what
          roles you give them and the content they put in.
        </p>
      </Section>
      <Section id="terms-availability" title="Availability on the Free Plan">
        <p>
          The free service is provided on a best-effort basis. We do not commit to 99.5% availability or to any other
          uptime figure.
        </p>
        <p>
          Our recovery targets are a recovery point of no more than 24 hours (you could lose up to 24 hours of work) and
          a recovery time of no more than 48 hours (the service could be unavailable for up to 48 hours). These are
          targets for a free service, not a guarantee. Keep your own export of anything you cannot afford to lose.
        </p>
      </Section>
      <Section id="terms-limits" title="Free Plan Limits">
        <p>There is one plan, Free. Its limits are:</p>
        <ul>
          <li>25 users</li>
          <li>500 projects</li>
          <li>1 GB of attachments</li>
          <li>300 notification emails a month</li>
        </ul>
        <p>
          Purchase-order transmissions and security notices are never counted or blocked. We may raise a limit for your
          organization.
        </p>
      </Section>
      <Section id="terms-use" title="Acceptable Use">
        <p>
          Do not break the law with the service, upload malicious files, try to reach another organization&apos;s data,
          or disrupt the service for others. Keep your sign-in details to yourself.
        </p>
      </Section>
      <Section id="terms-suspension" title="Suspension and Export">
        <p>
          We may suspend an organization that breaks these terms. From the moment of suspension, signing in to make
          changes and every change are blocked. You keep read and export access for 30 days by default. After that, access
          ends and we archive your organization&apos;s data. We do not delete an organization because it is suspended or
          inactive.
        </p>
        <p>
          Your organization&apos;s administrators can ask for an export of its business data and attachments in
          documented formats. Export files are kept for 7 days.
        </p>
        <p>
          A free trial ends after 30 days and then works like a suspended organization. A trial that is not converted is
          deleted 90 days after it ends, after a warning email.
        </p>
      </Section>
      <Section id="terms-deletion" title="Ending the Service and Deletion">
        <p>
          We delete an organization only when its administrator asks in writing and we have verified the request, or
          when the law requires it. When your organization is deleted, we de-identify financial and audit records and keep them for 8 years by
          default. A legal hold blocks deletion. The <a href="/privacy">Privacy Policy</a> says what else is kept.
        </p>
      </Section>
      <Section id="terms-data" title="Your Data">
        <p>
          Your content remains yours. We use it to provide the service to you. A Data Processing Agreement template is
          available on request.
        </p>
      </Section>
      <Section id="terms-incidents" title="Security Incidents">
        <p>
          If we confirm a security incident that affects your organization&apos;s data, we will email your organization
          administrators within 72 hours of confirming it, say what we know and what we are doing, and follow up as we
          learn more.
        </p>
      </Section>
      <Section id="terms-law" title="Law and Contact">
        <p>Governing law: {law}.</p>
        <p>Contact: {contact}.</p>
      </Section>
    </>
  );
}

function Privacy() {
  return (
    <>
      <Section id="privacy-who" title="Who Is Responsible">
        <p>
          {entity} runs XLR8 FLO. For the records your organization puts into the service, your organization decides what
          is collected and why, and we process it on its behalf. For accounts, sign-in and security records, we decide.
          Contact: {contact}.
        </p>
      </Section>
      <Section id="privacy-data" title="Personal Data We Store">
        <ul>
          <li>Account: email address, name, a hash of your password (never the password itself).</li>
          <li>Two-step verification: your authenticator secret, encrypted, and hashes of your recovery codes.</li>
          <li>Sign-up requests and invitations: email address and name, and for a sign-up a password hash.</li>
          <li>Sessions, security events and the audit log: a shortened IP address and your browser&apos;s user agent.</li>
          <li>Your activity: what you created, changed, approved, commented on or attached, and when.</li>
          <li>
            Display preferences, stored with your account: theme, locale, time zone, grid layouts and saved views.
          </li>
          <li>
            Vendor records: contact names, email addresses and phone numbers, and tax identifiers and bank details, which
            can identify a person who trades in their own name.
          </li>
          <li>
            Email records: recipient names and addresses, delivery results and a list of addresses we no longer send to.
          </li>
          <li>Anything else your organization types or uploads, including feedback you send us and attachments.</li>
        </ul>
      </Section>
      <Section id="privacy-purposes" title="Why We Store It">
        <p>
          To sign you in, run projects, approvals and purchasing for your organization, send the notifications and
          purchase orders it asks for, keep an accurate financial and audit record, protect the service against misuse
          and help you when you ask. We do not sell personal data or use it for advertising.
        </p>
      </Section>
      <Section id="privacy-retention" title="How Long We Keep It">
        <ul>
          <li>While your organization uses the service, its records are kept.</li>
          <li>A suspended organization keeps read and export access for 30 days by default.</li>
          <li>
            After that, its data is archived. We do not delete an organization because it is suspended or inactive. We
            delete it when its administrator asks in writing and we have verified the request, or when the law requires
            it.
          </li>
          <li>Export files are kept for 7 days.</li>
          <li>
            A free trial that is not converted is deleted 90 days after it ends, after a warning email. A keyed hash of
            its email address and Google account is kept so that one person gets one trial.
          </li>
          <li>
            After an organization is deleted, financial and audit records are kept, de-identified, for 8 years by
            default. A legal hold blocks deletion.
          </li>
          <li>Database backups: daily copies are kept for 30 days and monthly copies for 365 days.</li>
          <li>
            Backup copies of attachments and imported files: each copy is kept for 365 days. Deleted data can stay in
            backups until the copy that holds it expires.
          </li>
        </ul>
      </Section>
      <Section id="privacy-cookies" title="Cookies and Browser Storage">
        <p>
          We set two cookies: one keeps you signed in and one protects against forged requests. We use no tracking or
          advertising cookies. A sign-in lasts at most 12 hours and ends after 8 hours without use.
        </p>
        <p>
          Your browser&apos;s local storage keeps a copy of your theme so the page does not flash, and may hold a grid
          layout until it syncs. Session storage keeps a flag that the purchase-order issue animation has played.
        </p>
      </Section>
      <Section id="privacy-sharing" title="Who Else Handles It">
        <p>
          We use the providers on the <a href="/subprocessors">subprocessor list</a>. A Data Processing Agreement
          template is available on request.
        </p>
      </Section>
      <Section id="privacy-rights" title="Your Rights">
        <p>
          You can ask to see, correct, export or delete your personal data, or object to how it is used. Where your
          organization controls the record, ask its administrator first. Some records cannot be deleted because financial
          and audit rules require them. Write to {contact}. You may also complain to your data protection authority.
        </p>
      </Section>
    </>
  );
}

const SUBPROCESSORS = [
  {
    name: "Google Cloud",
    purpose: "Runs the application, keeps its logs and holds its secrets.",
    data: "All data while it is processed; logs; secrets.",
    region: `Application: us-central1 (United States). Logs: ${TO_BE_CONFIRMED}.`,
  },
  {
    name: "Cloudflare",
    purpose: "Serves the web application, DNS and attachment and backup storage (R2).",
    data: "Web traffic including IP addresses; attachments; encrypted database backups and attachment backup copies.",
    region: "Global network. Storage location is chosen automatically by Cloudflare: " + TO_BE_CONFIRMED + ".",
  },
  {
    name: "Neon",
    purpose: "Database.",
    data: "All records other than attachment files.",
    region: TO_BE_CONFIRMED,
  },
  {
    name: "Resend",
    purpose: "Sends email.",
    data: "Recipient addresses and names, message content and attached purchase orders.",
    region: TO_BE_CONFIRMED,
  },
  {
    name: "GitHub",
    purpose:
      "Runs the nightly backup, which handles the database dump on a GitHub-hosted runner before encrypting it, and the monthly restore drill, which decrypts the latest backup into a temporary database on a GitHub-hosted runner and downloads a sample of 50 attachments. The backup decryption key is held as a GitHub Actions secret.",
    data: "A full database copy and sampled attachments, for the length of the job.",
    region: TO_BE_CONFIRMED,
  },
  {
    name: "abuse.ch (only if enabled)",
    purpose: "Checks whether an uploaded file is known malware.",
    data: "A hash of the file only, never the file.",
    region: TO_BE_CONFIRMED,
  },
] as const;

function Subprocessors() {
  return (
    <>
      <p>Providers that process data for XLR8 FLO.</p>
      {SUBPROCESSORS.map((item, index) => (
        <Section key={item.name} id={`subprocessor-${index}`} title={item.name}>
          <p>{item.purpose}</p>
          <p>Data: {item.data}</p>
          <p>Region: {item.region}</p>
        </Section>
      ))}
    </>
  );
}

const PAGES = {
  "/terms": { title: "Terms of Service", Body: Terms },
  "/privacy": { title: "Privacy Policy", Body: Privacy },
  "/subprocessors": { title: "Subprocessors", Body: Subprocessors },
} as const;

/** Public, signed out, no API call (E20-S01 P2). */
export default function LegalPage({ path }: { path: keyof typeof PAGES }) {
  const { title, Body } = PAGES[path];
  useEffect(() => setPageTitle(title), [title]);
  return (
    <div className="status-page">
      <main>
        <h1>{title}</h1>
        {IN_FORCE ? <p>In force from {effective}.</p> : <Signal tone="warning" label="Draft. Not yet in force." />}
        <Body />
        <nav aria-label="Legal">
          {Object.entries(PAGES).filter(([href]) => href !== path).map(([href, page]) => (
            <p key={href}><a href={href}>{page.title}</a></p>
          ))}
          <p><a href="/sign-in">Go to sign in</a></p>
        </nav>
      </main>
    </div>
  );
}
