/** The languages and regions offered on the preferences screen (E24-S02 P3). Extending it is a one-line change. */
export const LOCALES = [
  "en-US", "en-GB", "en-IN", "en-AU", "en-CA", "de-DE", "fr-FR", "es-ES", "it-IT", "nl-NL", "pt-BR", "ja-JP",
] as const;

/** "English (India) — en-IN", named in the interface language, never the stored locale. */
export function localeLabel(tag: string, displayLocale = "en"): string {
  let name: string | undefined;
  try {
    name = new Intl.DisplayNames([displayLocale], { type: "language" }).of(tag);
  } catch { /* an unknown tag shows as itself */ }
  return name && name !== tag ? `${name} — ${tag}` : tag;
}
