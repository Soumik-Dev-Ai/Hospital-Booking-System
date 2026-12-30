# Aurelis | SDE internship interview guide

Use the short answers to rehearse. Use the implementation notes when someone asks how you know. All numbers below come from completed **local synthetic tests**. The [verification manifest](phase5/verification.json) records a particular working tree, test environment and run. The live demo can differ from that snapshot.

## A 30-second introduction

> I built a healthcare booking platform with four web interfaces and a shared FastAPI backend. The interesting engineering problems were keeping staff worklists responsive as the schedule grew and preventing two patients from claiming the same slot. In an eight-user test with 10,000 visits, I reduced admin worklist p95 from about 2.46 seconds to 175 milliseconds. I also tested eight people requesting one slot at the same time. One succeeded, and seven got conflicts. I used synthetic data throughout.

## Three defensible résumé bullets

- Built four portals with a shared async FastAPI backend, JWT role checks and audit logging. Verified backend behavior with 361 passing pytest cases.
- Reduced admin worklist p95 by 93% in an eight-user benchmark with 10,000 synthetic visits by consolidating SQL queries and preparing pooled connections at startup.
- Verified zero lost or duplicate bookings in a 3,081-request synthetic workload plus an eight-way slot race using PostgreSQL locks, constraints and idempotent retries.

The XYZ structure gives each bullet a result, evidence and an implementation. Be ready to explain which part you personally implemented or validated.

## 1. Four portals and 361 passing backend tests

### What to say

> A patient should see their own bookings, a doctor should see their assigned visits, and an administrator needs a broader worklist. I kept the interfaces separate and enforced permissions in the API. For example, a doctor can be signed in and still receive a 403 for another doctor's appointment. I checked these boundaries with backend tests and separately exercised the built portals in a browser.

### Walk through one request

1. **Route the user.** The public site and admin portal use Next.js static exports. Patient and doctor portals are React applications built with Vite. The [build scripts](../frontend/package.json) assemble the four outputs. [Vercel rewrites](../frontend/vercel.json) send frontend paths such as `/doctor` to the corresponding app. The apps call a shared API. One frontend domain does not imply a single backend process.
2. **Authenticate the caller.** After sign-in, the client sends a bearer token. [FastAPI dependencies](../backend/core/security.py) verify the JWT, including expiry, and check revocation. Claims include the subject, role and token ID. A clinician token can also carry a doctor ID. A JWT signature protects the integrity of claims. Keep medical details out of the token.
3. **Authorize the operation and the record.** A role check answers whether the caller may use a route. An ownership check answers whether they may access this specific record. [Doctor routes](../backend/api/doctor.py) resolve the clinician identity and check appointment ownership for ordinary clinicians. [Patient routes](../backend/api/patient.py) resolve the patient from the authenticated identity. The [admin worklist](../backend/api/worklist.py) requires admin authorization. Hiding a button alone would leave the API callable.
4. **Record a sensitive action.** Booking creates a `BOOK_APPOINTMENT` audit entry in the same transaction as the appointment. A failed transaction rolls both back. [CSV exports](../backend/api/export.py) commit an access audit entry before streaming. An export entry records access, even if the download later disconnects.

**Why async?** While one handler awaits PostgreSQL, the event loop can advance other requests. This improves how the server handles waiting. The database pool still caps concurrent connections and locks still serialize conflicting writes. Async alone cannot prevent a booking race.

### How to defend the count

| Evidence | What it establishes |
|---|---|
| [Recorded pytest run](phase5/verification.json) | 361 backend cases passed and two were skipped in the default suite. This is a suite-wide count, including tests beyond authentication. |
| [PostgreSQL scheduling tests](../backend/tests/test_phase1_scheduling.py) and [hardening tests](../backend/tests/test_hardening.py) | The overlapping PostgreSQL suite passed 90 cases, including same-slot contention and connection recycling. Adding 90 to 361 would double-count tests. |
| [Role tests](../backend/tests/test_role_separation.py) and [browser workflow](../backend/tests/run_phase5_playwright_e2e.py) | Token claims, role boundaries and the built UI were checked at different layers. The browser run covered sign-in, booking, live refresh, retries and keyboard paging. |

