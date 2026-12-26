# Performance baseline at reference load (E19-S08)

Requirements: PERF-001, PERF-002, PERF-003, PERF-006, OPS-006. Figures from one full-scale run on a
developer laptop. **A laptop is not the 1 GiB Cloud Run + Neon free tier**; read these as a relative
baseline and a list of misses, not as the production answer.

## Run

| | |
|---|---|
| Date | 16 Dec 2026 |
| Commit | `95696a33` plus the review-round fixes of this story (perf harness only; no runtime code changed) |
| Host | Apple M2, 8 cores, 16 GB, macOS 27.2, Python 3.14, one uvicorn worker |
| Load on the host | **load average 7 to 9** from other agent sessions during the whole run (not an idle machine) |
| Postgres | 17.11 in a local container, shared with other work; the role is a superuser, so RLS is bypassed (production uses a restricted role) |
| Object store | SeaweedFS (S3) in a local container, used by the import and the export |

## Volumes (PERF-006, closed by `docs/claude-plan.md` 2.3)

10 organizations, one holding half of every volume; 200 MAU and 40 concurrent users (40 organization
administrators of the large organization, TOTP enrolled). Whole installation: 5,000 projects,
150,000 ledger entries, 6,000 requisitions, 3,000 RFQs (with bid, award), 4,000 purchase orders,
20,000 attachment rows (6 GB as metadata, no objects), 1,000 vendors, grid page 50. Peak load is 40
concurrent users with 1 s think time (about 40 requests/s), the largest report is the 50,000-row
export cap, and the volumes are the 12-month target, so there is no separate growth rate. Balances
were computed from the ledger and checked equal.

**Summaries.** The seed leaves every reporting summary current, but `prepare()` then submits
requisitions, which writes reservations and marks the summaries stale. The harness therefore calls
`refresh_org` for the large organization after `prepare()` and refuses to measure unless
`summary_status` is `current` (PERF-003 applies to current summaries). The 5 % writes of the measured
run make them stale again while it runs; the dashboard figures are for a run that started current.

Mix: 100 warm-up requests discarded (their errors still count), then 2,000 measured: 60 % detail
GETs, 25 % grids and search, 10 % dashboard, 5 % writes (50 requisition submits and 50 approval
decisions, each on its own pre-made draft or open task). The dashboard calls are the ones the
`/reporting` screen makes: KPI definitions, KPI value, time series, breakdown, drill and dimensions.
Server time as seen by the local client.

## Result: all three budgets MISSED

2,000 requests, 0 request errors, 595 s wall. The server delivered 3.4 requests/s against 40 offered,
so the queue was saturated and the figures below include queueing. The statement counts in the
next table are the cleaner view of each endpoint's own cost.

| group | n | p50 | p95 | max | budget (p95) | verdict |
|---|---|---|---|---|---|---|
| ordinary (detail GETs, submit, decision) | 1300 | 10336 ms | 15675 ms | 25594 ms | 500 ms (PERF-001) | FAIL |
| grid and search | 500 | 10011 ms | 17931 ms | 22265 ms | 2000 ms (PERF-002) | FAIL |
| dashboard | 200 | 9003 ms | 14486 ms | 21762 ms | 3000 ms (PERF-003) | FAIL |

