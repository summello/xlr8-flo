import { expect, test } from "@playwright/test";
import { focusOk, helpPlacement, noTitleOnlyNames, targetSize } from "./helpers";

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