**Likely follow-up — What does 361 tell you about quality?** It counts passing cases at the recorded revision. It gives no line-coverage percentage or guarantee about untested behavior. Give one negative example, such as a doctor denied the admin list, and one positive example, such as a patient successfully booking an available slot. The two database-specific skips mattered because SQLite and PostgreSQL handle contention differently.

## 2. A 93% reduction in admin worklist p95

### What to say

> The old dashboard fetched every page even though staff needed only the first screen. I moved filtering and paging to the server, then measured the remaining cost of opening a worklist concurrently. I reduced a populated page from four SQL statements to one, and moved connection setup into startup. In the recorded eight-user comparison, p95 fell from 2,464.22 to 174.67 milliseconds. The trade-off was about 1.28 seconds of startup work.

### Separate the three measurements

**A. Browser requests.** The [original recheck](System_Efficiency_Recheck.md) modeled three lists with 10,000 rows each, fetched 100 at a time. That is 3 × 100 page requests plus four other reads, or 304 estimated reads. The [new loader](../frontend/admin/src/lib/backend.ts) requests a worklist page and the two catalogues. The [mocked helper test](../frontend/scripts/test-clinic.cjs) limits an initial load to three fetches. This is a request-count comparison, separate from server latency.

**B. Database work.** Earlier page assembly read a count, page IDs, details and linked patients separately. The [current query](../backend/api/worklist.py) does the following.

- Apply date, service and patient filters. Order by a date and a unique ID so equal dates have a stable tie-breaker.
- Select up to 50 keys before joining details. Link records by patient ID and project only the fields the response needs.
- Include an independent count in the same SQL statement. A populated page sees one database snapshot. An empty page needs a separate count because there is no row carrying the total.
- Verify the statement count with SQLAlchemy's execution event in `test_populated_worklist_page_uses_one_statement` in the [regression suite](../backend/tests/test_hardening.py). Four to one means 75% fewer statements for this operation. One statement can still involve several scans or joins.

[Composite indexes](../backend/alembic/versions/0006_staff_worklists.py) support ordering by date and ID. The saved query plans cover the key scans only. Deep offsets, counting matching rows and updates between pages can still cost time or change page membership. For much deeper lists, consider cursor pagination using the last date and ID. That trades direct jumps to arbitrary page numbers for more predictable sequential access.

**C. Connection and session setup.** [Web startup](../backend/core/readiness.py) prepares connections before admitting requests. The [pool](../backend/core/database.py) caps each process at ten connections. In the [comparison](phase5/pool-comparison.json), two runs each prepared four, eight or ten connections. With ten, the two eight-station p95 values were 210 and 177 ms. The default run measured 175 ms. The ten-connection configurations spent about 1.19–1.28 seconds preparing the web process. Multiple replicas multiply the database budget.

The benchmark also ran with optional Redis deliberately unavailable. [Redis probing](../backend/core/redis_client.py) shares an in-flight check and limits the development and test wait. Production requires the shared revocation store. The comparison reflects several changes and variable host load. Both timed worklist versions already returned 50-row pages. It would be misleading to attribute all 93% to pagination, an index or pooling in isolation.

### Reconstruct the measurement

The [staff runner](../backend/tests/run_staff_scale.py) generated 10,000 patients, 10,000 visits and 10,000 service records in a disposable PostgreSQL database. It sent concurrent authenticated requests to `GET /api/admin/worklist?scope=all` from one simulated network address. The timer used `time.perf_counter()` around the full HTTPX call through the in-process ASGI app, including middleware, database work and response serialization. Browser rendering and public network latency were outside the timer.