| endpoint | group | n | p50 | p95 | max | statements per request | database time per request |
|---|---|---|---|---|---|---|---|
| GET project | ordinary | 240 | 11942 ms | 15113 ms | 22217 ms | 75 | 42 ms |
| GET project balance | ordinary | 240 | 9910 ms | 14455 ms | 21787 ms | 52 | 12 ms |
| GET requisition | ordinary | 240 | 11379 ms | 15557 ms | 21995 ms | 66 | 13 ms |
| GET purchase order | ordinary | 240 | 10243 ms | 14529 ms | 15675 ms | 74 | 19 ms |
| GET vendor | ordinary | 240 | 8781 ms | 12887 ms | 21781 ms | 54 | 38 ms |
| POST requisition submit | ordinary | 50 | 15009 ms | 22757 ms | 25594 ms | not traced | not traced |
| POST approval decision | ordinary | 50 | 14423 ms | 19816 ms | 21997 ms | not traced | not traced |
| GET projects | grid | 84 | 10011 ms | 17889 ms | 18980 ms | 522 | 126 ms |
| GET requisitions | grid | 84 | 10166 ms | 17733 ms | 21855 ms | 519 | 151 ms |
| GET purchase orders | grid | 83 | 8899 ms | 10736 ms | 13251 ms | 23 | 36 ms |
| GET vendors | grid | 83 | 9766 ms | 15537 ms | 21719 ms | 320 | 46 ms |
| GET project ledger | grid | 83 | 8842 ms | 13354 ms | 21786 ms | 52 | 13 ms |
| GET search | grid | 83 | 14804 ms | 20073 ms | 22265 ms | 63 | 105 ms |
| GET kpi definitions | dashboard | 34 | 4345 ms | 12067 ms | 13565 ms | 12 | 24 ms |
| GET kpi value | dashboard | 34 | 9003 ms | 14475 ms | 14837 ms | 28 | 33 ms |
| GET time series | dashboard | 33 | 12913 ms | 17045 ms | 20110 ms | 34 | 566 ms |
| GET breakdown | dashboard | 33 | 10488 ms | 19398 ms | 21762 ms | 26 | 105 ms |
| GET drill | dashboard | 33 | 9391 ms | 14287 ms | 14581 ms | 21 | 64 ms |
| GET dimensions | dashboard | 33 | 8679 ms | 10414 ms | 13453 ms | 17 | 9 ms |

The last two columns come from a separate single-user pass over each endpoint on the same host
(`log_min_duration_statement = 0` on the perf database, one warm request then one logged request;
statements are counted from the Postgres log, database time is the sum of their durations). They show
that the database is not the cost of any endpoint but `GET time series`.

## Background jobs (PERF-006), excluded from the percentiles

| job | result |
|---|---|
| import, 10,000 rows of the `projects` template | **5,635 s (94 min)**, upload to `committed` |
| background project-report export (xlsx, fiscal year, 50,000-row cap not reached on this data) | **26.1 s** (other runs on the same host: 4.9 s, 14.5 s and 83.9 s; host load dominates) |

Both figures come from a second run on the same seed with a 100-request mix (the jobs do not depend on
it), started after the full-scale run above, whose import poll hit a client read timeout that the
harness has since removed.

The import validates in slices of 500 rows, but the harness commits in `atomic` mode, and an atomic
commit is **not** sliced: all rows are applied in one job, one transaction and one
`POST /internal/jobs/tick` request, holding the template's advisory lock throughout
(`modules/imports/jobs.py`, `ImportWorker.commit`). The harness drives the ticks itself, so there is no
queue delay in these figures.

## Cold start (OPS-006), reported apart from PERF-001

Process start of `python -m flo.api.health` (no container runtime image was built; the production
image runs the same entry point) to the first 200 on `/healthz` with the origin-secret header,
5 runs: **median 16.6 s, max 18.1 s** on this loaded laptop (11.9 s to 28.5 s medians across runs). The live Cloud Run figure is an operator step: run the command below against the
deployed service after scaling it to zero, and record the result here. Run nothing against production
from a worktree.

```sh
curl -s -o /dev/null -w 'cold start total %{time_total}s (http %{http_code})\n' \
  -H "X-FLO-Origin-Secret: $ORIGIN_SECRET" "$SERVICE_URL/healthz"
```

`ORIGIN_SECRET` and `SERVICE_URL` are the operator's own values; the Worker route is not used because
a cold start is a property of the Cloud Run service itself.

## Misses: what and why, and the proposed fix (nothing is fixed here)

