/** Trial arithmetic and wording (E30-S10 P3). The dates are the server's; only the calendar is the person's. */

const calendarDay = (at: Date, timeZone: string | null): number => {
  // en-CA formats as YYYY-MM-DD, which Date.parse reads as midnight UTC: a plain day number.
  const options: Intl.DateTimeFormatOptions = { year: "numeric", month: "2-digit", day: "2-digit" };
  let text: string;
  try {
    text = new Intl.DateTimeFormat("en-CA", { ...options, ...(timeZone ? { timeZone } : {}) }).format(at);
  } catch {
    text = new Intl.DateTimeFormat("en-CA", options).format(at); // a zone this browser does not know
  }
  return Date.parse(text) / 86_400_000;
};

/** Calendar days from `now` to the end date in the person's zone. 0 on the last day, and after it. */
export function daysLeft(endsAt: string, now: Date, timeZone: string | null): number {
  return Math.max(0, calendarDay(new Date(endsAt), timeZone) - calendarDay(now, timeZone));
}

/** Storage as the rest of the app shows it. */
export const megabytes = (bytes: number): number => Math.round(bytes / 1_048_576);
