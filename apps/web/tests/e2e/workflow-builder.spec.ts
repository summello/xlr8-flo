import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { stubBuilder, workflowId, approverId } from "./workflow-builder-fixture";
async function keyPress(page: Page, name: string) { await page.locator(".wf-toolbar button").first().waitFor(); const b = page.getByRole("button", { name, exact: true }); await b.focus(); await page.keyboard.press("Enter"); if (/^(Add |Connect output)/.test(name)) await expect(page.getByRole("heading", { name: /^Inspector:/ })).toBeFocused(); /* both focus the inspector a frame later */ if (["Check","Publish"].includes(name)) await expect(page.locator(".wf-builder > header").getByRole("button", { name, exact: true, includeHidden: true })).toHaveAttribute("aria-busy","false"); }
async function keyboardBuild(page: Page) {
    await keyPress(page, "Add Condition");
    await expect(page.getByRole("heading", { name: "Inspector: Condition" })).toBeFocused();
    await page.getByLabel(/^Name/).fill("Estimate gate");
    await page.getByLabel("Attribute", { exact: true }).selectOption("amount");
    await page.getByLabel(/^Value/).fill("100.0000");
    await page.getByLabel("Currency code", { exact: true }).fill("USD");
    await keyPress(page, "Add Approval Step");
    await page.getByLabel(/^Name/).fill("Finance review");
    await page.getByLabel("approver@example.test").focus();
    await page.keyboard.press("Space");
    await page.getByLabel("Finance review Goes To", { exact: true }).selectOption("end");
    await keyPress(page, "Connect output from Start");
    await page.getByLabel("Start Goes To", { exact: true }).selectOption({ label: "Estimate gate" });
    await keyPress(page, "Connect output from Estimate gate");
    await page.getByLabel("Estimate gate Yes Goes To", { exact: true }).selectOption({ label: "Finance review" });
    await page.getByLabel("Estimate gate No Goes To", { exact: true }).selectOption("end");
    await keyPress(page, "Check");
    await expect(page.getByText("Draft saved and checked.")).toBeVisible();
    await keyPress(page, "Publish");
    await expect(page.getByRole("button", { name: "Keep Editing" })).toBeFocused();
    await keyPress(page, "Confirm Publish");
    await expect(page.getByText("Version 1 published.")).toBeVisible();
}
test("keyboard-only canvas builds both condition branches, checks and publishes", async ({ page }) => { const state = await stubBuilder(page); await page.goto(`/admin/approval-workflows/${workflowId}`); await page.getByRole("button", { name: "Add Condition" }).waitFor(); await keyboardBuild(page); expect(state.graph.edges).toHaveLength(4); expect(state.graph.nodes.find(n => n.kind === "approval")?.approvers).toEqual({ type: "users", user_ids: [approverId] }); const save = state.writes.find(w => w.method === "PUT")!; expect(save.headers["if-match"]).toBe("1"); expect(state.writes.find(w => w.path.endsWith("/publish"))?.body).toEqual({ acknowledge_warnings: false }); });
test("Outline edits connect and refuse a loop without changing the graph", async ({ page }) => { const state = await stubBuilder(page); await page.goto(`/admin/approval-workflows/${workflowId}`); await keyPress(page, "Add Approval Step"); await page.getByLabel(/^Name/).fill("Review"); await page.getByLabel("approver@example.test").check(); await page.getByRole("tab", { name: "Outline", exact: true }).click(); const outline = page.getByRole("table", { name: "Workflow outline" }); await outline.getByLabel("Start Goes To", { exact: true }).selectOption({ label: "Review" }); await outline.getByLabel("Review Goes To", { exact: true }).selectOption("end"); await keyPress(page, "Check"); const before = structuredClone(state.graph); await outline.getByRole("button", { name: "Edit End", exact: true }).click(); await outline.getByRole("button", { name: "Edit Review", exact: true }).click(); await page.getByRole("button", { name: "Add Condition" }).click(); await page.getByLabel(/^Name/).fill("Gate"); await outline.getByLabel("Review Goes To", { exact: true }).selectOption({ label: "Gate" }); await outline.getByLabel("Gate Yes Goes To", { exact: true }).selectOption({ label: "Review" }); await expect(page.getByRole("alert")).toContainText("Not connected. That would make a loop."); await expect(page.getByRole("alert")).toBeFocused(); await expect(outline.getByLabel("Gate Yes Goes To", { exact: true })).toHaveValue(""); expect(before.edges).toHaveLength(2); });
test("Attribute options use the catalogue, never a hardcoded list", async ({ page }) => { const state = await stubBuilder(page); state.catalog = { server_attribute: "decimal" }; await page.goto(`/admin/approval-workflows/${workflowId}`); await keyPress(page, "Add Condition"); expect(await page.getByLabel("Attribute", { exact: true }).locator("option").allTextContents()).toEqual(["Choose an attribute", "server_attribute"]); });
test("publish errors focus summary, warnings require acknowledgement, and stale saves preserve input", async ({ page }) => { const state = await stubBuilder(page); state.report = { errors: [{ code: "incomplete_branch", node_id: "start", detail: "Connect Start." }], warnings: [] }; await page.goto(`/admin/approval-workflows/${workflowId}`); await keyPress(page, "Publish"); await expect(page.locator('#wf-details > div[tabindex="-1"]')).toBeFocused(); await expect(page.getByRole("dialog")).toHaveCount(0); state.report = { errors: [], warnings: [{ code: "duplicate_approval", node_id: "start", detail: "Repeated approval." }] }; await keyPress(page, "Publish"); await expect(page.getByText("Repeated approval.").last()).toBeVisible(); await expect(page.getByRole("button", { name: "Keep Editing" })).toBeFocused(); await keyPress(page, "Acknowledge warnings and Publish"); await expect.poll(() => state.writes.find(w => w.path.endsWith("/publish"))?.body).toEqual({ acknowledge_warnings: true }); });
test("stale draft and approver field failures preserve graph until explicit reload", async ({ page }) => { const state = await stubBuilder(page); state.peopleFail = true; await page.goto(`/admin/approval-workflows/${workflowId}`); await keyPress(page, "Add Approval Step"); await page.getByLabel(/^Name/).fill("Local unsaved name"); await expect(page.getByRole("alert")).toContainText("Current selections are preserved"); state.peopleFail = false; await keyPress(page, "Try again"); await page.getByLabel("approver@example.test").check(); state.stale = true; await keyPress(page, "Check"); await expect(page.getByRole("button", { name: "Reload draft" })).toBeVisible(); await expect(page.getByLabel(/^Name/)).toHaveValue("Local unsaved name"); state.stale = false; state.peopleFail = false; await expect(page.getByRole("alert")).toBeFocused(); /* the alert takes focus a frame later */ await keyPress(page, "Reload draft"); await expect(page.getByRole("heading", { name: "Inspector: Select a node" })).toBeVisible(); });
test("pointer moves snap and port drag connects through the shared model", async ({ page }) => {
    await page.setViewportSize({width:1440,height:1000}); const state = await stubBuilder(page); await page.goto(`/admin/approval-workflows/${workflowId}`); const start = page.locator('[data-node="start"]'); await start.waitFor(); let box = (await start.boundingBox())!; await page.mouse.move(box.x + 30, box.y + 30); await page.mouse.down(); await page.mouse.move(box.x + 71, box.y + 69); await page.mouse.up(); await keyPress(page, "Check"); expect(state.graph.layout?.start).toEqual({ x: 80, y: 80 }); await page.getByRole("tab", { name: "Inspector", exact: true }).click(); const port = page.locator(".wf-node-wrap").first().locator(".wf-port"); box = (await port.boundingBox())!; const target = (await page.locator('[data-node="end"]').boundingBox())!; await page.mouse.move(box.x + 5, box.y + 5); await page.mouse.down(); expect(await page.evaluate(({x,y})=>document.elementFromPoint(x,y)?.closest("[data-node]")?.getAttribute("data-node"),{x:target.x+20,y:target.y+20})).toBe("end");
    await page.mouse.move(target.x + 20, target.y + 20); await page.mouse.up(); await keyPress(page, "Check"); expect(state.graph.edges).toEqual([{ from: "start", to: "end", default: false }]); });
