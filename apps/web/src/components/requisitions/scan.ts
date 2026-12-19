import { CheckCircle, Prohibit, Spinner } from "@phosphor-icons/react";

// `why: null` is the one rule for a download link; the tone follows the status, never the word.
export const SCAN = {
  clean: { word: "Clean", Icon: CheckCircle, tone: "success", why: null },
  basic_checks_passed: { word: "Basic Checks Passed", Icon: CheckCircle, tone: "success", why: null },
  pending: { word: "Scanning", Icon: Spinner, tone: "info", why: "It is still being checked. You can open it once the check passes." },
  quarantined: { word: "Quarantined", Icon: Prohibit, tone: "danger", why: "It was quarantined by the scan and cannot be opened." },
  rejected: { word: "Quarantined", Icon: Prohibit, tone: "danger", why: "It was rejected by the scan and cannot be opened." },
} as const;
