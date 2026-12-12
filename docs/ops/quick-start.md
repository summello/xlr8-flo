# Quick start

The onboarding tour (E17-S08) opens once, on your first signed-in page. It shows the steps below
that match what you can do in your organization. Press Esc or choose Skip tour to leave it at any
time. Take it again from the Account menu with Take the tour.

## Welcome to XLR8 FLO (`welcome`)

Everyone sees this. The sidebar follows a capital project's life: Foundation sets up your
organization, Plan holds projects and budgets, Demand holds requisitions and approvals, and Commit
holds vendors, sourcing, purchase orders and assets. Press Command K or Control K to move anywhere.

## Five words on every budget (`terms`)

Everyone sees this. The words are quoted from the in-app glossary (`apps/web/src/help/terms.ts`):

- **Allocated**: Budget assigned to this project from its funding source.
- **Reserved**: Money held for requisitions in progress that are not yet on an issued purchase order.
- **Commitment**: Money on issued purchase orders that has not yet been recorded as actual spend.
- **Actual**: Spend recorded against this project.
- **Available**: Allocated minus reserved, committed and actual: what can still be requested.

Select the Info icon beside a label on any screen for the same help.

## Ask for what you need (`request`)

For people who can create requisitions or project requests. Open Requisitions under Demand and
choose New requisition. Submitting a requisition for a project reserves its estimate against that
project's budget.

## Decide what waits for you (`approve`)

For approvers. Open Approvals under Demand. Your inbox lists every decision waiting for you.

## Start a project (`plan`)

For people who can create projects. Open Projects under Plan and choose Create project, or press C
anywhere outside a text field.

## Ask vendors to quote (`source`)

For people who can create RFQs. Open Sourcing under Commit and choose New RFQ to invite vendors to
quote on approved requisition lines.

## Turn awards into orders (`order`)

For people who can create purchase orders. Open Purchase orders under Commit and choose Create
purchase orders to draft orders from an approved award.

## Set up how work flows (`administer`)

For administrators. Approval workflows, vendor questionnaires and the purchase-order sending domain
are under Administration in Foundation.

## You are set (`finish`)

Everyone sees this. Take this tour again any time from the Account menu.

# For administrators: the onboarding tour

Which steps a person sees follows the permissions they hold, at any scope, in the organization they
are signed in to. The list is display only: it grants nothing, and every action stays behind its own
permission.

| Step | Shown when the person holds any of |
|---|---|
| `welcome`, `terms`, `finish` | everyone |
| `request` | `requisition.create`, `project_request.create` |
| `approve` | `requisition.approve`, `project.approve`, `purchase_order.approve`, `vendor.approve` |
| `plan` | `project.create` |
| `source` | `rfq.create` |
| `order` | `purchase_order.create` |
| `administer` | `organization.admin`, `workflow.manage` |

- The tour opens once per person, on the first signed-in page after this release, until it is
  finished or skipped, in any organization.
- Skip or finish is stored on the person (`identity.onboarding_tour`: `pending`, `dismissed` or
  `completed`) and audited as `identity.profile.set`.
- Replay from the Account menu never changes the stored value.
- There is no reset in Phase 1.
- If the save fails, the tour is offered again on the next load.

## Your preferences

Open Account menu, then Preferences, to choose your theme, language and region, and time zone, and which
notifications reach you in the app or by email. Security notices are always on.

## Error references and feedback

Every error message shows a Reference code with a Copy button; give it to support and they can find the request.
Open Account menu, then Send Feedback, to send a note with the page you are on and the last reference. Only the
page path is sent, never its search or filters. You can send 10 per hour.