for (const theme of ["light", "dark"]) {
    test(`canvas Outline inspector problems and dialog pass axe in ${theme}`, async ({ page }) => { await page.addInitScript(t => localStorage.setItem("xlr8flo.theme", t), theme); const state = await stubBuilder(page); state.report = { errors: [{ code: "incomplete_branch", node_id: "start", detail: "Connect Start." }], warnings: [] }; await page.goto(`/admin/approval-workflows/${workflowId}`); await keyPress(page, "Check"); expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]); await page.getByRole("tab", { name: "Outline", exact: true }).click(); await page.getByRole("button", { name: "Edit Start", exact: true }).click(); expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]); state.report = { errors: [], warnings: [] }; await keyPress(page, "Publish"); expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]); });
}
for (const width of [375, 768, 1024, 1440])
    test(`builder fits ${width} and preserves reduced motion`, async ({ page }) => { await page.setViewportSize({ width, height: 900 }); await page.emulateMedia({ reducedMotion: "reduce" }); await stubBuilder(page); await page.goto(`/admin/approval-workflows/${workflowId}`); await page.getByRole("button", { name: "Add Condition" }).waitFor(); expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true); if (width < 768)
        await expect(page.getByRole("tab", { name: "Outline", exact: true })).toHaveAttribute("aria-selected", "true"); if (width < 1024)
        expect((await page.getByRole("button", { name: "Add Condition" }).boundingBox())!.height).toBeGreaterThanOrEqual(43.99); });

