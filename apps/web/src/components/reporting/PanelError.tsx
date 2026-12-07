/** UX-005 panel failure. Focus moves to the panel before Retry unmounts the button, never to `body`. */
export default function PanelError({ message, retry }: { message: string; retry: () => void }) {
  return <div role="alert"><p>{message}</p><button type="button" onClick={e => { e.currentTarget.closest<HTMLElement>("[tabindex='-1']")?.focus(); retry(); }}>Retry</button></div>;
}
