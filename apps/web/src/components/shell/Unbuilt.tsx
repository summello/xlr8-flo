const ADMINISTRATION = [
  ["/admin/approval-workflows", "Approval Workflows", "Who approves what, in which order."],
  ["/admin/vendor-questionnaires", "Vendor Questionnaires", "What a new vendor is asked."],
  ["/admin/sending-domain", "Sending Domain", "Whether purchase orders can be emailed."],
  ["/settings/data-export", "Data Export", "Download your organization's data."],
  ["/settings/ai-assistants", "AI Assistants", "Who may connect an assistant."],
] as const;

type Props = { path: string; description: string; navigate: (href: string) => void };

/** The body of a shell route with no screen of its own: never a heading over an empty page. */
export default function Unbuilt({ path, description, navigate }: Props) {
  if (path !== "/administration") return <p className="unbuilt">{description}</p>;
  return (
    <section aria-label="Administration screens" className="unbuilt">
      <ul>
        {ADMINISTRATION.map(([href, label, detail]) => (
          <li key={href}>
            <a href={href} onClick={(event) => { event.preventDefault(); navigate(href); }}>{label}</a>
            <span>{detail}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}
