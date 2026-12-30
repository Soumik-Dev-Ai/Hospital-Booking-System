# Phase 4 · Controlled rollout rehearsal

**Decision — keep the hospital disconnected.** This exercise implements the [audit's Stage 4 controls](Hospital_Readiness_Audit.md) for one synthetic service, North outpatient review. The deployed portal, hospital interfaces, and production database are outside this exercise. The desk has no command to connect to a hospital, enable independent scheduling, approve a real deployment or add a service.

## Run the exercise

From the project root with the backend dependencies installed, use a dedicated terminal.

```powershell
Set-Location backend
python -m outpatient --rollout
```

Open [the local training desk](https://127.0.0.1:8443/). The launcher uses a temporary self-signed certificate for that loopback address. Select a role, request a code and enter the six digits shown in the terminal. Sign out before changing roles. Use only the listed synthetic options. The desk runs as a single process with an in-memory database and temporary encryption key. Stopping it discards all exercise records. The original Phase 2 command without the flag still runs the separate foundation exercise.

## Shadow scheduling

1. Reception (`desk`) creates a request for synthetic adult P100, with consent confirmed for this exercise. Requests can be queued before staffing.
2. Scheduling (`schedule`) selects **Confirm fallback coverage**. A named operator accepts the previous process for an eight-hour training shift. This duration is a simulation assumption. The operator can then select a published slot and book a visit.
3. Each schedule change is checked against a separate local register built from the requested operation and published slot. The comparison covers case links, patient identity, clinician, service, timing, duplicate or missing visits, lifecycle, service records, provider leave, occupied slots and encrypted handoff evidence. Scheduling uses the existing reservation and cancellation code. A failed comparison rolls back the change and records the stop separately.
4. The desk checks again on refresh and before mutations. A stale schedule version is rejected. The checks run on requests, so a workstation left idle should refresh at handover. Coverage expiry or disabling the operator stops scheduling. Supervisors can inspect recent coded actions using the auditor account.

## Stop and return to the previous process

Any regular training role can select **Stop exercise**. To rehearse a specific incident, sign in as operations (`lead`) with a booked visit and select **Simulate discrepancy**. The six choices are a missing booking, duplicate booking, wrong patient, incorrect cancellation, missing delivery receipt and slot mismatch. Drills alter the observed copy only. Persistent discrepancies in the underlying rows continue to block reconciliation.

| Step | Operator | Expected result |
|---|---|---|
| Stop | All staff | Freeze scheduling. Keep live urgent escalation and acknowledgement available. Identify an accountable operator for each unresolved case. |
| Take over | Scheduling | Select **Take over previous schedule**. Use the prior register's case and time independently of the shadow queue. Confirm identity and the requested change through the established process. |
| Record | Scheduling | For the test booking, choose **Record fallback cancellation**. The request remains pending and capacity stays occupied in the shadow system. |
| Reconcile | Scheduling | Select **Apply registered cancellation**. The desk rechecks the underlying records, rejects mismatches, applies the change once and releases the slot. Never force a match or silently discard pending changes. |
| Review | Auditor (`audit`) | Check the action trail, confirm no pending requests and select **Verify reconciliation**. Subsequent changes invalidate the review. |
| Return | Operations | Select **Resume shadow mode**. A new cycle starts with cleared gate reviews. Normal scheduling stays blocked until takeover, reconciliation and independent review succeed. |

If the previous register cannot be trusted, delivery evidence is unavailable or cover is absent, keep the exercise stopped and escalate to the responsible lead. There is no override for unresolved drift. The local register is a rehearsal of the fallback workflow, not an independent downtime store. A real outage requires the hospital's separately maintained fallback and the [Phase 3 recovery process](Phase_3_Performance.md).

## Complete an operating cycle

For a clean exercise, take a synthetic visit through booking, reception check-in within the published arrival window, and clinician completion. Clear all remaining requests, follow-ups, urgent handoffs and access reviews. Operations can then choose **Close operating cycle**. The training definition requires at least one completed visit in that cycle, all cases terminal and zero open tasks. It cannot substitute for observing a complete operating cycle at a hospital.

The laboratory assigns simulated reviews to the auditor for booking integrity, scheduling for worklists, operations for responsiveness and continuity, and the clinician for clinical operations. All five reviews only mark the exercise evidence ready for consideration. The independent booking and service expansion flags stay false. Hospital owners must review actual staffing, integrations, workload, endurance, recovery, privacy and observed clinical scenarios before any live decision. No such approvals are recorded here.

## Verification

Use an isolated checkout without provider credentials, a test environment and synthetic keys as in [CI](../.github/workflows/ci.yml). From the backend directory run the following checks.

```powershell
python -m pytest tests/test_phase4.py tests/test_outpatient.py -q
python -m pytest tests -q
$env:PHASE4_DRILL = "0"
python -m tests.run_outpatient_browser
$env:PHASE4_DRILL = "1"
python -m tests.run_outpatient_browser
```

The browser harness uses Playwright Chromium, or Edge when TEST_BROWSER_CHANNEL is set to msedge. It rejects every request outside the exact loopback origin. The CI PostgreSQL job migrates a disposable database and runs scheduling, outpatient, recovery and rollout tests. The launcher ignores configured database URLs. For the PostgreSQL tests, set OUTPATIENT_TEST_DATABASE_URL only to the freshly migrated disposable test database. The fixtures create lab tables there and roll back each scenario.

The automated checks exercise the six stop conditions, race and stale-write handling, missing register, expired coverage, offboarding, urgent handoff during a stop, incorrect outgoing identity, rollback, fallback changes, independent review, cycle closure and the continuing ban on activation. They also check that the scheduler can see the previous start time even when the shadow time is wrong. The simulated check-in test advances the application clock for the arrival window.

### Local verification results

| Synthetic check | Result |
|---|---|
| Full backend suite on SQLite | 341 passed. One PostgreSQL concurrency test skipped. |
| Scheduling and outpatient subset on migrated PostgreSQL | 69 passed, including the concurrency test. These overlap with the full suite. |
| Headless Edge with the original desk and with rollout enabled | Both passed, including mobile layout, session changes and handoff. The rollout run also completed the stop, takeover, reconciliation and return sequence. |

Both backend runs emitted an existing deprecation warning for `google.generativeai`. The local previous register shares the training database, so loss of that database also loses the register. The exercise cannot demonstrate independent downtime recovery, a staffed hospital operating cycle or the full [Phase 3 endurance run](Phase_3_Performance.md). These remain open before live use.