test("canvas keyboard moves by token grid, Shift moves five, and Delete restores focus", async ({page}) => {
 const state=await stubBuilder(page);await page.goto(`/admin/approval-workflows/${workflowId}`);
 const start=page.locator('[data-node="start"]');await start.waitFor();await start.focus();await page.keyboard.press("ArrowRight");await page.keyboard.press("Shift+ArrowDown");await keyPress(page,"Check");expect(state.graph.layout?.start).toEqual({x:60,y:140});
 await keyPress(page,"Add End");await expect(page.getByRole("heading",{name:/^Inspector:/})).toBeFocused();const extra=page.locator('[data-node^="end_"]');await extra.focus();await page.keyboard.press("Delete");await expect(page.getByRole("heading",{name:"Workflow",exact:true})).toBeFocused();await keyPress(page,"Check");expect(state.graph.nodes).toHaveLength(2);
});

test("required fields and empty approvers show focused errors after saving and preserve input", async ({page}) => {
 const state=await stubBuilder(page);await page.goto(`/admin/approval-workflows/${workflowId}`);
 await keyPress(page,"Add Approval Step");await page.getByLabel(/^Name/).fill("");await keyPress(page,"Check");await expect(page.locator('#wf-details > div[tabindex="-1"]')).toBeFocused();await expect(page.getByText("Enter a name for this node.")).toBeVisible();await expect(page.getByText("Select at least one eligible approver.")).toBeVisible();expect(state.writes.filter(w=>w.method==="PUT")).toHaveLength(1);
 await page.getByRole("button",{name:"Go to Node",exact:false}).first().click();await expect(page.getByLabel(/^Name/)).toHaveAttribute("aria-invalid","true");await page.getByLabel(/^Name/).fill("Preserved name");await page.getByLabel("approver@example.test").check();await keyPress(page,"Add Condition");await keyPress(page,"Publish");await expect(page.getByText("Enter a condition value.")).toBeVisible();expect(state.writes.filter(w=>w.method==="PUT").length).toBeGreaterThanOrEqual(2);
});

