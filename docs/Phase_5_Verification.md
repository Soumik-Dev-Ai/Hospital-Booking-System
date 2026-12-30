# Phase 5 · Production hardening and scalability

**Scope — local, synthetic evidence only.** Keep hospital interfaces, production writes, external delivery and independent scheduling disabled. The changes address the [efficiency recheck](System_Efficiency_Recheck.md). Phase 4 remains an isolated rehearsal.

## Evidence from this workstation

The [test manifest](phase5/verification.json) records the tool versions, saved results and digests. Tests used the working tree based on `a5f7b29`. Nothing was deployed. The evidence spans several iterations. The final staff test used the new web startup setting. The booking runner deliberately bypasses web startup, staff authentication and middleware, so changes limited to those paths are tested separately.

| Check | Observed result |
|---|---|
| Backend | 361 passed. Two PostgreSQL cases skipped on SQLite. All 90 in the overlapping PostgreSQL suite passed, including both skipped cases. |
| Schema | Fresh upgrade, downgrade to 0004 and re-upgrade to 0006 passed on PostgreSQL 18.6. Both drift checks found no new operations. Four forced connection renewals completed the streaming enum test. |
| Release build | Four type checks, five shared tests and four static builds passed after clean lockfile installs. Ruff passed. The local Python environment had 120 compatible packages. |
| Browser | The exported portals passed sign-in, booking, live refresh, error and retry handling, admin saves and reload, keyboard paging through 126 visits, patient history, missing-worker alerts and rate limits. Patient initial reads stayed at six after adding 125 visits. Both outpatient desk modes passed. |
| [Signed-out layouts](phase5/layouts.json) | All 27 samples returned HTTP 200, one main landmark, zero horizontal overflow, zero unnamed buttons by the simple check and zero uncaught page errors. Decoded script sizes were 403,460–626,215 bytes. The admin entry measured 514,170 bytes compared with about 691 kB in the recheck. |
| Recovery | Wrong-key rejection, encrypted restore, interrupted worker, lease expiry, replay and downtime reconciliation passed. Restore through a verified write and confirmed booking took 3.17 seconds on a small fixture, excluding dump time. |

### Staff performance

The [default run](phase5/staff.json) returned 844 successful responses with zero unexpected rate limits. All 200 pages of each admin list produced 10,000 distinct rows, 50 per page. Links to the corresponding people were verified throughout. Signed-in requests used synthetic tokens, real middleware and a shared loopback source. The simulated clinic had one clinician and one service. PostgreSQL plans in the file describe the ordered key scans only. The first page of each took less than 2 ms. Full request timings also include authentication, detail queries and serialization.

| p95 in milliseconds | [Earlier run](phase5/before.json) | [Final default](phase5/staff.json) |
|---|---:|---:|
| Shared public requests, 216 samples | 476.73 | 74.53 |
| Admin, 8 stations | 2,464.22 | 174.67 |
| Admin, 16 stations | 216.33 | 242.30 |
| Directory, 200 pages in final run | — | 19.32 |
| Service records, 200 pages in final run | — | 34.52 |
| Visits, 200 pages in final run | — | 42.01 |

The earlier run sampled three pages per list. Its 16-station group followed the expensive initial reads. The [pool comparison](phase5/pool-comparison.json) repeats the expanded test twice each at four, eight and ten warm connections. Four and eight each exceeded 500 ms on at least one burst. All three runs with ten prepared connections stayed below that comparison point. First admission took 1.19–1.28 seconds including an intentionally unavailable optional test broker. This shifts work into startup. The connection ceiling stays at ten per process. A p95 from eight or sixteen requests is the slowest observed request. Host contention and cold connections affect the results.

### Booking and recovery under load

In [two accelerated runs](phase5/accelerated.json) of [the same workload](phase5/accelerated-repeat.json), each run made 3,081 requests with no unexpected errors. Each recorded 331 confirmed visits, 331 occupied slots and 331 matching simulated deliveries. There were no lost or extra writes, duplicate active slots or duplicate actions. All 150 closed visits stayed closed. The list held 481 unique visits. A separate eight-way attempt for one slot returned one confirmation and seven conflicts. Each profile ended with an empty sampled queue.

| Accelerated p95 in ms, higher of two runs | Peak | Double | Shift |
|---|---:|---:|---:|
| Overview | 166 | 286 | 72 |
| History | 132 | 251 | 60 |
| Search | 104 | 204 | 50 |
| Appointment list | 110 | 217 | 50 |
| Complete CSV export | 415 | 225 | 107 |
| Booking commit | 182 | 354 | 89 |
| Booking response | 200 | 371 | 103 |

