# Hospital booking system • Production readiness review

**Release decision — hold real-patient rollout.** Use the system for demonstrations and testing with synthetic records. Even for one outpatient department, it can offer appointments the clinic never opened, leave cancelled capacity unavailable and mark incomplete intake as complete. Prioritize these failures above cosmetic changes or increasing server capacity.

Reviewed 25 December 2026 against commit `a5f7b29` and the [public deployment](https://hospital-booking-system-private-fro.vercel.app/). The deployed commit and infrastructure settings were not independently matched to the checkout. Source findings apply to that commit. Displayed records, their quality and their accuracy were excluded.

## What was verified

| Check | Result | Interpretation |
|---|---|---|
| Repository | 308 tracked files including 116 Python and 112 TypeScript/TSX files | Recursive inventory and targeted tracing of four applications, APIs, models, workers, integrations, migrations, CI and deployment. No claim of line-by-line verification. |
| Automated backend suite | 273 passed in 90.27 s with one SDK warning | Useful baseline. Many tests use SQLite or mocks. The shared fixture uses a second model set. |
| Frontends | All four TypeScript checks and all four production builds passed with installed dependencies | Built in an isolated source copy against a local API. Next.js warned about multiple lockfiles. |
| PostgreSQL 18.6 | Fresh database upgraded through all three migrations. Alembic check reported 39 differences | Some are index names or representation choices. Others include missing lookup indexes. |
| Concurrent booking | Ten simultaneous local attempts at one published start produced one booking and nine conflicts | Good protection against duplicate starts for one doctor. Overlapping intervals and shared resources still need explicit rules. |
| Live browser | Nine public or signed-out routes at 1366 × 768 and 375 × 812. All 18 returned HTTP 200, with no uncaught page errors or document-width overflow during sampling | A smoke test of public pages. Authenticated work used synthetic accounts locally. |
| Local browser workflows | **Partial pass.** Patient booking and persistence, clinician checklist assignment, visit completion, patient cancellation and a simulated 503 recovery screen worked. The combined run timed out waiting for the admin save message | A focused rerun confirmed settings persisted after reload and a dry-run briefing appeared in history. It failed the final browser error assertion with React error 418. |
| Patient dashboard | 6, 7, 16, 56, 106 and 256 calls per refresh for 0, 1, 10, 50, 100 and 250 visits | Counted calls from the actual frontend adapter with simulated responses. This measures work generated, not server throughput. |

### Workflow failures reproduced on both PostgreSQL and SQLite

I called the application handlers directly with synthetic patients. PostgreSQL used the migrated schema. SQLite used ORM-created tables. I suppressed email delivery and simulated the parser outage.

| Scenario | Observed result | Acceptance test before release |
|---|---|---|
| Publish a single 09:00–10:00 slot and fill it | Availability returned 10:30, 13:30, 15:00 and 16:30 | Full days and closed days return zero times. No channel can book an unpublished time. |
| Request 03:17 on that date without a slot | Booking succeeded | Invalid requests leave no appointment, intake, notification or calendar event. |
| Have staff cancel the 09:00 visit | Status became patient-cancelled. The slot stayed occupied and rebooking returned HTTP 409 | Record the correct actor, free capacity once and allow one replacement booking. |
| Move another visit three days later | The intake due date moved by zero days | Recompute relative deadlines and invalidate old reminders. Preserve intentional absolute deadlines. |
| Mark all three required questions done with blank values | Appointment became `COMPLIANT` | Validate actual answers and keep intake pending until every applicable requirement is satisfied. |
| Run a delayed intake task after cancellation while the parser is offline | The cancelled visit became `NEEDS_MANUAL_REVIEW` | Preserve closed visits on success, failure, retry and out-of-order completion. Route the message to a separate review queue. |

## Fix before a patient pilot

### 1. Make capacity authoritative across booking channels

The availability route generates defaults whenever the list of visible slots is empty. The write path accepts a missing slot and compares exact start times. Doctor slot creation also checks equal starts, so overlapping intervals with different starts require a separate check. The patient service picker uses fixed times. The server can take the first associated doctor or create a service appointment without a doctor when none is assigned. Calendar events default to 45 minutes. These rules do not reserve a room, clinician and machine for the same interval.

Use one scheduling service for patient, staff and calendar bookings. Publish shifts and exceptions by facility and resource. Derive available intervals from duration, cleanup time, leave, holidays, holds and capacity. Return a reservation ID and version. Revalidate these in the committing transaction. Give unstaffed requests a distinct pending state. Make repeated submissions return the original booking with an idempotency key. Refresh availability on conflict and clear stale selections.

For exclusive resources, consider [PostgreSQL range exclusion constraints](https://www.postgresql.org/docs/18/rangetypes.html#RANGETYPES-CONSTRAINT) over active reservations. Use explicit inventory for capacity greater than one. Keep the existing unique-start guard until the replacement is verified. Test overlapping starts, back-to-back visits, multiple rooms, a patient booked with two doctors, expired holds and staff overrides.

Evidence in `backend/api/routes.py:275–330`, `backend/api/patient.py:560–656`, `backend/api/doctor.py:421–455`, `backend/models/models.py:138–192`, `frontend/patient/src/components/BookingFlow.tsx:93–119` and `backend/services/calendar_client.py:51–60`.

### 2. Keep appointments, tasks and calendars consistent

Patient cancellation releases a slot and updates the service record. Staff and automated cancellation follow separate paths. Rescheduling changes the visit and service booking while leaving the original intake deadline. The patient checklist list includes tasks across appointment states.

Centralize cancellation, completion and rescheduling. Persist the transition, actor, reason, resource changes, service record, checklist disposition and audit event together. Record external work in a transactional outbox, a table of pending actions committed with the booking. Retry calendar and email actions independently with stable IDs. Reconcile mismatches and give staff a visible retry queue. Find already stranded slots before rollout. Test all cancellation sources, including Calendly, and simulate a timeout after database commit.

Evidence in `backend/api/patient.py:687,721–940`, `backend/api/appointments.py:193–224`, `backend/pipeline/enforcement_actions.py:39–95` and `backend/webhooks/calendly.py:181–201`.

### 3. Separate intake progress from visit status

Checklist submission tests a completion flag. A single submitted checklist can mark a pending appointment compliant even when a doctor has assigned another checklist. Email processing can independently write the appointment status after an external call. A reply without a reference can be assigned to the earliest eligible visit for that email. A shared address or multiple visits makes that ambiguous.

Define typed answers, required text and explicit “none” or “unknown” choices per question. Aggregate all required forms. Store intake status separately from the visit lifecycle. Re-read and conditionally update the current version after parsing. Hold ambiguous replies for staff confirmation, retain provenance and make failed processing recoverable. Require human review for decisions that can remove access to a visit.

Evidence in `backend/schemas/schemas.py:582–590`, `backend/api/patient.py:952–1009`, `backend/api/doctor.py:330–355`, `backend/webhooks/gmail.py:153–234` and `backend/pipeline/ai_parser.py:23–79`.

### 4. Keep automated cancellation in review-only mode

The daily workflow is scheduled at 02:30 UTC and sets dry-run false. Stored clinic settings also influence behavior. Actual production settings were not inspected. The job can warn a patient and then select pending or warned visits for the entire clinic day in the same run, including elapsed times. It increments the cancelled count at enqueue time. The workflow runs a burst worker after the briefing process. A skipped or failed job can make the briefing disagree with the schedule.

Use an explicit deadline, delivery evidence, a minimum grace period and a staff exception queue. Protect same-day bookings, urgent pathways, overrides and patients who need assistance. Recheck the visit version, scheduled time and eligibility inside the worker. Count requested, queued, succeeded, skipped and failed actions separately. Test a stopped worker, duplicated run, reschedule while queued, provider outage and late intake. Verify that a dry run produces no external cancellation.

The admin form exposes a daily UTC run time. Saving that value does not reschedule the hard-coded GitHub Actions trigger. Use one scheduler and show the effective next run. The settings response also supplies a constant positive Calendly webhook status. Report a measured last successful delivery or an unknown state.

Evidence in `.github/workflows/daily-clinic-cron.yml:5–16,56–62`, `backend/cron_enforcement.py:105–155,211–253,408–448`, `backend/api/settings.py:15–87`, `frontend/admin/src/components/admin/OperationsSuite.tsx:545–560` and `backend/pipeline/enforcement_actions.py:27–95`.

### 5. Make staff schedules complete and consistent

Doctor and admin loaders request at most the first 100 appointments. Admin loads the first 100 patients. The appointment API sorts later dates first. With enough future visits, today's patient may disappear before local filters run. Admin formats UTC, the doctor adapter uses the device time zone and patient times follow the clinic zone. A 09:00 visit in Asia/Kolkata corresponds to 03:30 UTC. The adapters can display those two different times for one booking.

Filter by clinic day, facility, clinician and status on the server before paginating. Use stable ordering, expose totals, page through search results and calculate dashboard totals in the database. Pass absolute timestamps plus an explicit facility time zone to every application. Display the zone and avoid placeholder times for invalid timestamps. Verify with more than 100 future appointments, a patient beyond page one, midnight boundaries, travel and daylight-saving transitions where applicable.

Evidence in `frontend/admin/src/lib/backend.ts:40–65`, `frontend/doctor/src/lib/backend.ts:16–35,73–76`, `backend/api/doctor.py:82–145`, `backend/api/appointments.py:60–104`, `backend/api/patients.py:19–35` and `backend/api/patient.py:460–465`.

### 6. Set boundaries for patient information and clinical decisions

These are deployment decisions requiring hospital approval. No real records, secrets, vendor contracts or production logs were examined.

- **Information flow.** The AI adapter places reply text in provider requests and can try multiple providers. Sheets synchronization builds rows containing contact details and visit information. Application logs and audit metadata can include email addresses, subjects or medication details. Turn off unapproved destinations and fallback routes. Document approved fields, purpose, region, retention, deletion, support access and processor agreements per destination. Minimize or redact before transmission and separate restricted clinical audit records from routine telemetry. Verify using synthetic markers and a test sink. See `backend/services/ai_provider.py:165–172,288–326`, `backend/jobs/sheets_sync.py:26–57`, `backend/cron_enforcement.py:144`, `backend/webhooks/gmail.py:190–201` and `backend/api/doctor.py:273–285`.
- **Identity and shared workstations.** The core staff roles are doctor and admin. Portal clients persist session material in browser storage. Establish facility and care-team boundaries, minimum access for reception, nursing, scheduling and audit, staff SSO with MFA, short idle locks, rapid offboarding and verified logout across tabs. Prefer a managed server session with secure HttpOnly cookies and appropriate cross-site request defenses. Establish controlled emergency access with review. Test workstation handover with synthetic accounts. See `backend/models/models.py:26–35` and the portal `src/lib/api.ts` files.
- **Trust and recovery.** Require verified database TLS in production. The connection configuration falls back to transport without certificate verification when a configured root certificate is unavailable. Validate trust configuration on startup. Test key rotation and recovery of an encrypted backup in isolation. See `backend/core/database.py:12–29`.
- **Clinical scope.** The prescription endpoints update a single row for each encounter. Keep prescribing and result release in the hospital's approved clinical system until signed versions, correction history, multi-medication orders, reconciliation, result ownership and acknowledgement are validated. See `backend/api/doctor.py:226–285` and `backend/api/appointments.py:247–332`.

The hospital's privacy and clinical leads should evaluate the actual jurisdiction and deployment. Where US HIPAA applies, use the [HHS cloud guidance](https://www.hhs.gov/hipaa/for-professionals/special-topics/health-information-technology/cloud-computing/index.html) when reviewing processors. This engineering review cannot establish legal compliance.

## Reliability and efficiency

### 7. Make database upgrades repeatable

Fresh PostgreSQL migration succeeded. The schema comparison reported differences including expected indexes on checklist items by checklist, checklists by patient and appointment, and service records by patient. It also reported JSONB vs JSON and unique constraint vs index differences. Preserve necessary uniqueness and JSONB semantics. Review differences individually before generating a migration. Check query plans and redundant indexes on representative volumes. Start with doctor plus scheduled time and patient plus scheduled time for the main ordered lists.

The default SQLite setup fails the initial Alembic migration at PostgreSQL JSONB. SQLite tests that create metadata directly do not exercise this path. The shared fixture imports `database.models` while Alembic targets `models` and `core.database.Base`. Choose a canonical schema and run production workflow tests on a migrated PostgreSQL database. Replace production startup table creation with a schema version check. Test both fresh installation and upgrade from a previous release.

Evidence in `backend/tests/conftest.py:18–30`, `backend/alembic/env.py:17–21`, `backend/alembic/versions/`, `backend/core/config.py:30–32` and `backend/main.py:35–48`.

### 8. Reduce work on refresh and make unavailable sections visible

Each patient refresh issues four core calls, two catalogue calls and one prescription call per appointment. Each successful prescription read also writes an audit event and commits, even for an empty list. The backend already loads prescription relationships in the appointment query. A live event repeats the entire load. With 100 appointments, ten full refreshes could generate 1,060 calls. This is arithmetic from the measured request count, not a live traffic observation.

1. Load only the upcoming visit summary and actionable tasks first. Fetch paginated prescription history in one request when the user opens it. Preserve required access auditing at the point of disclosure. Cache the public catalogue with revalidation. Keep sensitive responses out of shared caches.
2. Refresh only the affected visit or collection. Combine rapid events, cancel superseded reads and prevent older responses overwriting newer state. Set a test budget of at most seven initial API calls regardless of historical visit count.
3. Stop converting failed prescription, service and compliance reads into empty lists. Show an unavailable state, retry and last successful update. A clinician or patient must be able to distinguish a failed read from an empty record.
4. Paginate histories and service records. Both CSV handlers materialize the result and the complete CSV in memory. Stream bounded batches or use expiring background exports. Incrementally sync changed records instead of repeatedly loading all future appointments.

Evidence in `frontend/patient/src/App.tsx:104–144`, `frontend/patient/src/lib/backend.ts:118–165`, `frontend/admin/src/lib/backend.ts:55–65`, `backend/api/patient.py:321–365,408–450,925–938`, `backend/api/routes.py:609–620`, `backend/api/export.py:44–149` and `backend/jobs/sheets_sync.py:23–36`.

### 9. Make background work and live updates reliable under failure

The Render blueprint declares one free web service with one Uvicorn worker. WebSocket connections and metrics are held in process. Broadcasts await each socket sequentially. A cron subprocess or independent worker does not share the web process's connection list. Increasing web workers alone would split notifications across them. Gmail can advance its cursor while parsing is scheduled in a local background task. A restart between those steps can lose work.

- Persist incoming messages and work items before acknowledging them. Deduplicate at the message and business-action levels. Use a supervised worker with bounded retries, backoff, a failed-job queue and replay instructions. Move outbound network calls outside database locks.
- Publish committed changes to a shared event channel. Give clients a version or cursor for reconnect and a way to refetch after gaps. Bound per-client queues and disconnect slow consumers safely.
- Keep a cheap liveness endpoint. Add readiness for the database, schema and critical write path. The current `/health` always returns healthy even when startup database checks log a warning. Expose degraded dependencies separately. Export durable metrics for queue age, missed jobs, failed deliveries, API latency, DB pool wait, booking conflicts and schedule reconciliation.
- Size processes against measured traffic and database connection limits. Current PostgreSQL settings allow five pooled and five overflow connections per engine. Include workers, scheduled jobs and failover when budgeting. Use managed redundancy, point-in-time recovery and a rehearsed downtime process with an owner for reconciling paper or offline changes.

Evidence in `render.yaml:1–10`, `backend/main.py:35–48,104–106`, `backend/core/metrics.py:1–29`, `backend/api/lives.py:10–42`, `backend/api/cron_api.py:18–26`, `backend/worker.py:34–46` and `backend/webhooks/gmail.py:202–239`.

### 10. Verify admin reloads and configuration changes

In the synthetic browser test the confirmation timed out after ten seconds. A focused rerun waited for settings to load, received HTTP 200 for the update, reloaded, and confirmed the new threshold and dry-run flag. The run subsequently verified a briefing row and the health screen. It still failed the no-browser-errors check with [React error 418](https://react.dev/errors/418), a mismatch between rendered HTML and the browser's initial render.

A likely cause is the session initializer. The static export sees no window and renders the login gate. A browser with a saved admin session can immediately render the dashboard. Use the same initial loading view on both sides and restore the session after mount. Load settings independently from health checks. Disable save until the current version has loaded and protect edits against late responses. Test slow reads, an early edit, a failed save and repeated signed-in reloads. Assert both the confirmation and persistence, with zero React errors. The exact cause of the first timeout remains unconfirmed.

Evidence in `frontend/admin/src/components/admin/AdminCommandCenter.tsx:44,83–98`, `frontend/admin/src/lib/api.ts:25–35`, `frontend/admin/src/components/admin/OperationsSuite.tsx:50–100,496–568` and `backend/tests/run_phase5_playwright_e2e.py:381–436`.

### 11. Improve patient access and measure real experience

| Public route | Desktop first contentful paint | Phone-width first contentful paint |
|---|---:|---:|
| / | 1.45 s | 0.86 s |
| /home | 2.16 s | 0.90 s |
| /services | 0.29 s | 0.48 s |
| /physicians | 0.55 s | 0.27 s |
| /patient | 0.77 s | 0.45 s |
| /doctor | 0.73 s | 0.30 s |
| /admin | 1.63 s | 0.81 s |
| /privacy | 0.50 s | 1.38 s |
| /terms | 0.48 s | 1.30 s |

These are single Edge observations with reduced motion enabled, shared cache within each route group, no network throttling and other local work running. Phone width simulates layout only. Home's observed largest contentful paint was 5.19 s on desktop and 2.08 s at phone width. Recheck under controlled conditions before attributing the delay. Measure actual users separately by device at the 75th percentile against [Core Web Vitals](https://web.dev/articles/vitals) targets of LCP ≤ 2.5 s, INP ≤ 200 ms and CLS ≤ 0.1.

The public entry page adds a timed transition. Provide a direct booking and sign-in path, defer decorative rendering and support reduced motion throughout. The Vite builds inline the patient and doctor apps into 544.19 and 518.46 kB HTML files respectively, about 154 and 152 kB gzipped. Split rarely used screens and cache versioned assets separately if profiling shows startup cost.

The three signed-out portal screens lacked a main landmark in the sampled DOM. Add landmarks and test keyboard-only calendars, modal focus return, error announcements, 200–400% zoom, contrast, touch targets and screen-reader booking under [WCAG 2.2 AA](https://www.w3.org/TR/WCAG22/). No accessibility certification is implied.

## Release plan and acceptance gates

**Stage 1 — repair correctness in isolation.** Engineering and the clinic scheduling lead should own findings 1–5. Turn each scenario in the first defect table into a permanent test. Add failure cases for loss of connectivity after submitting a booking, a changed shift, repeat cancellation, a visit crossing midnight and a delayed reply after completion. Use PostgreSQL in CI and run the browser suite against the exported bundle. Keep production writes off during validation.

**Stage 2 — qualify a single outpatient service.** The privacy lead, clinical owner and operations team should approve the information flow and scope in section 6. Decide which system owns patient identity, schedules, orders and results. Integrate with the hospital's master patient index, HIS/EHR and scheduling interface, using the hospital's supported FHIR or HL7 profiles where available. Test duplicate patients, caregivers and minors, consent changes, booking by phone or desk, interpreter needs and identity correction. Support waitlists, walk-ins, check-in, no-shows, provider leave and urgent escalation through the portal or a documented hospital process. Give every unresolved task a visible owner and due time. Keep unsupported features disabled.

**Stage 3 — prove performance and recovery.** Use synthetic staging volumes based on the hospital's busiest shift, daily arrivals, historical visits and connected workstations. Run at expected peak for an hour, twice peak for 15 minutes and a normal full shift for memory and queue growth. Include booking collisions, 100+ visit histories, concurrent staff searches, exports and worker restarts. Measure p50, p95 and p99 by operation, error rate, pool waits, CPU, memory, delivery lag and duplicate actions. These are suggested initial targets for hospital sign-off.

| Gate | Proposed evidence before release |
|---|---|
| Booking integrity | Zero duplicate active reservations, lost confirmed writes or reopened closed visits. Exactly one winner per capacity-one slot. |
| Worklists | No missing eligible patients across pages. All portals show the same clinic date and time. Unavailable data is identified. |
| Responsiveness | At agreed peak, p95 reads under 500 ms, booking commit under 1 s, unexpected 5xx below 0.1%. Track external delivery separately. |
| Continuity | Restore an encrypted backup in a clean environment, reconcile after outage and meet hospital-approved recovery time and maximum data loss. Demonstrate rollback and failed-job replay. |
| Clinical operations | Reception, clinicians and operations complete observed scenarios. No unexplained differences during parallel scheduling. Each urgent and overdue task reaches an accountable person. |

**Stage 4 — controlled rollout.** Start in shadow mode with one service and a staffed fallback. Compare every change with the existing schedule. Allow independent booking only after the hospital approves the previous gates. Stop rollout for an unexplained missing or duplicate booking, wrong-patient association, incorrect cancellation or loss of delivery visibility. Rehearse the return to the previous process. Expand by service only after a complete operating cycle. The [SAFER Guides](https://healthit.gov/clinical-quality-and-safety/safer-guides/) provide a framework for hospital-led checks on patient identification, communication and downtime.

## Engineering maintenance

- Preserve the existing booking locks, unique active starts, audit events and role checks when consolidating scheduling logic.
- Resolve the duplicate model families before adding more endpoints. For instance, the service-record POST in `backend/api/routes.py:588–605` constructs the legacy record with a service type, while the GET at lines 609–620 reads the core model. Contract-test each supported client against the migrated schema and retire unused paths explicitly.
- Extend `.github/workflows/ci.yml` with PostgreSQL upgrade and drift checks, full browser workflows, accessibility tests, request-count budgets and failure recovery tests. Use reproducible dependency installs. Pin the exact release under test and keep generated TypeScript build metadata out of version control.
- Ruff reported 319 findings in the isolated backend tree, including 265 unused imports. Triage these separately from functional defects. Replace the deprecated Google generative AI SDK behind its existing adapter and resolve the Passlib/bcrypt warning observed at test startup. Retest provider contracts and login before rollout.

## Scope and limits

No production login, form submission, load test, record inspection, infrastructure change or external message was made. The browser sampled public pages. Local workflow tests used disposable databases and synthetic fixtures with external services unconfigured or simulated. The local browser harness was adapted for Edge and omitted the authentication burst check. The admin-only follow-up added a wait and a reload check. Neither run passed all assertions.

The review did not establish production capacity, field performance, a recovery objective, vendor approval, live delivery reliability, clinical safety certification or compliance with any jurisdiction. No independent penetration test was performed. These findings support a decision about an outpatient booking component. Inpatient, emergency, pharmacy, billing and other hospital-wide functions require a separate agreed scope and validation.