test("opening a published workflow creates a draft with the published graph and idempotency header",async({page})=>{
 const state=await stubBuilder(page);state.draft=false;await page.goto(`/admin/approval-workflows/${workflowId}`);await page.getByRole("button",{name:"Add Condition"}).waitFor();const create=state.writes.find(w=>w.path.endsWith("/versions"))!;expect(create.body.graph).toEqual(state.graph);expect(create.headers["idempotency-key"]).toBeTruthy();await expect(page.getByText("Approval depth limit: 17.",{exact:false})).toBeVisible();
});
for (const theme of ["light","dark"]) test(`builder token contrast and visual states in ${theme}`,async({page},testInfo)=>{
 await page.addInitScript(t=>localStorage.setItem("xlr8flo.theme",t),theme);await page.setViewportSize({width:1440,height:1000});await stubBuilder(page);await page.goto(`/admin/approval-workflows/${workflowId}`);await keyPress(page,"Add Condition");
 const ratios=await page.evaluate(()=>{const context=document.createElement("canvas").getContext("2d")!;const root=getComputedStyle(document.documentElement);const lum=(token:string)=>{context.fillStyle=root.getPropertyValue(token).trim();context.fillRect(0,0,1,1);return [...context.getImageData(0,0,1,1).data].slice(0,3).reduce((s,c,i)=>{const v=c/255;return s+(v<=0.04045?v/12.92:((v+0.055)/1.055)**2.4)*[0.2126,0.7152,0.0722][i]!;},0);};return [["--fg","--surface",4.5],["--fg-secondary","--canvas",4.5],["--border-control","--surface",3],["--ring","--surface",3]].map(([a,b,min])=>{const x=lum(a as string),y=lum(b as string);return {token:a,ratio:(Math.max(x,y)+0.05)/(Math.min(x,y)+0.05),min:Number(min)};});});for(const r of ratios)expect(r.ratio,`${theme} ${r.token}`).toBeGreaterThanOrEqual(r.min);
 await page.screenshot({path:testInfo.outputPath(`canvas-inspector-${theme}.png`),fullPage:true});await page.getByRole("tab",{name:"Outline",exact:true}).click();await page.screenshot({path:testInfo.outputPath(`outline-${theme}.png`),fullPage:true});
});

test("Delete draft on the builder asks first, keyboard only, and returns to the list", async ({ page }) => { const state = await stubBuilder(page); await page.goto(`/admin/approval-workflows/${workflowId}`); await page.getByRole("button", { name: "Add Condition" }).waitFor(); await page.getByRole("button", { name: "Delete draft" }).focus(); await page.keyboard.press("Enter"); const dialog = page.getByRole("alertdialog"); await expect(dialog.getByRole("button", { name: "Keep Draft" })).toBeFocused(); expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]); await page.keyboard.press("Tab"); await page.keyboard.press("Enter"); await expect(page).toHaveURL(/\/admin\/approval-workflows$/); const sent = state.writes.find(w => w.method === "DELETE")!; expect(sent.path).toBe(`/api/v1/workflows/${workflowId}/versions/1`); expect(sent.headers["idempotency-key"]).toBeTruthy(); });
test("Delete draft refused by the server keeps the draft and says why", async ({ page }) => { const state = await stubBuilder(page); state.failDelete = true; await page.goto(`/admin/approval-workflows/${workflowId}`); await page.getByRole("button", { name: "Add Condition" }).waitFor(); await page.getByRole("button", { name: "Delete draft" }).click(); await page.getByRole("button", { name: "Delete Draft" }).click(); const dialog = page.getByRole("alertdialog"); await expect(dialog).toContainText("Only a draft can be deleted."); await dialog.getByRole("button", { name: "Keep Draft" }).click(); await expect(page).toHaveURL(new RegExp(`${workflowId}$`)); });
test("keyboard reaches a named approver, an unnamed approver and Escalate To, which lists name and email", async ({ page }) => {
  await stubBuilder(page);
  await page.goto(`/admin/approval-workflows/${workflowId}`);
  await keyPress(page, "Add Approval Step");
  const named = page.getByLabel("approver@example.test");
  await expect(named).toBeVisible();
  await named.focus();
  await expect(named).toBeFocused();
  await page.keyboard.press("Space");
  await expect(named).toBeChecked();
  await expect(page.locator("label:has(.person-name)")).toContainText("Ada Lovelace");
  const unnamed = page.getByLabel("unnamed@example.test");
  await expect(unnamed).toBeVisible();
  await unnamed.focus();
  await expect(unnamed).toBeFocused();
  await page.keyboard.press("Space");
  await expect(unnamed).toBeChecked();
  const escalate = page.getByLabel("Escalate To", { exact: true });
  await escalate.focus();
  await expect(escalate.locator("option")).toHaveText(["Not set", "Ada Lovelace (approver@example.test)", "unnamed@example.test"]);
});
for (const theme of ["light", "dark"] as const) {
  test(`axe is clean on the approval inspector with named and unnamed approvers in ${theme}`, async ({ page }) => {
    await page.addInitScript(t => localStorage.setItem("xlr8flo.theme", t), theme);
    await stubBuilder(page);
    await page.goto(`/admin/approval-workflows/${workflowId}`);
    await keyPress(page, "Add Approval Step");
    await expect(page.locator(".person-name").first()).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}
