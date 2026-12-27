/** SUP-001: a minimal 404 with a reference; the boards for 403/404/500 are not drawn yet. */
export default function NotFound({ navigate }: { navigate: (href: string) => void }) {
  return <section aria-labelledby="not-found-title" className="not-found">
    <h2 id="not-found-title">We could not find that page</h2>
    <p>The address may be wrong or the page may have moved. Nothing was changed.</p>
    <p><a href="/" onClick={event => { event.preventDefault(); navigate("/"); }}>Go to Home</a></p>
  </section>;
}
