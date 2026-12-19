import { expect, test } from "@playwright/test";
import { announce, focusOk, helpPlacement, noTitleOnlyNames, reducedMotionSame, reflow, targetSize } from "./helpers";

// E19-S09: each check the path specs rely on is shown to fail on a planted violation. A guard nobody has seen fail is not a guard.
const page0 = `<!doctype html><html lang="en"><body style="margin:0"><style>button,a{min-width:48px;min-height:48px;margin:8px}</style>
<header class="app-header" aria-label="Application header"><a href="#">x</a><nav>b</nav><button class="command-trigger">Search</button><button aria-label="Notifications">n</button></header>
<main style="padding:80px 16px"><button id="go" style="min-width:48px;min-height:48px">Go</button></main></body></html>`;

test("a sticky bar over the focused control fails the unobscured-focus check", async ({ page }) => {
  await page.setContent(page0);
  await page.locator("#go").focus();
  await focusOk(page, "clean page");
  await page.addStyleTag({ content: ".app-header { position: fixed; top: 60px; left: 0; right: 0; height: 120px; background: white; z-index: 9 }" });
  await expect(focusOk(page, "planted")).rejects.toThrow(/obscured/);
});

test("a 16x16 icon button fails the target-size check", async ({ page }) => {
  await page.setContent(page0);
  await targetSize(page, "clean page");
  await page.evaluate(() => document.querySelector("main")!.insertAdjacentHTML("beforeend", '<button aria-label="tiny" style="min-width:0;min-height:0;margin:0;width:16px;height:16px;padding:0"></button><button aria-label="tiny two" style="min-width:0;min-height:0;margin:0;width:16px;height:16px;padding:0"></button>'));
  await expect(targetSize(page, "planted")).rejects.toThrow(/target size/);
});

test("a name from title alone fails the title-only check", async ({ page }) => {
  await page.setContent(page0);
  await noTitleOnlyNames(page, "clean page");
  await page.evaluate(() => document.querySelector("main")!.insertAdjacentHTML("beforeend", '<button title="Delete" style="min-width:48px;min-height:48px"></button>'));
  await expect(noTitleOnlyNames(page, "planted")).rejects.toThrow(/title-only/);
});

test("a help entry that moves in the shell fails the placement check", async ({ page }) => {
  await page.setContent(page0);
  await helpPlacement(page, "clean page");
  await page.evaluate(() => { const header = document.querySelector(".app-header")!; header.prepend(header.querySelector(".command-trigger")!); });
  await expect(helpPlacement(page, "planted")).rejects.toThrow(/help entry/);
});

// Reflow, reduced motion and live regions: each planted on a small page whose clean version passes.
const screen = (css = "", extra = "") => `<!doctype html><html lang="en"><body style="margin:0"><style>button{min-width:44px;min-height:44px}${css}</style>
<main><h1>Screen</h1><button id="a">Alpha</button> <button id="b">Beta</button><p id="note" role="status"></p>${extra}</main></body></html>`;

test("focus dropped to the body fails the focus check", async ({ page }) => {
  await page.setContent(screen());
  await page.locator("#a").focus();
  await focusOk(page, "clean page");
  await page.evaluate(() => (document.activeElement as HTMLElement).blur());
  await expect(focusOk(page, "planted")).rejects.toThrow(/dropped to the page body/);
});

test("a control lost at 640px fails the reflow check", async ({ page }) => {
  await page.setContent(screen());
  await reflow(page);
  await page.setContent(screen("@media (max-width:700px){#b{display:none}}"));
  await expect(reflow(page)).rejects.toThrow(/lost at 640px/);
});

test("controls that overlap at 640px fail the reflow check", async ({ page }) => {
  await page.setContent(screen("@media (max-width:700px){#a,#b{position:absolute;top:100px;left:10px}}"));
  await expect(reflow(page)).rejects.toThrow(/overlapping at 640px/);
});

test("content clipped at a side edge at 640px fails the reflow check", async ({ page }) => {
  await page.setContent(screen("@media (max-width:700px){#b{position:relative;left:-300px}}"));
  await expect(reflow(page)).rejects.toThrow(/clipped at a side edge at 640px/);
});

test("content that differs under reduced motion fails the reduced-motion check", async ({ page }) => {
  for (const [name, css] of [["clean", ""], ["planted", "@media (prefers-reduced-motion:reduce){#b{display:none}}"]] as const)
    await page.route(`**/${name}.html`, r => r.fulfill({ contentType: "text/html", body: screen(css) }));
  await page.goto("/clean.html");
  await reducedMotionSame(page, page.locator("#a"));
  await page.goto("/planted.html");
  await expect(reducedMotionSame(page, page.locator("#a"))).rejects.toThrow(/differs at|order under reduced motion/);
});

test("announce needs the new completion message: unrelated changes, a copy already there, a wrong or missing message all fail", async ({ page }) => {
  const live = (extra = "") => screen("", `<p role="status" id="old">Saved.</p><p role="status" id="busy"></p>${extra}<script>a.onclick=()=>{note.textContent='Saved.'};b.onclick=()=>{busy.textContent='Loading…'};</script>`);
  await page.setContent(live());
  // The action adds a second "Saved.": heard.
  await announce(page, () => page.locator("#a").click(), "Saved.");
  // "Saved." was already announced elsewhere and only an unrelated region changes: not the completion message.
  await page.setContent(live());
  await expect(announce(page, () => page.locator("#b").click(), "Saved.")).rejects.toThrow(/newly announced/);
  // A wrong message, and no message required at all.
  await page.setContent(live());
  await expect(announce(page, () => page.locator("#a").click(), "Draft saved.")).rejects.toThrow(/newly announced/);
  await expect(announce(page, () => page.locator("#a").click(), undefined as never)).rejects.toThrow(/needs the completion message/);
});

test("text that overlaps a heading, other text or a control at 640px fails the reflow check", async ({ page }) => {
  const body = `<h2 id="sub">Subheading</h2><p id="para">Ordinary paragraph text that should never sit under another line.</p><button id="c">Gamma</button>`;
  await page.setContent(screen("", body));
  await reflow(page);
  for (const [name, css] of [
    ["a paragraph over a heading", "@media (max-width:700px){#para{position:relative;top:-2.2em}}"],
    ["a heading over the page title", "@media (max-width:700px){#sub{position:relative;top:-5em}}"],
    ["a paragraph over a control", "@media (max-width:700px){#para{position:absolute;top:0;left:0}#c{position:absolute;top:0;left:0}}"],
  ] as const) {
    await page.setContent(screen(css, body));
    await expect(reflow(page), name).rejects.toThrow(/overlapping at 640px/);
  }
});
