import { useEffect, useRef } from "react";

/** The unknown-address screen. Outside the shell (`standalone`) no other heading names the page, so its own is the h1
 *  and takes the focus of whatever it replaced. */
export default function NotFound({ navigate, standalone = false }: { navigate: (href: string) => void; standalone?: boolean }) {
  const Heading = standalone ? "h1" : "h2";
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { if (standalone) heading.current?.focus(); }, [standalone]);
  return <section aria-labelledby="not-found-title" className="not-found">
    <Heading id="not-found-title" ref={heading} tabIndex={standalone ? -1 : undefined}>We could not find that page</Heading>
    <p>The address may be wrong or the page may have moved. Nothing was changed.</p>
    <p><a href="/" onClick={event => { event.preventDefault(); navigate("/"); }}>Go to Home</a></p>
  </section>;
}