Confirmed by the statement counts above, not assumed: **every detail, grid and search endpoint except
`GET purchase orders` and `GET project ledger` issues 17 to 522 statements for one response, about
60 % of them `SAVEPOINT`, `RELEASE`, `SET LOCAL app.org_id`, `BEGIN` and `COMMIT`, while the whole
request spends 9 to 151 ms in the database.** The cost is round trips and per-row tenant
transactions, not a plan. Endpoints that share this cause (all confirmed by their own log, 12 to
522 statements and at most 151 ms of database time): GET project (75 statements), GET requisition
(66), GET purchase order (74), GET vendor (54), GET vendors (320), GET projects (522), GET
requisitions (519), GET search (63), GET kpi definitions, kpi value, breakdown, drill and
dimensions (12 to 28). The proposed fix is the same for all of them: open one tenant transaction per
request and resolve per-row lookups (master codes, names) for the page in one query. Statement
by statement, `EXPLAIN (ANALYZE, BUFFERS)` of the slowest statement of the slowest endpoints follows.
Literals replace the bind parameters, so a plan can differ slightly from the one the application
gets; row counts and buffers are the point.

1. **GET /api/v1/projects (522 statements, 126 ms in the database, group p95 17.9 s).** The slowest
   statement is the page query, 26 ms in the log, 33 ms under `EXPLAIN`:

   ```
   Limit  (actual time=32.856..33.118 rows=51 loops=1)   Buffers: shared hit=231
     -> Sort  Sort Key: p.number, p.id  Sort Method: top-N heapsort  Memory: 38kB
        -> Hash Left Join (project_balance b)  (actual time=7.033..27.278 rows=2602)
             -> Hash Left Join (org_unit u)  (actual time=0.140..16.039 rows=2602)
                  -> Seq Scan on project p  (actual time=0.080..12.958 rows=2602)
                       Filter: ((status <> 'deleted') AND (org_id = ...) AND ((number ~~* '%') OR (name ~~* '%')))
                       Rows Removed by Filter: 2502   Buffers: shared hit=139
             -> Seq Scan on project_balance b  (actual time=0.021..5.522 rows=2602)  Buffers: shared hit=85
   Execution Time: ~33 ms
   ```

   The empty search term `%` makes the `ILIKE` filter match everything, so the planner sorts all
   2,602 rows of the organization to return 51. **Fix:** skip the search predicate when the term is
   empty, and keyset-paginate on `(number, id)` so the sort reads 51 rows from the index. The other 521
   statements are the round-trip cost above (about 0.2 ms each).
2. **GET /api/v1/requisitions (519 statements, 151 ms, p95 17.7 s).** Slowest statement, the page query,
   43 ms in the log, 56.6 ms under `EXPLAIN`:

   ```
   Limit (actual time=56.267..56.290 rows=51)   Buffers: shared hit=9691 read=54
     -> Sort  Sort Key: r.number, r.id  Sort Method: top-N heapsort
        -> Hash Join (identity i)  (actual time=15.008..51.042 rows=3205)
             -> Nested Loop Left Join  (actual time=14.836..47.614 rows=3205)
                  -> Nested Loop  (actual time=13.512..24.417 rows=3205)
                       -> Bitmap Heap Scan on requisition r  (actual time=13.495..23.175 rows=3205)
                            Filter: ((status <> 'deleted') AND ((number ~~* '%') OR (title ~~* '%%')))
                  -> Index Scan using project_pkey on project p  (actual time=0.006..0.006 rows=1 loops=3205)
                       Buffers: shared hit=9592 read=23
   Execution Time: 56.6 ms
   ```

   Same cause as projects: all 3,205 requisitions are joined and sorted for a 51-row page, and the
   project index is probed 3,205 times (9,615 buffers). **Fix:** the same empty-term and keyset change,
   and join `project` after the `LIMIT`. GET vendors (320 statements) is the same per-row pattern with
   a 6 ms slowest statement, so the first fix there is the round trips.
3. **GET project, GET purchase order, GET vendor, GET requisition (54 to 75 statements, 13 to 42 ms).**
   No statement is slower than 20 ms; these are the round-trip cost only, and they share the proposed
   fix with the grids. Confirmed from their logs above, not by a plan.
