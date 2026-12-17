import type { ReactNode } from "react";

import { useReadOnly } from "../../lib/read-only";

/** A write control: left out, never disabled, while the organization is suspended (TEN-007). */
export default function Writable({ children }: { children: ReactNode }) {
  return useReadOnly() ? null : <>{children}</>;
}
