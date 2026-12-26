/** While it is not known whether an address exists for this person. */
export const NEUTRAL_TITLE = "XLR8 FLO";
export const NOT_FOUND_TITLE = "Page Not Found";

/** The one writer of `document.title`: a demo tenant's pages read `Demo · …` (DECISIONS 281). */
let remembered = "";
let demoTenant = false;

function write() {
  document.title = demoTenant ? `Demo · ${remembered}` : remembered;
}

export function setPageTitle(title: string) {
  remembered = title;
  write();
}

/** `/me` answers after the first title is set, so the current page is re-titled here. */
export function setDemoTitle(demo: boolean) {
  demoTenant = demo;
  write();
}
