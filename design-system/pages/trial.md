# Page spec: 30-day trial and Continue with Google

**Stories:** E30-S10 (screens), E30-S08 (Google sign-in), E30-S09 (the trial tenant). **Read first:** `design-system/MASTER.md`, then `sign-in.md`, `sign-up.md` and `tenant-status.md`. This page inherits all three; only the differences are here.

**Drawings:** the `Tr*` boards on Common Screens in `design-system/canvas-2/project/`. Layout and copy only: values come from MASTER and `tokens.css`. Decisions: `canvas/DECISIONS.md` 6s. Built from existing components; the one new thing is the Google button.

**Corrected 26 Dec 2026 against the shipped API** (E30-S08, E30-S09). Where a board differs, this page wins: the password and terms are on the emailed link, not the first form; the Google address is not shown; there is no "Confirm Your Identity" step.

Dates and names in the drawings are samples. Every date uses the person's own format and time zone.

## 1. Google button

- On `/sign-in` and `/sign-up`, above the form, with the divider `or use your work email` between them. `btn block`, 44px, our radius and focus ring. Label `Continue with Google`; while leaving, `Opening Google`, disabled, `aria-busy`.
- Absent, with its divider, when Google sign-in is off.
- The standard four-colour logo is bundled as inline SVG. Nothing is requested from Google until the button is pressed.

**Exception E-5 (registered): Google's branding rules fix the colours of this button and its logo.** They apply to nothing else.

| | Background | Border | Text |
|---|---|---|---|
| Light | `#FFFFFF` | `#747775` | `#1F1F1F` |
| Dark | `#131314` | `#8E918F` | `#E3E3E3` |

Logo: `#4285F4`, `#34A853`, `#FBBC05`, `#EA4335`. Hover underlines the label; the colours do not change.

## 2. Sign up and the company step

| Route | Board | Copy |
|---|---|---|
| `/sign-up` | `TrSignUp` | Subline `Free for 30 days, with 3 users, 10 projects and 100 MB of files.` The numbers come from the plan data. |
| `/sign-up/company` | `TrCompany`, `TrCompanyErrors` | `Name Your Company`, `Google confirmed your email. This is the last step.` Name and email as text; Company and the terms checkbox are the only controls. Button `Start 30-day trial`. Link `Not you? Use a different account`. |

Under the form on both: `After 30 days your organization becomes read-only for another 30. If you do not continue, we delete its data 90 days after the trial ends and email you first. Financial and audit records stay, with names removed.` (D-70, D-72; for the lawyer to confirm.)

**The email form asks for name, company and work email only.** The password and the terms checkbox are on the emailed link (section 3).

Opening `/sign-up/company` without a live Google attempt goes to `/sign-up`. After it succeeds the person goes to the existing two-step enrolment, then Home.

## 3. The emailed link (`/verify?token=…`)

| State | Board | Heading and way forward |
|---|---|---|
| Opened | none; `sign-in.md` form patterns | `Finish Setting Up`, `Choose a password to confirm your email.` Password (hint as `sign-up.md` section 2) and the terms checkbox; button `Confirm email`. The server checks the token only when the form is sent. Field errors stay on this form. |
| Checking | `TrLinkChecking` | `Confirming Your Email`; `role=status`, while the form is being sent |
| Confirmed | `TrLinkDone` | `Email Confirmed`; `Go to sign in`. No session is issued and no organization name is shown. |
| Unknown, used or expired | `TrLinkBad` | `This Link No Longer Works`; `Go to sign in`, `Sign up again`. One screen for all of them (AUTH-007). |
| Server unreachable | `TrLinkDown` | `Email Not Confirmed Yet`; `Try again` returns to the form with the same token; the password is asked for again |

Remove the token from the address bar as soon as it is read. It stays in memory only, so a reload shows `This Link No Longer Works`, whose text says the link in the email can be opened again.

## 4. When Google does not work out

A summary above the button, `role=alert`, focused. **Typed name, company and email survive the trip to Google** (`sessionStorage`, cleared when read); the password never does.

| Case | Board | Page | Title and text |
|---|---|---|---|
| Cancelled | `TrGCancelled` | sign up | `You left Google before finishing`. `Nothing was created. Continue with Google again, or use your work email below.` |
| Attempt older than 10 minutes, or already used | `TrGExpired` | sign up | `Your Google sign-in took too long`. `For your security it lasts 10 minutes. Nothing was created. Continue with Google to start again.` |
| Google unavailable | `TrGDown` | sign up | `We could not reach Google`. `Nothing was created. Try again in a few minutes, or use your work email below.` |
| Address Google cannot vouch for (E30-S08 P6) | `TrGAddress` | sign up | `We need to verify this email ourselves`. `Google could not confirm it for us. Nothing was created. Fill in the form and we will send you a link.` What was typed before leaving is filled in. |
| Address already has an account | `TrGRegistered` | sign in | `This email already has an account`. `You confirmed it with Google, but the account was made with a password. Sign in with the password once, then connect Google in Your Preferences.` |
| Trial already used | `TrGUsed` | sign in | `You have already had a trial`. `Nothing new was created. If that trial is still open, sign in to use it. To keep using XLR8 FLO after a trial, contact XLR8 FLO support.` |
| No account, from sign in (`no_account`) | none | sign in | `No account uses this Google address`. `Nothing was changed. Sign in with your work email, or ask your organization administrator for an invitation.` |
| The trial was made but the sign-in after it failed (`trial_ready`) | none | sign in | `Your trial is ready`. `Continue with Google to open it.` |
| Limit reached | `SignInSignupLimited` | either | As `sign-up.md` section 4 |

