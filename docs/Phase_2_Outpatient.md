# Phase 2 · Single-service outpatient qualification

**Scope** — North outpatient review is an offline training exercise. It uses synthetic records and the project's appointment, service, slot and patient models. No hospital connections, real accounts, production data or clinical approvals are involved. The new desk is a separate loopback application. The existing Vercel portals do not acquire its session or permission model.

## Start an exercise

From the project root with backend requirements installed, use a dedicated terminal.

```powershell
Set-Location backend
python -m outpatient
```

Open [the local desk](https://127.0.0.1:8443). Each run creates a fresh, temporary self-signed HTTPS certificate. The browser may warn about it. Use only the local exercise address, without installing a root certificate or changing global browser settings. Select a training role and enter the one-use code shown in that terminal. Stop the server with Ctrl+C to discard the in-memory database, session keys, simulated events, and account changes.

The issuer and MFA assertion are simulated. Anyone controlling the local terminal can simulate any enabled role. This is not an identity provider for deployment. The app checks the signed assertion's issuer, audience, expiry, nonce and MFA claim. It binds the user to a server-side roster. Only Secure, HttpOnly, SameSite=Strict cookies are used. POSTs require the same origin and the desk header. Sessions lock after five minutes without an API action and expire after one hour. Signing out clears other open desk tabs. Disabling an account revokes server access on its next request. Use sign-out before leaving a shared screen.

## Run the handover

| Station | Exercise |
| --- | --- |
| Reception · desk | Choose P100 by phone and confirm consent. Create a request. Try a walk-in and a front desk request. Arrange an interpreter if needed. Move a waiting request to the waitlist. |
| Scheduling · schedule | Match the case ID. Book a published 30-minute visit. Mark the provider on leave. Verify the move task, choose another day and confirm the replacement before notifying the fictitious patient. A failed move must keep the prior reservation. |
| Reception · desk | Confirm interpreter support before check-in. The exercise opens check-in 30 minutes before the slot. Verify the arrival list before recording a no-show after a 15-minute grace period. The no-show is a desk disposition that retains the reservation for reconciliation. |
| Nursing · nurse | Complete and acknowledge follow-up after a no-show. Acknowledge an urgent handoff only after live contact. |
| Clinician · doctor | Record completion after check-in. Clinical documentation, orders, prescribing, result release and acknowledgement remain with the simulated external clinical owner. No prescription is generated. |
| Operations · lead | Resolve a duplicate, unmatched or disputed identity against the synthetic registry. Confirm consent again after a corrected match or changed representative. Disable a training account and verify revocation. |
| Emergency cover · cover | Use a case ID received through a live handoff. Access is limited to one case, read-only, for up to five minutes. Each grant creates an independent review task. |
| Auditor · audit | Review the reason-coded event and case ID with the simulated duty lead. Acknowledge only after review. Audit views omit patient identity and encrypted handoff payloads. |

The demo uses Asia/Kolkata, five published days, one clinician and one exclusive service. Timing, role assignments, age rules and escalation routes are test assumptions requiring local approval. Staff must refresh to see another workstation's changes. No notification leaves the exercise.

## Exception handling

- **Identity** — P100 and P300 are synthetic adults. P200 requires verified guardian G200. C100 is authorized only for P100. OTHER is unverified. DUP has two possible matches and UNKNOWN has none. Hold unresolved requests. Never use email as the identity key. A booked visit cannot be transferred to another identity. Reconcile the prior reservation, cancel if appropriate, then register a corrected request.
- **Consent** — Consent is per request for scheduling. It starts unconfirmed unless explicitly recorded. Withdrawal places the case on hold without cancelling it. The operations lead must record new verification before work continues. A change in representative requires fresh confirmation.
- **Urgency** — Immediately contact the designated nurse through the hospital's staffed urgent pathway. If unavailable, escalate live to the on-duty clinical lead using the facility's approved fallback. Record the handoff, recipient and acknowledgement through their designated process. Queue entries are never the sole alert. The exercise displays the nurse as owner and makes the task due immediately.
- **Leave and waiting** — Scheduling reviews the affected visits, contacts patients through the approved process, and records a confirmed replacement or a cancellation. Waitlist offers require a fresh slot check. The desk does not auto-cancel or auto-promote.
- **Overdue tasks and absence** — Each task displays the owner and clinic-local due time. The duty lead reviews overdue tasks at each handover, confirms an authorized replacement, and follows the hospital escalation process if the owner is absent. Disabled owners' tasks transfer to the lead for coordination. The lead does not inherit their clinical permissions. Stop the exercise if qualified cover is unavailable.
- **Downtime** — Stop booking against stale availability. Use the hospital's approved downtime register and only resume after reconciling each case and occupied slot with the authoritative schedule. The volatile lab cannot serve as a downtime register.

## Information flow and ownership

| Destination | Minimum information and purpose | Status |
| --- | --- | --- |
| Synthetic master patient index | Fixed identifier, birth date and representative link for disambiguation | In-process lookup only |
| Scheduling service | Verified local patient key, clinician, slot and service for capacity | Phase 1 reservation logic, disposable database |
| Simulated HIS/EHR | Encrypted appointment status, times and pseudonymous references, or consent status and scope | Local event table only, no network receiver |
| Staff identity and audit | Training alias, role, session digest, coded action, case ID and time | Local roster, restricted audit view |
| External AI, email, Sheets, calendars, messaging and telemetry | None from this desk | No connectors, worker or legacy routes mounted |
| Orders and results | None | Unsupported and disabled in this desk |

The interface fixtures use a limited subset of FHIR R4 [Patient](https://hl7.org/fhir/R4/patient.html), [Consent](https://hl7.org/fhir/R4/consent.html) and [Appointment](https://hl7.org/fhir/R4/appointment.html). They are examples, not validated hospital profiles. The simulated handoffs never reach a remote service. No general-purpose endpoint accepts patient text or files.

**Shared code changes** — PostgreSQL connections require verified TLS outside local development and test. Production rejects SQLite, missing configured trust roots and conflicting URL-level TLS options. Set the hostname in DATABASE_URL and use DATABASE_SSL_ROOT_CERT for a custom CA. PHI_ENCRYPTION_KEY is the active Fernet key. PHI_PREVIOUS_KEYS allows prior keys for reading and controlled re-encryption with rotate_text. Preserve old keys until all data and required backups have verified recovery. No existing records or keys were rotated.

The existing intake adapters default to no approved AI provider. A credential is insufficient. A matching provider, HTTPS endpoint and explicit model must all be approved. The schedule sheet defaults off and its row builder excludes contact, free-text and clinical columns. Do not enable either for this exercise. The shared structured logger limits routine fields and specific audit writes omit medication or message details. Legacy application routes, including patient authentication and prescribing, remain separate and require their own live deployment review.

## Pending hospital approvals

| Owner | Evidence required before real integration | State |
| --- | --- | --- |
| Privacy lead | For each destination approve fields, purpose, region, retention, deletion, support access, processor agreements and consent basis | Pending |
| Clinical owner | Confirm the service, care team, guardian rules, interpreter pathway, emergency handoff and ownership of orders, results and corrections | Pending |
| Operations and IT | Name authoritative MPI, scheduling and HIS/EHR systems. Supply interface profiles, mapping tests, managed SSO/MFA, revocation, facility boundaries, TLS trust, recovery evidence and a staffed fallback | Pending |

No clinical rollout, remote CI execution or load qualification is implied by these local checks. Keep the hospital disconnected until the responsible owners approve the actual implementation.

## Repeatable verification

Use a clean test environment without a project .env, with APP_ENV set to test and synthetic keys as in [CI](../.github/workflows/ci.yml). From backend run `python -m pytest tests -q`. For PostgreSQL run the workflow's migration and targeted suites against a new disposable instance. Both test selectors must point only at the local disposable database. The qualification suite creates lab tables there. The browser test runs via `python -m tests.run_outpatient_browser` with Playwright Chromium or TEST_BROWSER_CHANNEL set to msedge. Leave port 8443 free.

### Local verification record

| Check | Outcome |
| --- | --- |
| Complete backend suite | 307 passed, 1 PostgreSQL-only skip |
| Migrated PostgreSQL 18 | 35 passed across scheduling and outpatient qualification, including the concurrent reservation race |
| Headless Edge | Passed role change, cross-tab sign-out, waitlisting, booking, reload, mobile width, role-scoped display and urgent acknowledgement. The browser harness rejected non-loopback requests. |
| Recovery | Rotated a synthetic encrypted value, restored an encrypted SQLite snapshot and separately restored an encrypted PostgreSQL 18 custom dump into a fresh database. Rejected an unrelated backup key and verified the restored marker and migration version. |
| Integration boundaries | Synthetic markers excluded from routine log fields and schedule exports. Unapproved AI and Sheets adapter checks passed. No real identity provider, FHIR server or hospital connectivity was tested. |

The existing backend suite emits a deprecated Google generative AI SDK warning. The standalone training launcher skips initialization of those provider clients.
