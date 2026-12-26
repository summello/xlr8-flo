# Page spec: AI assistants

**Story:** E30-S14 (E30-S15 adds no screen). **Read first:** `design-system/MASTER.md`, then `sign-in.md` (the authentication layout) and `tenant-status.md`. Everything here is built from components the app already has. No new colour, size, icon style or motion, and no boards (planner decision 54, 26 Dec 2026).

The words for the feature are **AI assistant** and **connection**. "MCP", "OAuth", "token" and "scope" never appear on a screen.

## 1. Connect an assistant (`/connect-assistant`)

Reached from the assistant, not from a menu. Authentication layout. A person who is signed out signs in first and comes back with the address intact.

| State | Heading | Content |
|---|---|---|
| Checking | `Checking the Request` | `role=status` |
| Ready | `Connect {client name}?` | The facts, then two buttons |
| Not verified | `We Could Not Verify This Assistant` | `Nothing was connected. Go back to the assistant and try again. If it happens again, do not use it with XLR8 FLO.` No link to the assistant. |
| Faulty request | `We Could Not Check This Request` | `Nothing was connected. The assistant sent a request we cannot use. Go back to it and try again.` Button `Go back to {redirect host}`; the page never goes there by itself. |
| Switched off | `AI Assistants Are Off` | `Your organization administrator can switch them on.` An administrator gets a link, `Open AI Assistants`. |
| Connecting | (as Ready) | The button says `Connecting`, disabled, `aria-busy` |

Facts, as the existing key and value list:

- **Assistant** `{client name}`
- **Website** `{client host}`
- **Organization** `{organization name}`
- **It can read** `Projects, budgets, requisitions, purchase orders and approvals that you can see`
- **It cannot** `Create, change or approve anything, or see bank and tax details`

Below them, one sentence: `Only connect an assistant you started connecting yourself. You can disconnect it in Your Preferences.`

When the redirect address is on another host than the client: `After you agree, you go to {redirect host}.` When it is a loopback address, the warning callout: `This assistant runs on your computer, so we cannot confirm who made it. Continue only if you just started this from an app you trust.`

Buttons: `Connect` (primary) and `Cancel`. Both return to the assistant. `Cancel` works at once. For `Connect`, a sign-in older than 15 minutes shows the callout of section 1a.

A person in several organizations sees `Not the right organization? Switch organization first.` with a link to the existing chooser. When another tab switched organization after this page named one, `Connect` connects nothing: the page shows the current organization and says `Nothing was connected. Your organization changed in another tab. Check the organization above, then connect.`

## 1a. An old sign-in

Shown in place of the action when the API answers `STEP_UP_REQUIRED`, here and in section 3. The app has no step that renews a sign-in in place for everybody, so there is one path: sign out, sign in, come back.

- The existing callout: `Sign in again to continue`. `This needs a sign-in from the last 15 minutes. Nothing has changed yet.`
- Button `Sign In Again`: `POST /api/v1/auth/logout`, then `/sign-in?return=` with this page's full address, as the app already does when a session ends. If signing out fails, the page stays and says so.
- On section 1, when Google sign-in is offered: `If you use Google, start again from your assistant after you sign in.` Google's sign-in ends on the home page and does not carry an address back; the sign-in is then recent, so the second try goes through.

## 2. Your Preferences: Connected Assistants

A card after the existing ones. It is absent while the product switch is off (`404`), and for a person who is not an administrator while the organization's switch is off. An administrator also gets the link `Manage AI Assistants`, which opens section 3; with the switch off, the card holds only that link.

- One row for each: name, website, `Connected {date}`, `Last used {date and time}` or `Not used yet`, and `Disconnect`.
- `Disconnect` asks with the existing confirmation dialog: `Disconnect {name}?` `It can no longer read anything from XLR8 FLO.` Then a `role=status` line: `{name} disconnected.` Focus goes to the card's heading.
- Empty: `No assistants connected. Start from your AI assistant and enter this address:` followed by the address with the existing copy control.

## 3. AI Assistants (`/settings/ai-assistants`)

For organization administrators, reached from the card in section 2. Same page layout as Data Export, and the same refusal text for anybody else.

- **Switch.** The existing checkbox field: `Let people connect AI assistants`. Help: `People can connect their own assistant to read what they can already see here. It cannot change anything.` Both directions need a recent sign-in (section 1a). Turning it off also asks first: `Switch off AI assistants?` `{n} connections end now. People will have to connect again if you switch it back on.`
- **Connections.** The existing table: Person, Assistant, Website, Connected, Last Used, `Disconnect`. The existing list layout at the narrowest breakpoint (MASTER §5). Empty: `Nobody has connected an assistant.`

## 4. Errors

Every failure says what happened, that nothing was connected or changed, and what to do next (UX-005), with the error reference. A dropped connection keeps the page as it was and offers `Try again`.

## 5. Tests

The four states of section 1, both warnings, and `Cancel`; section 1a from both pages, with the full address in `return`, and a sign-out that fails; the untrusted name shown as text (a name holding markup and one of 300 characters); disconnect in both places with focus; the switch in both directions, for an administrator and for somebody else; keyboard-only; axe in both themes; MASTER §8's widths with no sideways scroll.
