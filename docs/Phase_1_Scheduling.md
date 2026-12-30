# Phase 1 scheduling handoff

This work covers the isolated correctness gate in [the readiness audit](Hospital_Readiness_Audit.md). It does not authorize a patient pilot. No production database or provider account is needed to run these tests.

## Behavior and operating assumptions

- Only published future slots for active clinicians can be booked. A slot is one unit. Consultations reserve the full slot. Services must fit the slot and have an assigned clinician. Each service defaults to one exclusive resource. Services using the same room or machine need the same resource key. Publish only staffed slots, leaving gaps for cleanup, leave and holidays. The design assumes one clinic time zone. Ambiguous and nonexistent local times are unavailable.
- Use `POST /api/patient/appointments` with the published `slot_id`, clinician, date, time, and optional `clinical_service_id`. Reuse the same UUID `request_id` and payload after a lost acknowledgement. Reusing the key with a changed selection returns 409. The legacy `POST /api/v1/service-records` returns 410. Older appointment clients can omit IDs but lose retry or replaced-slot protection.
- Patient and staff cancellation release the slot and remove open forms from the active list. A repeated local cancellation returns 409. Rescheduling keeps the original clinician, recalculates relative deadlines and clears reminder timestamps. Move Calendly visits through Calendly. Creation and cancellation notifications have distinct keys.
- Intake progress is recorded separately while retaining legacy status values for clients. Every required answer must contain text and all linked forms must be submitted. Staff overrides remain explicit. Closed visits reject late state changes. Check audit events for late or ambiguous replies. A failed parse requires review.
- Automated cancellation is disabled, including for previously queued jobs. The workflow runs daily at 02:30 UTC. Review the briefing and contact patients before making individual scheduling decisions. This restriction applies to automated cancellation only. Configured mail and calendar delivery can still run.
- Staff portals read all pages in stable order and display clinic time. Large lists still require multiple requests. The standalone staff endpoints support date and status filters. The clinic needs to validate response time at its expected load.
- Calendar and intake email work is recorded with the visit. Delivery runs on booking changes and during the daily job. Retries use backoff with a ten-minute lease and a maximum of eight attempts. Mail can be delivered twice if acknowledgement is lost. Admins can inspect up to 100 outstanding actions at `GET /api/cron/booking-actions`. Check the provider before using `POST /api/cron/booking-actions/{action_id}/retry` after backoff. Check earlier outstanding calendar actions for the same appointment first.

## Before any deployment

1. Restore a backup into isolated staging, disable external delivery, verify the database target, and run `alembic current` from `backend`. Use PostgreSQL with permission to install `btree_gist`. Coordinate a write pause with all API and worker instances before changing schemas.
2. At revision `0003_fk_indexes`, run [the read-only preflight](../backend/scripts/phase1_preflight.sql) on the staging copy. Its overlap check may be expensive. Resolve flagged pairs, invalid durations and unmatched slots with the scheduling lead. Never delete or cancel a visit to make a migration pass. Confirm legacy appointments without an authoritative duration before accepting the 45-minute fallback. Confirm which existing forms have relative deadlines.
3. Rehearse `python -m alembic upgrade head`. Revision `0004_phase1_scheduling` adds an enum value in a separate commit, backfills intervals and adds exclusion constraints. Existing overlaps can stop the upgrade. Validate any shared resource mappings against existing future visits and update their stored resource keys in the same controlled change. Compare staff and patient schedules and reconcile calendars before enabling delivery.
4. Test a restored backup as the rollback path. A schema downgrade drops delivery and retry history, maps staff cancellations to the old automatic cancellation value, and leaves the PostgreSQL enum label. Keep the previous application and workers stopped while restoring.
5. Before a pilot, review clinic policies, access controls, real provider behavior, recovery and performance through the remaining audit gates. No live email, calendar, or patient data was used for Phase 1 validation.

## Repeatable checks

Use a disposable database and test-only environment as shown in [CI](../.github/workflows/ci.yml). From `backend`, run `python -m pytest tests -q`. With a fresh migrated PostgreSQL test database, set `PHASE1_TEST_DATABASE_URL` to that database and run `python -m pytest tests/test_phase1_scheduling.py -q`. It inserts synthetic records. Never point it at an operational database.

From `frontend`, run `npm run typecheck`, `node --test scripts/test-clinic.cjs` and `npm run build` with both API build variables pointing to `http://localhost:8000`. The Playwright harness runs from `backend` via `python -m tests.run_phase5_playwright_e2e` using ports 4173 and 8000 and its own temporary SQLite database.

## Local validation record

| Check | Result |
| --- | --- |
| Backend test suite | 293 passed. The PostgreSQL race was skipped on SQLite and run separately. |
| PostgreSQL 18 with migrations | 21 passed, including one successful reservation and seven conflicts for eight simultaneous requests. |
| Legacy schema rehearsal | Upgrade, downgrade and upgrade succeeded on empty and synthetic databases. The preflight detected the deliberately stranded slot. Duration, relative deadline and intake backfills matched the fixture. |
| Frontend | All four applications passed TypeScript checks and production builds. Three helper tests passed, including a 237-row worklist. |
| Local Playwright using headless Edge | Exported site and all three portals passed the checked-in workflow, including an injected 503, settings reload, briefing creation and the rate-limit assertion. |

The local run emitted a legacy Google generative AI SDK warning and a trapped Passlib bcrypt version lookup error. Login worked in this run. Address those dependency issues before rollout. Remote CI, provider integration, representative hospital traffic, and the actual deployment remain unverified.
