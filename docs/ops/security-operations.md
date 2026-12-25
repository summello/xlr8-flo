# Security operations

Account-side browser and abuse protections (E19-S03). They live in Cloudflare and cannot be set or
checked from the repository. Set each one, then run its check against `https://xlr8flo.summello.com`.

## In the app

The API and the SPA (`apps/web/public/_headers`) send CSP, HSTS and the other browser headers. The API
also throttles per 60 s: imports 10, exports 10, attachment uploads 60 (each per person) and the email
webhook 600 (per client address). Over the limit: `429` with `Retry-After`, logged as
`request.throttled`. An upload over the limit is refused before its file is read. Each limit is per instance, so N instances allow N times as many; the edge rule
below is the total limit.

## Cloudflare settings

| Setting | Where | Value |
|---|---|---|
| Redirect HTTP | SSL/TLS, Edge Certificates, Always Use HTTPS | On (it also redirects `/api/*`) |
| TLS version | SSL/TLS, Edge Certificates, Minimum TLS Version | 1.2 |
| Origin mode | SSL/TLS, Overview | Full (strict) |
| Rate limiting | Security, WAF, Rate limiting rules (the free plan has one) | see below |

Rate limiting rule: URI path starts with `/api/`, counted per client IP, **300 requests per 10 s**,
action Block, duration 10 s. 300 is above the email webhook's average of 100 per 10 s, so the edge never
undercuts the app's limit.

## Checks

| Setting | Command | Expected |
|---|---|---|
| Always Use HTTPS | `curl -sI http://xlr8flo.summello.com/api/v1/me` | `301` with an `https://` `Location` |
| Minimum TLS 1.2 | `curl -sI --tls-max 1.1 https://xlr8flo.summello.com/` | the handshake fails |
| Full (strict) | `curl -s -o /dev/null -w '%{http_code}\n' https://xlr8flo.summello.com/api/v1/me` | `401`, not `525` or `526` |
| Rate limit | `curl -s -o /dev/null -w '%{http_code}\n' --parallel --parallel-max 50 "https://xlr8flo.summello.com/api/v1/me?n=[1-400]"` | `401`, then `429` once 300 have arrived within 10 s |

A local `curl` that cannot speak TLS 1.1 also fails the second check; read its error before passing it.
The `Full (strict)` check proves only that the certificate is accepted; confirm the mode on the page.