4. **GET /api/v1/reporting/time-series (34 statements, 566 ms, the one database-bound endpoint).** The
   slowest statement is 322 ms in the log, 436 ms under `EXPLAIN`:

   ```
   InitPlan 1: Aggregate -> Index Only Scan on ledger_entry   (actual time=2.315..33.679 rows=75613)
   InitPlan 2: Aggregate -> Sort -> Hash Join (project p, project root)  (rows=2602)
   Finalize GroupAggregate  Group Key: w.n, d.currency  (actual time=593.234..593.442 rows=2)
     -> Partial HashAggregate (loops=2)
        -> Nested Loop  (actual time=24.974..332.020 rows=37623 loops=2)
             Join Filter: ((w.starts_on IS NULL) OR (d.effective_date >= w.starts_on)) AND (d.effective_date <= w.ends_on)
             Rows Removed by Join Filter: 413853
             -> Parallel Seq Scan on reporting_ledger_day d  (rows=37623 loops=2)  Buffers: shared hit=3008
             -> Function Scan on w  (rows=12 loops=75246)
   Execution Time: 436 ms
   ```

   Every `reporting_ledger_day` row (75,246) is range-joined to each of the 12 month buckets, 900,000
   filter evaluations, and a `count(*)` over 75,613 `ledger_entry` rows runs on every request to detect
   staleness. **Fix:** bucket the day rows with `date_trunc` (or a `generate_series` lateral on the
   bucket) so each day row is read once, and compare a watermark (the highest `ledger_entry` id the
   summary has seen) instead of counting.
5. **GET /api/v1/reporting/breakdown (26 statements, 105 ms, slowest 49 ms) and GET drill (21
   statements, slowest 29 ms).** Breakdown sorts 2,602 rows to produce 6 groups (`Sort ... Memory:
   380kB`, 46 ms of its 52 ms) and reads `project` three times; drill is a recursive tree over the same
   2,602 projects. **Fix:** aggregate before joining tags in breakdown; both fit inside the budget once
   the round trips of item 1 are gone, so they are not the first thing to change. GET search's slowest
   statement is a sequential scan of 6,202 requisitions for the `ILIKE` (34 ms, `Rows Removed by
   Filter: 6202`); a `pg_trgm` index would serve it, which is a migration and so a later story.
6. **One worker saturates.** With 40 concurrent users the single uvicorn worker served 3.4 req/s, so
   p95 is queueing. Cloud Run `concurrency` and CPU allocation need a deliberate setting; measure
   again once item 1 is fixed, then decide.
7. **Import: 10,000 rows take 94 minutes, and the atomic commit is one request of about an hour.** The
   watched commit ran at about 100 to 150 rows a minute. One transaction open that long blocks other
   imports of the same template, holds back vacuum, and cannot finish inside the 50 s budget the job
   tick is designed for (`JobRunner.run`) or a Cloud Run request timeout, so **at this size an atomic
   import is expected not to complete in production** (not tested there). The import's statements were
   not traced, so where the per-row time goes is not established. **Fix:** a story of its own: trace one
   slice, batch the inserts, and either cap the rows an atomic commit accepts or stage the rows in
   slices and publish them in one short transaction.

These are recorded as `notes.followup` on the story; none is fixed in this story.

## Rerun (three commands, from `apps/api`, against a local, empty database)

```sh
export DATABASE_URL=postgresql://flo:flo-local@localhost:5432/flo_perf MFA_ENCRYPTION_KEY="$(python3 -c 'import base64,secrets;print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())')"
uv run python -m flo.kernel.migrate && uv run python -m perf.seed --scale 1.0
uv run python -m perf.measure --json /tmp/perf.json
```

`perf.measure` exits non-zero if any request errors, if the import or the export fails, or if a
warm-up request errors, and marks a group FAIL when its p95 is over budget (exactly at budget
passes). `--users`, `--requests`, `--think`, `--cold-runs`, `--import-rows` and `--skip-jobs`
shorten a run. Since E30-S13 the timed API runs as the restricted role `flo_test_api` (row-level
security applies, as in production), so its figures are not comparable with the table above. Seeding
takes about three minutes; the measured run about ten, plus cold starts and, at 10,000 rows, up to
two hours for the import. Start `flo up` first to include the import and the export (timed once
each, excluded from the percentiles); the object store settings are the ones `flo up` prints. The seed refuses any database whose host (including a `?host=` or `?hostaddr=`
override) is not `localhost`, `127.0.0.1`, `::1` or the compose service.