On sign in the server gives one answer, `failed`, for every other failure: `Google sign-in did not finish`. `Nothing was changed. Continue with Google again, or use your work email and password.` On sign up, `failed` shows the text for an attempt that took too long. The server sends no address back, so fields hold only what was typed. The registered and already-used messages appear **only after Google has proved the person controls the address**. The email path never shows them.

## 5. Status strip (extends `tenant-status.md`)

| State | Tone, icon | Title | Sentence |
|---|---|---|---|
| More than 14 days left | none | | No strip |
| 14 to 4 days | info, Clock | `Your Trial Ends in 14 Days` | `It ends on {date}. After that you can view and export for 30 days, but not change anything.` then the role ending |
| 3 days or fewer | warning, Warning | `Your Trial Ends in 3 Days`, `in 1 Day`, `Today` | same |
| Ended | warning, PauseCircle | `Trial Ended` | Administrator: `Your data is safe. View and export it until {date}. To continue, contact XLR8 FLO support.` Anyone else: `Your data is safe. You can view and export it until {date}, but not change anything. Ask your organization administrator.` |

Role ending: administrator `To continue, contact XLR8 FLO support.`; anyone else `Ask your organization administrator about continuing.`

- Boards `TrDays14`, `TrDays3`, `TrEnded`, `TrEndedMember`. Same rules as the other strips: no control, no dismiss, not a live region.
- Days left are calendar days in the person's time zone, from the server's end date. `Today` on the last day.
- **Ended replaces the suspended row** only when the trial ending caused the suspension; any other suspension shows the ordinary row. Blocked controls are absent as in `tenant-status.md`, with `the trial has ended` in place of `the organization is suspended`.
- After the 30 days: `Access Ended` (`TrOver`), naming the earliest deletion date. No data and no export.

## 6. First run (Home)

`TrHome`, `TrHomePart`, `TrHomeDone`. A `Getting Started` card above the dashboard, for the administrator of a trial: **Create a Project**, **Add a Vendor**, **Publish an Approval Workflow**, each with one line and a button to the existing page. `{n} of 3 done` in the card header. A finished step shows the success icon and `Done` instead of its button. When all three are done, one line replaces the card: `Setup is complete: you have a project, a vendor and an approval workflow.` It goes when the trial ends or converts. Ticks come from the existing list endpoints. If one cannot be read, that step keeps its button and shows no tick. The normal empty dashboard stays below.

## 7. Your Preferences

- **Your Trial** (`TrPreferences`), first card, trial tenants only, everyone: end date and days left, what is included, what happens afterwards, how to continue. Never says how much is used: no endpoint reports that.
- **Sign-In Methods**, when Google sign-in is on: password `Set` or `Not set`; Google `Connected` or `Not connected`; the address is not stored, so it is not shown. `Connect Google` (`TrConnect`), `Disconnect Google` (`TrBoth`). With no password the button is absent and a sentence says why and what to do (`TrPreferences`).
- Disconnecting asks for confirmation with the existing dialog, then the recent-sign-in check: an old sign-in shows `Sign in again to continue`, as `ai-assistants.md` section 1a.

**Confirm Your Identity** (`TrReauth`, `TrReauthWrong`) is **not built**: Google gives no way to prove who is at the keyboard (E30-S08 P7).

## 8. States and widths

375, 768, 1024 and 1440, both themes. No sideways scroll, 44px targets on phones. The strip wraps and never truncates.

## 9. Tests

`canvas-2/tests/trial.spec.mjs` holds the same checks for the drawings. The app needs: both sign-up paths to Home; every row of section 4 with input kept and the password empty; the strip at 15, 14, 4, 3, 1 and 0 days for both roles; an operator suspension of a trial shows the ordinary notice; disconnect absent without a password; no request to a Google host before the button is pressed; a planted Google colour outside the button fails.

## 10. Settled at the plan check (26 Dec 2026, binding for E30-S10)

- **"The trial has ended" on detail pages.** The sentence about a suspended organization is written into `routes/requisitions/detail.tsx`, `routes/purchase-orders/detail.tsx`, `routes/purchase-orders/changes.tsx`, `routes/sourcing/rfqs/detail.tsx` and `routes/sourcing/rfqs/$id.evaluation.tsx`. Those five, and `components/approvals/DecisionPanel.tsx` (added at review, 27 Dec 2026), may be changed for that sentence only, through one shared helper.
- **Sign-up switched off after the page loaded.** `404` from `POST /signup`, `/signup/resend` or `/signup/verify` shows the ordinary not-found page.
- **Fixed numbers.** `another 30` and `90 days` in the paragraph under the form are fixed text: the API sends only the trial's length and limits.
- **`has_password` must be cheap.** `GET /api/v1/auth/google` is public and runs on every sign-in page load, so it never computes a password hash. Building the provider no longer makes one (27 Dec 2026): only checking a password does.