| Metric | [Earlier trial](phase5/before.json) | [Default trial](phase5/staff.json) |
|---|---:|---:|
| Eight concurrent admin requests, p95 | 2,464.22 ms | 174.67 ms |
| Sixteen concurrent admin requests, p95 | 216.33 ms | 242.30 ms |
| Public catalogue and clock requests, p95 | 476.73 ms | 74.53 ms |

```text
Reduction = (baseline − final) / baseline × 100
          = (2,464.22 − 174.67) / 2,464.22 × 100
          = 92.91%, rounded to 93%
```

**Why p95?** It describes slower requests that an average can hide. The runner sorts timings and takes rank `ceil(0.95 × n)`. With eight samples the rank is eight, so this p95 equals the slowest response. The 16-user group followed the initial burst and was slightly slower in the final comparison. Quote the eight-user result specifically. A stronger follow-up experiment would alternate versions on the same isolated host, measure cold and warm starts separately and collect hundreds of samples at each concurrency level.

The final staff run also checked 844 responses, including all 200 pages of each admin list. Each list produced 10,000 distinct IDs. The runner verified that the people attached to visits and service records matched the patient IDs on those rows. Faster paging is only useful if staff still see the correct records.

## 3. Booking correctness under 3,081 mixed requests

### What to say

> I separated two problems. Two different patients might compete for the same slot, or one patient might retry after a lost response. For competing patients I locked the relevant rows and enforced scheduling constraints in PostgreSQL. For retries I used a patient-scoped request ID. Then I checked the stored appointments and occupied slots against the successful responses. Each accelerated test had 3,081 mixed requests. A separate eight-way race produced one booking and seven expected conflicts.

### Walk through the race

Imagine two patients selecting the same 10 a.m. slot after both saw it available. A plain read followed by a write leaves a window in which both callers can see the same free slot. Availability displayed in the UI is only a snapshot.

| Step | Patient A | Patient B |
|---|---|---|
| Start | Locks their patient row and checks for a replay | Does the same for a different patient row |
| Claim | Acquires the relevant doctor and slot locks first | Waits for the shared lock |
| Commit | Marks the slot booked and commits the appointment, audit event and pending actions | Resumes and checks the current slot state |
| Response | HTTP 201 Created | HTTP 409 Conflict because the slot is now occupied |

The [booking handler](../backend/api/patient.py) and [scheduling service](../backend/services/scheduling.py) use SQLAlchemy's `with_for_update()`, which requests PostgreSQL row locks. The lock lasts through the transaction. If the first transaction rolls back, the waiting caller can find the slot free. Locking the doctor can also serialize bookings for different times with the same clinician. Measure contention before narrowing that lock.

**Why add database constraints?** The [scheduling migration](../backend/alembic/versions/0004_phase1_scheduling.py) enforces uniqueness for an active doctor and start time. Equal starts are only one type of clash. PostgreSQL exclusion constraints also reject overlapping intervals for a doctor, patient or applicable shared resource. A 10:00–10:30 appointment overlaps 10:15–10:45. A 10:30 start is adjacent and allowed by the half-open interval rule. The application can roll back a conflicting insert and return HTTP 409.

**What if the first response is lost?** When the client sends a request ID, the handler checks the patient and ID together. A matching payload fingerprint returns the original appointment. Reusing the ID with changed details returns 409. This requires the client to reuse the same ID on a retry. [The retry test](../backend/tests/test_phase1_scheduling.py) checks both behaviors. The eight-patient race tests a different failure mode.

**What if delivery fails?** Pending work is written in the booking transaction. A [delivery worker](../backend/services/booking_delivery.py) claims work with a lease and can retry it later. The benchmark substitutes a counting sink for external delivery. Real providers may need their own idempotency keys and reconciliation if a response is lost after they accept a request.

### Account for every request

The [accelerated runner](../backend/tests/run_phase3_load.py) seeds 500 synthetic patients and 150 closed visits. It uses real PostgreSQL transactions, injects test identities and simulates delivery. It runs the scheduled bursts without waiting a minute between them. Each of the [first](phase5/accelerated.json) and [repeat](phase5/accelerated-repeat.json) runs produced the following counts.

