# Hospital booking system · Efficiency and reliability recheck

**Decision — keep the system in synthetic testing.** The main booking path passed the [audit](Hospital_Readiness_Audit.md) latency and integrity targets in the accelerated exercise. Empty directories, staff workload size and shared-network limits can still disrupt normal use. The deployment configuration also leaves ongoing worker operation unverified.

This review covers the working tree based on `a5f7b29`, including local work through Stage 4. No application changes, live hospital connection, production data access or deployment were made. Tests used isolated local copies, generated fixtures, local databases and simulated external deliveries. The findings below distinguish measurements from code and configuration review.

## Fix first

### 1. Make an empty doctor directory a valid result

**Reproduced on PostgreSQL 18.** After migrating a fresh database to head, calling [list_public_doctors](../backend/api/routes.py#L169) with no doctors raised an undefined-column error for `doctors.user_id`. The core query returns no rows and the handler switches to an incompatible legacy model. The services handler returned an empty list. The [patient catalogue](../frontend/patient/src/lib/backend.ts#L185) requires both requests to succeed. This can prevent booking from loading when the last clinician becomes inactive.

Return an empty array when the core query succeeds without active clinicians. Surface database faults separately. Remove legacy fallbacks and verify fresh, all-inactive, active and unavailable cases through HTTP against migrated PostgreSQL. Check the older login, password recovery and doctor workload paths too. They reference a legacy users table absent from this database. The current portals used the staff login route successfully.

### 2. Bound staff worklists and protect shared networks

**Reproduced in two isolated tests.** The [admin loader](../frontend/admin/src/lib/backend.ts#L41) reads every page of patients, appointments and service records plus four other endpoints. The [doctor loader](../frontend/doctor/src/lib/backend.ts#L57) also requests the full appointment history. Running the actual [worklist helper](../frontend/clinic.ts#L18) against synthetic 100-row pages produced these counts.

| Rows per admin list | List requests | Total expected reads per initial load |
|---:|---:|---:|
| 500 | 15 | 19 |
| 10,000 | 300 | 304 |
| 10,001 | 303 | 307 |

The second test exercised the [active middleware](../backend/core/middleware.py#L95) against local stub handlers. With a single source IP and alternating patient, appointment and service-record reads inside 60 seconds, patients and appointments both returned HTTP 429 on page 51. They share a 100-request bucket. Separately, eight stations making two uncached public catalogue reads each received 16 successes in the first round, 14 successes and two 429s in the second, then 16 rejections in the third. These are controlled request sequences. Browser caching, traffic distribution and network topology will affect the actual frequency.

- Default to the clinic day and requested service. Use server-side filtering, small summaries, explicit paging and a separate history view. Make older visits and unresolved work reachable. Preserve complete exports and all access checks.
- Refresh only changed sections. Cache public catalogues with invalidation. Keep separate limits for authenticated staff workload, public browsing and sign-in. Retain abuse protection and handle Retry-After without losing the user's work.
- In CI, run eight and sixteen concurrent stations behind one simulated address with the real middleware. Require a bounded initial request count independent of history size, no unexplained 429s, and complete traversal on demand.

### 3. Verify worker continuity and schema alignment

**Configuration review.** [The deployment blueprint](../render.yaml) defines a web process. [The daily workflow](../.github/workflows/daily-clinic-cron.yml) runs a queue burst. Neither establishes a continuously supervised [worker](../backend/worker.py) for the scheduled delivery and intake drain. An independently hosted worker could exist outside these files. Verify it in a disconnected staging environment, monitor queue age and the worker heartbeat, and test restart while jobs are pending. The [readiness probe](../backend/core/readiness.py) checks the database. Worker and daily job freshness have [separate checks](../backend/api/cron_api.py#L168).

**Migration test.** Fresh upgrade and a downgrade to 0004 followed by another upgrade to 0005 passed. `alembic check` failed. The comparison reported 12 index additions, seven index changes, one index removal, ten unique constraint removals and five JSONB-to-JSON differences. Some reflect alternative representations of the same intent. Preserve uniqueness and JSONB semantics, review indexes with representative query plans, and reconcile metadata with migrations before enforcing a clean comparison in CI.

## Performance measurements

[Raw measurements](system_recheck_load.json) from the [accelerated PostgreSQL runner](../backend/tests/run_phase3_load.py). Latencies below are p95 in milliseconds. The synthetic workload includes 500 patients and 150 closed visits for one patient.

| Measure | Peak, 8 stations | Double, 16 stations | Shift, 4 stations |
|---|---:|---:|---:|
| Requests | 552 | 273 | 2,256 |
| Unexpected errors | 0 | 0 | 0 |
| Overview | 224 | 280 | 116 |
| History | 159 | 248 | 73 |
| Staff search | 127 | 210 | 54 |
| Appointment list | 130 | 214 | 55 |
| CSV export | 427 | 313 | 164 |
| Booking commit | 209 | 338 | 135 |
| Booking response | 229 | 355 | 152 |
| Database checkout | 25 | 160 | 13 |
| Simulated delivery lag | 315 | 1,090 | 113 |
| Highest sampled pending actions | 3 | 6 | 2 |
| Pending at end | 0 | 0 | 0 |
| Process memory change, MiB | +1.75 | +0.26 | −0.04 |

All 331 confirmations matched occupied slots and simulated deliveries. No duplicate reservations, duplicate actions or missing writes were observed. All 150 closed visits remained closed. The 481-row worklist contained 481 unique visits. Eight simultaneous attempts for one slot produced one booking and seven conflicts.

The profiles ran in 12.36, 5.88 and 52.84 seconds. They use real transactions, injected authentication and simulated delivery, bypassing HTTP transport, production middleware, Redis and hospital interfaces. The double-load export sample had only three observations. Process CPU peaked at 104.5% of one logical core including the load driver. The database and host require separate measurement. Pool checkout and delivery delay warrant monitoring under sustained load. The full 9-hour-15-minute endurance profile, representative network and whole-host measurements remain open.

## Verification and remaining work

| Check | Result |
|---|---|
| Backend and PostgreSQL | 341 passed with one SQLite skip. The overlapping migrated PostgreSQL subset passed all 69, including the skipped concurrency case. |
| Recovery | Encrypted backup restore, interrupted worker, replay and reconciliation passed. Restored write readiness and a confirmed visit took 5.17 seconds on the small synthetic fixture. |
| Frontend | All four type checks, three shared helper tests and four exports passed. Next.js used webpack because the default builder rejected dependency links outside the isolated workspace. Verify the default build on a fresh install. |
| Multi-portal Edge workflow | Passed public directory, sign-in, booking, live updates, read failures and retries, admin save and reload, scheduled job history, readiness and rate-limit assertions. Initial patient reads stayed at six after 125 more visits. |
| Outpatient rehearsal | Both the original and shadow-mode Edge workflows passed, including mobile layout, handoff, stop, takeover, reconciliation and return. |
| Layout sample | Nine public or signed-out routes at 390 and 1,280 pixels returned 200 with a main landmark, no horizontal page overflow and no uncaught page errors. Used reduced motion and synthetic public responses. Keyboard, assistive technology and zoom checks remain open. |

The sampled routes were /, /home, /services, /physicians, /patient, /doctor, /admin, /privacy and /terms. Sampled decoded JavaScript ranged from about 424 to 691 kB. Profile initial script execution on lower-end devices and defer unused views before setting bundle budgets. These sizes do not measure field load times.

**Maintenance.** Ruff reported 332 findings including 278 unused imports. The undefined variable in the older RequestTracingMiddleware is outside the active request path. The registered middleware returned 409 correctly in a synthetic conflict test. Retire obsolete paths and triage imports separately. The suite emitted the existing Google SDK deprecation warning and the browser run logged a caught Passlib/bcrypt version error. Installed Pydantic, OpenAI, LangGraph and pytest versions differed from the backend pins. Reproduce the release using locked dependencies and repeat login and provider contract tests with mocked providers.

**Release boundary.** The [performance runbook](Phase_3_Performance.md) and [controlled rollout runbook](Phase_4_Controlled_Rollout.md) describe the remaining exercises. Keep independent booking disabled pending tested fallback outside the training database, hospital-approved recovery targets, observed staffed operation and authorization. Synthetic results alone cannot establish live capacity, provider delivery, clinical acceptance or compliance.
