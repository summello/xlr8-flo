# Monthly active users (TEN-003)

A *user* is an `identity`. A user is **active on day D in organization O** when a request authenticated with a session
whose `org_id = O` and whose `mfa_verified_at IS NOT NULL` (fully authenticated: the session of someone who still owes
an MFA step, or who has not chosen an organization, is not active anywhere). **MAU(O, t)** = distinct `identity_id`
active in O on any of the 30 UTC calendar days ending on `t`'s UTC date, inclusive (`day > today - 30`). **Total
MAU(t)** = distinct `identity_id` active in **any** organization in that window, so one person in two tenants counts
once in the total and once in each tenant. Day granularity is the unit (`ponytail:` a user active at 23:59 on day D-29
counts through day D).

- Recorded in `mau_day`, one row per organization, user and day, by `SessionStore.authenticate`.
- Read it (never exposed to tenants): `curl -H "X-FLO-Origin-Secret: $ORIGIN_SECRET" <api>/internal/metrics/mau`
- Excluded: MFA-pending sessions, sessions with no organization chosen, withdrawn tenants, jobs and webhooks.
- E18-S09's demo tenant is excluded once it exists (`organization_code.is_demo`).