The first accelerated peak export measured 861 ms before the narrower query. Peak exports later measured 415 and 411 ms. Host load varied across these trials. Each double-load profile sampled only three exports. The 500 ms read and 1,000 ms commit comparisons apply to these synthetic profiles. They do not establish service levels for a hospital.

### Release boundary

These measurements cover a local Windows host, in-process ASGI requests for load, and separate real-browser tests. They exclude production networking, hospital interfaces, actual delivery, facility-specific scheduling load, whole-host capacity, long-term broker reliability and clinical acceptance. The local Docker daemon was unavailable. The Redis-backed ARQ job in CI and Linux supervisor were configured but were not executed here. The local worker checks cover the drain, heartbeat, mocked supervisor notifications and interrupted-job replay. The configured web service alone does not run a continuous worker. Verify the target broker, pooler, supervisor, alert delivery, staffing, approved recovery objectives, accessibility with assistive technology, and the fallback outside the training database before considering clinical use. Next.js reported multiple lockfiles and npm reported deprecated transitive build tools. Review those warnings when updating the frontend toolchain.

## Staff worklists

The landing view covers seven clinic dates beginning today. This includes tomorrow's visits in the synthetic workflow. Use **One day** or **Today** for the current shift. **All open** includes past unresolved visits, independent of the date selector. **All dates** includes completed and cancelled visits. Each page contains at most 50 rows. Card counts refer to the current page. The independent exports remain complete.

Admin staff can select the service, browse patient directory pages, select a person for their history and clear the patient filter. The service tab pages by booking. Doctor oversight uses one selected clinic date. Doctor lists are scoped to the signed-in clinician. Live refreshes replace the current page. If rows change while paging, refresh before relying on counts. The compliance list is read-only. Update the underlying checklist through its supported workflow.

The response schema explicitly limits the available fields. A populated admin page uses one SQL statement for the total, ordered page keys, flags and linked patients. An empty page uses a second count to preserve the correct total. The admin route returns one page of visits, bookings or directory entries with the corresponding patients. It never joins a visit to a patient by page position. Admin catalogue reuse lasts up to 60 seconds and is invalidated on service, doctor or sync events. The clinician view reads the clinic clock, profile and one appointment page. Staff accounts have separate read budgets. Public doctors, services and clock each have a 120 per minute per source address budget. Slot searches and sign-ins retain separate limits. A short Retry-After can trigger one repeat GET. Writes are never automatically repeated by this helper. Budgets are local to each server process. Review the shared gateway configuration before scaling horizontally.

Public doctor and service requests arriving together share one in-flight query per application, event loop and database binding. When it finishes the server drops the result. The browser can reuse its private copy for up to 60 seconds. Authenticated worklists, patient details, and slot availability never use that shared query. CSV exports still record access before sending data and stream 100 rows per batch. The appointment query now selects only fields required by the ledger.

## Session availability

Staff access requires a staff role even for a reserved email. Production depends on shared Redis for token revocation. A failed check or an unconfirmed revocation returns HTTP 503. Restore the store and retry logout before assuming the token is revoked across replicas. Recovery of a failed logout is not automatic. A local denial still takes effect within the process. Verify shared revocation, persistence and failover on the target network before admitting users. Concurrent requests share an in-flight ping. A failed probe triggers 30 seconds of backoff. The 200 ms probe budget applies only in test and development. Production uses the configured connection and socket timeouts.

PostgreSQL keeps healthy sessions in the pool and checks liveness on checkout. Previously, the entire pool could age out after five minutes. Set DB_POOL_RECYCLE_SECONDS to a positive integer when a specific proxy or infrastructure policy requires a maximum age. Test the configured value over multiple connection renewals.

The production web startup and readiness endpoint check the database and Redis. An unavailable shared revocation store blocks production readiness. Startup also prepares up to ten connections in the existing pool of ten per web process. Set DB_WARM_CONNECTIONS between 0 and 10 to fit an approved connection budget. Include workers, migrations and every replica in capacity planning. The readiness endpoint does not prewarm the pool on every call. The synthetic scale test times preparation separately, starting with an empty pool and the optional test-mode Redis fallback. Production startup against a real broker needs separate verification.

## Database and maintenance

1. Use the locked Python dependencies with Python 3.12. Review the diff, test a backup restore and reserve a maintenance window for index locks. The local SQLite audit identifier now uses a text-backed UUID to preserve the all-zero export event ID. Use a fresh synthetic SQLite database. PostgreSQL retains native UUID. The new revision is `0006_staff_worklists`. Use a direct PostgreSQL connection for migration. Existing unique constraints and JSONB fields remain in place. The migration verifies each matching unique constraint before dropping its redundant nonunique index.
2. Run `python -m alembic upgrade head` and `python -m alembic check`. The database revision must match the web and worker release. For rollback, pause writes and workers, downgrade to `0005_phase3` and restore the previous release. The downgrade removes the new indexes and restores the separate nonunique indexes. Avoid downgrading through earlier revisions with pending work.
3. Use direct PostgreSQL or a pooler that supports named prepared statements. A forced anonymous name caused fresh streaming cursors to bind to the driver's type introspection query. The regression test opens four fresh connections. Verify the actual pooler before use.
4. Legacy staff login uses the same staff verification as the current staff endpoint. Patient login remains separate. Manual service-record creation, placeholder password recovery and inline upload return HTTP 410. The current portals use the supported paths. Existing bcrypt password hashes remain supported, with the 72-byte limit enforced on UTF-8. The Gemini adapter requires explicit provider, model and endpoint approval. Test it with mocks only.

