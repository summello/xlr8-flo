# Page: Graduation Dashboard (E20-S06)

**Status:** boards drawn for approval (DECISIONS 310 to 313); no packet yet; open questions Q3 to Q5 in DECISIONS 6q block the packet. **Story:** E20-S06, after E19-S06 and E18-S03. **Requirements:** OPS-002, TEN-003, A11Y-004, A11Y-009, UX-004.
**Boards:** `design-system/canvas-2/project/Graduation.dc.html`, wrappers `Grad*.dc.html` (second canvas, page Organization and Administration).

## Content
Three summary cards (paying customers of 10, monthly active users of 200, triggers needing action), then one table of the nine section 7 triggers: trigger, now, limit, share used (bar plus percent), status (icon plus word), owner, agreed action and cost. Section 7 of `docs/claude-plan.md` is the source for limits, actions and costs; the table never invents one.

## Rules
- Operator only. Never in a tenant's navigation; a tenant user gets 404.
- Status words and steps: Within limit, Watch (60), Warning (80), Act now (90), Trigger met (100). Icon and word, never colour alone. `Not measured` is not zero.
- The table is the accessible data table for the bars; the bars are `aria-hidden`.
- One summary at the top when anything is at Warning or worse; danger tone once a trigger is met.
- Loading, error (`Graduation figures could not be loaded. Nothing was changed. Try again.`; before the first figures, `This page could not be loaded. …` under a neutral heading, `Loading` or `Page Not Loaded`, because nobody has been told yet that the address exists), partial (some figures not measured), 375 (rows stack, every cell labelled), dark.

## Open
Q3 (where the operator console lives), Q4 (the 150 h compute limit against the free plan's real quota), Q5 (CI minutes cannot be measured in-app). See DECISIONS 6q.
