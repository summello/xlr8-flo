# Incidents and the public status page

The status page is `/status` on the app's own origin. It needs no sign-in. Its live line is one
`GET /api/healthz` per page load or press of `Check again`: it shows that the application answers,
not that the database works. Never change it to `/api/readyz` or make it poll; both wake Neon.

`ponytail:` the page shares Cloudflare's fate with the app, so a Cloudflare outage takes both down.
Move it to an externally hosted page at graduation.

## Add or close an incident

1. Edit `apps/web/src/features/status/incidents.json` (newest or not, order does not matter):

   ```json
   [
     {
       "id": "2026-12-20-sign-in",
       "title": "Sign-in errors",
       "status": "investigating",
       "started_at": "2026-12-20T08:00:00Z",
       "affects_customer_data": false,
       "confirmed_at": null,
       "notified_at": null,
       "updates": [{ "at": "2026-12-20T08:10:00Z", "text": "We are looking into it." }]
     }
   ]
   ```

   `status` is `investigating`, `identified`, `monitoring` or `resolved`. Times are ISO 8601 UTC
   ending in `Z`. To close it, set `resolved` and add a final update. A resolved incident leaves the
   page 90 days after its last update.

2. `npm run test` in `apps/web` checks the file's shape.
3. Open a pull request to `main`, merge it, and let the deploy run.

The whole file ships in the public browser bundle, including the fields the page does not show.
Never put a customer's name, personal data or internal detail in it.

## A security incident: the 72-hour clock

The operator confirms an incident. Confirming means setting `affects_customer_data: true` and
`confirmed_at`. **The clock starts at `confirmed_at`.** Email the organization administrators within
72 hours: what we know, what we are doing, and that we will follow up. Then set `notified_at`.
A resolved incident that affects customer data cannot be published without `notified_at`.

Legal duties to authorities may be shorter than this promise. In India, CERT-In directions expect a
report within **6 hours**. The operator confirms which duties apply with counsel; do this first, not
after the customer email.

## Who to email

Organization administrators, listed per tenant. Run these read-only in the Neon SQL editor. Row level
security hides tenant rows until `app.org_id` is set, so run the second block once per affected
organization.

```sql
SELECT org_id, code, display_name FROM organization_code ORDER BY code;
```

```sql
BEGIN READ ONLY;
SET LOCAL app.org_id = '<org_id from the list above>';
SELECT i.email
  FROM user_role ur
  JOIN role r ON r.org_id = ur.org_id AND r.id = ur.role_id
  JOIN identity i ON i.id = ur.user_id
 WHERE ur.org_id = current_setting('app.org_id')::uuid
   AND r.code = 'organization-administrator'
   AND ur.scope_type = 'org'
   AND i.status = 'active'
   AND (ur.effective_from IS NULL OR ur.effective_from <= now())
 ORDER BY i.email;
ROLLBACK;
```

Send from the operator's own mailbox, one message per organization (or use Bcc), so no
administrator sees another tenant's addresses.