## Worker operations

The [systemd unit](../deploy/clinic-worker.service) is an optional Linux supervision configuration. It is not installed by this change. It assumes a dedicated clinic-worker account, the backend in /opt/clinic/backend, Python environment in /opt/clinic/venv and a protected /etc/clinic/worker.env. Use the same approved database revision, queue and encryption settings as the web service. Keep environment credentials outside source control.

- Run a single supervised `arq worker.WorkerSettings` process in the selected environment. The daily queue burst cannot provide continuous operation. Avoid competing schedulers for the same queue.
- Both intake and delivery drains must return successfully before updating the heartbeat and notifying systemd. A heartbeat alone cannot confirm that every pending action completed. The watchdog restarts a stalled process after 120 seconds. Investigate repeated restarts and reconcile any leased jobs before replay.
- `python -m worker --check` exits unsuccessfully on a missing or stale heartbeat. In Operations Suite → System Health review pending counts, oldest task age, exhausted retries, daily job status and slot discrepancies. The visible health tab refreshes queue status once a minute. If delivery visibility is lost or the schedule disagrees, stop the rehearsal, use the [fallback procedure](Phase_4_Controlled_Rollout.md) and reconcile before resuming.
- Validate the actual service manager, broker, alert routing and restart behavior on the intended host. Only the local synthetic worker, heartbeat and recovery tests can be evidenced here.

## Reproduce

Use a clean staging folder without a project .env, provider keys or hospital credentials. Set APP_ENV=test, DRY_RUN_MODE=true and synthetic keys as in [CI](../.github/workflows/ci.yml). Use a new loopback cluster for each database exercise. The tests create synthetic records.

- Evidence — run `python docs/phase5/verify.py` from the project root to verify the saved file digests and recalculate the recorded volume, integrity, layout and latency checks. It does not rerun the application. The source digest in the manifest covers sorted non-ignored backend, frontend, workflow, deployment and blueprint source/configuration files at verification time, omitting environment files and build products.
- Backend — install from backend/requirements.lock, install ruff 0.15.21 and Playwright 1.58.0, check the dependency set, then run `ruff check .` and `python -m pytest tests -q` from backend.
- PostgreSQL — run the migration round trip and the five selected test files in CI. Set PHASE1_TEST_DATABASE_URL, PHASE3_TEST_DATABASE_URL and OUTPATIENT_TEST_DATABASE_URL only to the migrated synthetic database.
- Frontend — from frontend use `npm ci`, `node --test scripts/test-clinic.cjs`, `npm run typecheck` and `npm run build`. Set both NEXT_PUBLIC_API_URL and VITE_API_URL to http://localhost:8000. The install hook uses each application's lockfile.
- Layout — from backend run `python -m tests.run_layout_review`. This checks signed-out routes at 320, 390 and 1,280 CSS pixels with local public responses. The 700,000 decoded script byte ceiling is a regression guard based on the earlier 691 kB high point. A basic visible button label check cannot establish screen-reader usability or accessibility conformance.
- Browser — from backend run `python -m tests.run_phase5_playwright_e2e` and `python -m tests.run_outpatient_browser` with PHASE4_DRILL set to 0 and 1 in separate desk runs. Use TEST_BROWSER_CHANNEL=msedge for installed Edge.
- Performance and recovery — use the [isolated setup](Phase_3_Performance.md) with the new migration head. Run `python -m tests.run_phase3_recovery`, `python -m tests.run_phase3_load --report accelerated.json` and `python -m tests.run_phase3_load --timed --report timed.json` on separate empty migrated loopback databases. During the timed run, the progress file records the last sampled interval. Only the final report and a successful exit establish a pass.
- Staff scale — on another fresh migrated loopback database set PHASE5_SCALE_DATABASE_URL to DATABASE_URL. Run `python -m tests.run_staff_scale` to generate scale.json. It exercises real middleware with 8 and 16 synthetic accounts sharing one address, checks all 200 pages per admin list and the first, middle and last clinician pages and checks queue drainage on empty queues. CI additionally starts ARQ with a local Redis service before fixture seeding.