| Profile | Reads | CSV exports | Booking requests | Total |
|---|---:|---:|---:|---:|
| Peak, 8 stations | 480 | 12 | 60 | 552 |
| Double load, 16 stations | 240 | 3 | 30 | 273 |
| Simulated shift, 4 stations | 1,920 | 96 | 240 | 2,256 |
| **Per run** | **2,640** | **111** | **330** | **3,081** |

The reads covered overview, history, staff search and appointment lists. The separate contention test submitted eight simultaneous requests for one slot before the measured profiles. Exactly one succeeded. That explains **330 + 1 = 331 confirmations**. The seven expected conflicts were outside the 3,081 requests. These figures are request counts, not requests per second.

### How zero lost or duplicate bookings was checked

1. Collect the appointment IDs returned by successful writes. Compare that set with the database's non-completed appointments for this fixture. The symmetric difference was empty, so there were no missing or extra IDs.
2. Verify that 331 confirmations matched 331 occupied slots. Count repeated active slot IDs. The result was zero.
3. Compare simulated delivery IDs with confirmations and check for repeated actions. All 331 matched. Each profile ended with zero sampled pending actions.
4. Verify all 150 historical visits stayed closed. The paged worklist returned 481 rows and 481 distinct IDs, matching 150 + 331.

A successful status code alone cannot establish correctness. Comparing IDs catches a missing booking even when an unrelated extra row makes the total look right. The result is evidence for the tested workload. It cannot establish a zero failure rate under every possible interleaving.

## Verify the figures before an interview

Run this Python snippet from the repository root, or paste it into a Python shell there. It reads only local aggregate JSON files. It needs no credentials, network or database. It checks the saved figures and file digests without rerunning the application. For isolated test setup, see the [Phase 5 runbook](Phase_5_Verification.md).

```python
import hashlib
import json
from pathlib import Path

folder = Path("docs/phase5")

def load(name):
    return json.loads((folder / name).read_text(encoding="utf-8"))

manifest = load("verification.json")
for name in ("before.json", "staff.json", "accelerated.json", "accelerated-repeat.json"):
    digest = hashlib.sha256((folder / name).read_bytes()).hexdigest()
    assert digest == manifest["sha256"][name]
print(manifest["backend"]["default"])
before = load("before.json")["shared_repeat"]["timings_ms"]["admin_8"]
after = load("staff.json")["timings_ms"]["admin_8"]
assert before["n"] == after["n"] == 8
print("Admin p95 reduction", round(100 * (1 - after["p95"] / before["p95"]), 2), "%")

for name in ("accelerated.json", "accelerated-repeat.json"):
    run = load(name)
    profiles = list(run["profiles"].values())
    assert sum(p["requests"] for p in profiles) == 3081
    assert sum(p["timings_ms"]["booking"]["n"] for p in profiles) == 330
    assert all(not p["errors"] for p in profiles)
    assert run["collision"] == [201] + [409] * 7
    result = run["integrity"]
    assert result["confirmed"] == result["occupied"] == result["delivered"] == 331
    assert result["worklist_rows"] == result["worklist_unique"] == 481
    assert result["closed_visit_count"] == 150
    assert all(result[key] == 0 for key in (
        "lost_or_extra", "duplicate_active_slots", "duplicate_actions", "delivery_mismatch"
    ))
    print(name, "passed the saved booking checks")
```

## Last-minute practice

- **What was the hardest bug to reason about?** Walk through two people trying to book one slot, then explain how a retry after a timeout differs.
- **Which result would you qualify first?** The latency reduction. State the endpoint, eight-request sample, local database and cost moved to startup.
- **What would you test before deployment?** Repeat the latency experiment across multiple replicas with a representative broker and network. Test worker restarts, provider retries and the hospital's approved downtime procedure. The saved numbers contain no live patient traffic or clinical sign-off.
