import { WarningCircle } from "@phosphor-icons/react";
import { useId } from "react";

import ErrorReference from "../ui/ErrorReference";

export type SummaryError = {
  fieldId: string;
  label: string;
  message: string;
  /** Correlation id of the response that refused this field; absent for a check made in the browser. */
  reference?: string | null;
};

type ErrorSummaryProps = {
  errors: readonly SummaryError[];
  /** Correlation id of the failed request; by default the one its errors carry. Never another request's. */
  reference?: string | null;
};

export default function ErrorSummary({ errors, reference }: ErrorSummaryProps) {
  const titleId = `error-summary-${useId().replaceAll(":", "")}`;
  if (errors.length === 0) return null;
  const id = reference ?? errors.find((error) => error.reference)?.reference ?? null;

  const focusField = (fieldId: string) => {
    document.getElementById(fieldId)?.focus();
  };

  return (
    <section aria-labelledby={titleId} className="error-summary" role="alert">
      <h2 id={titleId}>
        <WarningCircle aria-hidden="true" weight="regular" />
        Review the fields below
      </h2>
      <p>Your entries were preserved. Correct each field, then submit again.</p>
      <ul>
        {errors.map((error) => (
          <li key={error.fieldId}>
            <a
              href={`#${error.fieldId}`}
              onClick={(event) => {
                event.preventDefault();
                focusField(error.fieldId);
              }}
            >
              {error.label}: {error.message}
            </a>
          </li>
        ))}
      </ul>
      <ErrorReference key={id} reference={id} />
    </section>
  );
}
