import { lazy, Suspense } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { useCallback, useEffect, useRef, useState } from "react";
import Background from "./components/Background";
import Header, { type NavView } from "./components/Header";
import { SetPasswordBanner } from "./components/SetPasswordBanner";
import { PatientFeatureDock } from "./components/PatientFeatureDock";
import { PatientAuthGate } from "./components/PatientAuthGate";
import type { HubStats } from "./components/AppointmentsHub";
const AppointmentsHub = lazy(() => import("./components/AppointmentsHub"));
const BookingFlow = lazy(() => import("./components/BookingFlow"));
const RecordsView = lazy(() => import("./components/RecordsView"));
import { Icon } from "./components/Icons";
import { TransitionDissolve } from "./components/TransitionDissolve";
import { ApiError, getStoredSession, logoutSession, type StoredSession } from "./lib/api";
import {
  cancelAppointment,
  fetchTasks, fetchPatientBundle, fetchHistory, fetchRecords,
  fetchPatientCatalog,
  rescheduleAppointment,
  submitChecklist as apiSubmitChecklist,
} from "./lib/backend";
import { useLiveUpdates, type LiveEvent } from "./lib/useLiveUpdates";
import type {
  Appointment,
  Checklist,
  ClinicalService,
  Doctor,
  Patient,
  Prescription,
  ServiceRecord,
} from "./data/mock";

type View = NavView | "booking";
type RecordsFocus = { tab: "prescriptions" | "records"; id: string } | null;

const pageMotion = {
  initial: { opacity: 0, y: 26, filter: "blur(7px)" },
  animate: {
    opacity: 1,
    y: 0,
    filter: "blur(0px)",
    transition: { duration: 0.55, ease: [0.22, 1, 0.36, 1] as const },
  },
  exit: {
    opacity: 0,
    y: -16,
    filter: "blur(7px)",
    transition: { duration: 0.3, ease: "easeIn" as const },
  },
};

function defaultProfileFromSession(session: StoredSession): Patient {
  const name = session.user.fullName || "Aurelis Member";
  const parts = name.trim().split(/\s+/);
  return {
    id: session.user.id,
    name,
    firstName: parts[0] || "Member",
    age: 0,
    initials: parts.slice(0, 2).map((p) => p[0]?.toUpperCase() || "").join("") || "PT",
    plan: "Concierge Member",
    memberSince: String(new Date().getFullYear()),
    bloodType: "On file",
    email: session.user.email,
    concierge: { name: "Aurelis Concierge Desk", phone: "+1 (800) 555-0199" },
  };
}

export default function App() {
  const [session, setSession] = useState<StoredSession | null>(() => getStoredSession());
  const [view, setView] = useState<View>("hub");
  const [initialBooking, setInitialBooking] = useState<{ kind: "doctor" | "service" | null; id: string | null }>({
    kind: null,
    id: null,
  });

  const [profile, setProfile] = useState<Patient | null>(() =>
    session ? defaultProfileFromSession(session) : null
  );
  const [appointments, setAppointments] = useState<Appointment[]>([]);
  const [checklists, setChecklists] = useState<Checklist[]>([]);
  const [prescriptions, setPrescriptions] = useState<Prescription[]>([]);
  const [serviceRecords, setServiceRecords] = useState<ServiceRecord[]>([]);
  const [doctors, setDoctors] = useState<Doctor[]>([]);
  const [clinicalServices, setClinicalServices] = useState<ClinicalService[]>([]);

  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [highlightId, setHighlightId] = useState<string | null>(null);
  const [recordsFocus, setRecordsFocus] = useState<RecordsFocus>(null);
  const [liveEvents, setLiveEvents] = useState<LiveEvent[]>([]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    const kindParam = params.get("kind");
    const idParam = params.get("id");
    if (kindParam === "doctor" || kindParam === "service") {
      setInitialBooking({ kind: kindParam, id: idParam });
      setView("booking");
    }
  }, []);

  const portal = useRef<AbortController | null>(null);
  const older = useRef<AbortController | null>(null);
  const initialized = useRef(false);
  const [updated, setUpdated] = useState("");
  const [nextHistory, setNextHistory] = useState(0);
  const [rxCount, setRxCount] = useState(0);
  const [submitted, setSubmitted] = useState<Checklist[]>([]);
  const pinned = useRef<RecordsFocus>(null);
  const taskRequest = useRef<AbortController | null>(null);
  const [recordPage, setRecordPage] = useState(0);
  const [recordVersion, reloadRecords] = useState(0);
  const [moreRecords, setMoreRecords] = useState(false);
  const [recordStatus, setRecordStatus] = useState<"loading" | "ready" | "failed">("loading");
  const [recordsUpdated, setRecordsUpdated] = useState("");

  const loadPortal = useCallback(async (silent = false) => {
    if (getStoredSession()?.user.role !== "patient") return;
    if (silent && !initialized.current) return;
    portal.current?.abort();
    taskRequest.current?.abort();
    older.current?.abort();
    const { signal } = portal.current = new AbortController();
    if (!silent) setLoading(true);
    try {
      const [bundle, catalog] = await Promise.all([
        fetchPatientBundle(signal, silent), silent ? null : fetchPatientCatalog(signal),
      ]);
      if (signal.aborted) return;
      if (bundle.profile) setProfile(bundle.profile);
      setAppointments(bundle.appointments);
      setNextHistory(bundle.more ? 1 : 0);
      setChecklists(bundle.checklists);
      setRxCount(bundle.prescriptionCount);
      if (catalog) {
        setDoctors(catalog.doctors);
        setClinicalServices(catalog.clinicalServices);
      }
      initialized.current = true;
      setUpdated(new Date().toLocaleString());
      setLoadError(null);
    } catch (err) {
      if (signal.aborted) return;
      if (err instanceof ApiError && err.status === 401) {
        setSession(null);
        setProfile(null);
      } else {
        setLoadError(err instanceof Error ? err.message : "Unable to load your medical vault.");
      }
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  }, []);

  async function showOlderVisits() {
    older.current?.abort();
    const { signal } = older.current = new AbortController();
    try {
      const page = await fetchHistory(nextHistory, signal);
      if (signal.aborted) return;
      setAppointments(prev => [...prev, ...page.items.filter(row => !prev.some(a => a.id === row.id))]);
      setNextHistory(page.more ? nextHistory + 1 : 0);
    } catch {
      if (!signal.aborted) setLoadError("Older visits unavailable.");
    }
  }

  useEffect(() => {
    if (session?.user.role === "patient") void loadPortal();
    else {
      setAppointments([]); setChecklists([]); setPrescriptions([]); setServiceRecords([]);
      setUpdated(""); setRecordsUpdated(""); setLoadError(null); setRxCount(0);
      setLiveEvents([]); setRecordsFocus(null);
    }
    return () => {
      initialized.current = false;
      portal.current?.abort();
      taskRequest.current?.abort();
      older.current?.abort();
    };
  }, [session, loadPortal]);

  useEffect(() => {
    if (view !== "records" || !session || !updated) return;
    const controller = new AbortController();
    setRecordStatus("loading");
    fetchRecords(recordPage, controller.signal, pinned.current).then(page => {
      if (controller.signal.aborted) return;
      setServiceRecords(prev => recordPage ? [...prev, ...page.serviceRecords] : page.serviceRecords);
      setPrescriptions(prev => recordPage ? [...prev, ...page.prescriptions] : page.prescriptions);
      setSubmitted(prev => recordPage ? [...prev, ...page.submitted] : page.submitted);
      setMoreRecords(page.more);
      setRecordStatus("ready");
      setRecordsUpdated(new Date().toLocaleString());
    }).catch(() => {
      if (!controller.signal.aborted) setRecordStatus("failed");
    });
    return () => controller.abort();
  }, [view, session, recordPage, recordVersion, !!updated]);

  useEffect(() => {
    if (view !== "records" || !session) {
      pinned.current = null;
      setSubmitted([]);
      setRecordPage(0);
      setRecordStatus("loading");
    }
  }, [view, session]);

  const handleLiveEvent = useCallback((event: LiveEvent) => {
    setLiveEvents(prev => [event, ...prev].slice(0, 5));
    if (event.type.startsWith("checklist.") && initialized.current) {
      taskRequest.current?.abort();
      const { signal } = taskRequest.current = new AbortController();
      if (event.type === "checklist.submitted") {
        setRecordPage(0); reloadRecords(v => v + 1);
      }
      void fetchTasks(signal).then(tasks => {
        if (!signal.aborted) setChecklists(tasks);
      }).catch(() => {
        if (!signal.aborted) setLoadError("Checklist unavailable.");
      });
      return;
    }
    void loadPortal(true);
    if (event.type !== "appointment.created") {
      setRecordPage(0);
      reloadRecords(v => v + 1);
    }
  }, [loadPortal]);

  const { connected } = useLiveUpdates(session?.user.role === "patient", handleLiveEvent);

  const openPrescription = useCallback((rxId: string) => {
    pinned.current = { tab: "prescriptions", id: rxId };
    setRecordsFocus(pinned.current);
    setView("records");
  }, []);

  const openRecord = useCallback((recId: string) => {
    pinned.current = { tab: "records", id: recId };
    setRecordsFocus(pinned.current);
    setView("records");
  }, []);

  const clearRecordsFocus = useCallback(() => setRecordsFocus(null), []);

  if (!session) {
    return (
      <main>
        <TransitionDissolve />
        <PatientAuthGate
          onAuthenticated={(next) => {
            setSession(next);
            setProfile(defaultProfileFromSession(next));
          }}
        />
      </main>
    );
  }

  if (session.user.role !== "patient") {
    const dest = session.user.role === "doctor" ? "/doctor/" : "/admin/";
    return (
      <div className="flex min-h-screen items-center justify-center bg-alabaster-50 px-4 text-forest-950">
        <TransitionDissolve />
        <div className="w-full max-w-md rounded-3xl border border-forest-900/12 bg-white/85 p-8 text-center shadow-2xl backdrop-blur-xl">
          <p className="text-[11px] font-bold uppercase tracking-[0.26em] text-champagne-600">
            Session Role Notice
          </p>
          <h1 className="mt-3 font-serif text-2xl font-semibold text-forest-950">
            Signed in as {session.user.role}
          </h1>
          <p className="mt-2 text-sm text-forest-600">
            Patient portal access requires a patient account. Open your workspace or sign out below.
          </p>
          <div className="mt-6 flex flex-wrap justify-center gap-3">
            <a
              href={dest}
              className="inline-flex min-h-[44px] items-center rounded-full bg-forest-900 px-5 text-xs font-bold uppercase tracking-[0.14em] text-alabaster-50"
            >
              Open {session.user.role} workspace
            </a>
            <button
              type="button"
              onClick={async () => {
                await logoutSession();
                setSession(null);
              }}
              className="min-h-[44px] rounded-full border border-forest-900/15 px-5 text-xs font-bold uppercase tracking-[0.14em] text-forest-800"
            >
              Sign out
            </button>
          </div>
        </div>
      </div>
    );
  }

  const activeProfile = profile ?? defaultProfileFromSession(session);
  const upcoming = appointments
    .filter((a) => a.status === "confirmed")
    .sort((a, b) => a.dayOffset - b.dayOffset);

  const stats: HubStats = {
    next: upcoming[0],
    openChecklists: checklists.filter((c) => !c.submitted && c.items.some((i) => !i.done)).length,
    prescriptions: rxCount,
  };

  function handleBooked(apt: Appointment) {
    setAppointments((prev) => [apt, ...prev.filter((row) => row.id !== apt.id)]);
    setHighlightId(apt.id);
    setView("hub");
    void loadPortal(true);
  }

  async function handleCancelAppointment(id: string) {
    const updated = await cancelAppointment(id);
    setAppointments((prev) => prev.map((a) => (a.id === id ? updated : a)));
  }

  async function handleRescheduleAppointment(id: string, scheduledDate: string, timeSlot: string, slotId: string) {
    const updated = await rescheduleAppointment(id, scheduledDate, timeSlot, slotId);
    setAppointments((prev) => prev.map((a) => (a.id === id ? updated : a)));
  }

  function toggleChecklistItem(checklistId: string, itemIdx: number) {
    setChecklists((prev) =>
      prev.map((c) =>
        c.id === checklistId
          ? {
              ...c,
              items: c.items.map((it, i) =>
                i === itemIdx
                  ? { ...it, done: !it.done, value: it.done ? undefined : it.value }
                  : it
              ),
            }
          : c
      )
    );
  }

  function submitChecklistItem(checklistId: string, itemIdx: number, value: string) {
    setChecklists((prev) =>
      prev.map((c) =>
        c.id === checklistId
          ? {
              ...c,
              items: c.items.map((it, i) => (i === itemIdx ? { ...it, done: true, value } : it)),
            }
          : c
      )
    );
  }

  async function submitChecklist(checklistId: string) {
    const target = checklists.find((c) => c.id === checklistId);
    if (!target) return;
    await apiSubmitChecklist(
      checklistId,
      target.items.map((it) => ({
        id: it.id,
        value: it.value ?? "",
        done: Boolean(it.done),
      }))
    );
    setChecklists((prev) => prev.map((c) => (c.id === checklistId ? { ...c, submitted: true } : c)));
  }

  return (
    <div className="min-h-screen font-sans text-forest-950">
      <TransitionDissolve />
      <Background />
      <Header
        view={view}
        profileName={activeProfile.name}
        onNav={setView}
        onBook={() => setView("booking")}
        onLogout={() => {
          setSession(null);
          setView("hub");
          setProfile(null);
        }}
      />
      <SetPasswordBanner />

      <main className="relative z-10 mx-auto max-w-6xl px-4 pb-14 pt-28 md:px-6 md:pt-32">
        <PatientFeatureDock connected={connected} events={liveEvents} />

        {loadError && (
          <div className="mb-6 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-warn-border/40 bg-warn-bg px-5 py-3.5 text-sm text-warn-text">
            <span role="alert">{loadError} {updated && `Last updated ${updated}`}</span>
            <button
              type="button"
              onClick={() => void loadPortal()}
              className="min-h-[44px] rounded-full bg-forest-900 px-4 text-xs font-bold uppercase tracking-[0.14em] text-alabaster-50"
            >
              Retry sync
            </button>
          </div>
        )}

        {!updated && loadError ? null : !updated && loading ? (
          <div className="space-y-4 py-6">
            <div className="h-56 animate-pulse rounded-2xl bg-forest-900/10" />
            <div className="grid gap-4 md:grid-cols-2">
              <div className="h-44 animate-pulse rounded-2xl bg-forest-900/10" />
              <div className="h-44 animate-pulse rounded-2xl bg-forest-900/10" />
            </div>
          </div>
        ) : (
          <Suspense fallback={<p role="status">Loading workspace…</p>}>
          <AnimatePresence mode="wait">
            {view === "hub" && (
              <motion.div key="hub" {...pageMotion}>
                <AppointmentsHub
                  profile={activeProfile}
                  appointments={appointments}
                  stats={stats}
                  highlightId={highlightId}
                  onBook={() => setView("booking")}
                  onRecords={() => setView("records")}
                  onViewPrescription={openPrescription}
                  onViewRecord={openRecord}
                  onCancelAppointment={handleCancelAppointment}
                  onRescheduleAppointment={handleRescheduleAppointment}
                />
                {nextHistory > 0 && <button className="min-h-12 px-4 underline" onClick={showOlderVisits}>Load older visits</button>}
              </motion.div>
            )}

            {view === "booking" && (
              <motion.div key="booking" {...pageMotion}>
                <BookingFlow
                  doctors={doctors}
                  services={clinicalServices}
                  profile={activeProfile}
                  initialKind={initialBooking.kind}
                  initialId={initialBooking.id}
                  onBooked={handleBooked}
                />
              </motion.div>
            )}

            {view === "records" && (
              <motion.div key="records" {...pageMotion}>
                {recordStatus === "failed" ? (
                  <div role="alert">Medical records unavailable. {recordsUpdated && `Last updated ${recordsUpdated}`}
                    <button className="min-h-12 px-4 underline" onClick={() => reloadRecords(v => v + 1)}>Retry records</button>
                  </div>
                ) : recordStatus === "loading" && !recordPage ? <p role="status">Loading records…</p> : <>
                <RecordsView
                  checklists={[...checklists, ...submitted.filter(c => !checklists.some(active => active.id === c.id))]}
                  prescriptions={prescriptions}
                  records={serviceRecords}
                  onToggleItem={toggleChecklistItem}
                  onSubmitItem={submitChecklistItem}
                  onSubmitChecklist={submitChecklist}
                  focusTab={recordsFocus?.tab ?? null}
                  focusId={recordsFocus?.id ?? null}
                  onFocusConsumed={clearRecordsFocus}
                />
                {moreRecords && <button disabled={recordStatus === "loading"} className="min-h-12 px-4 underline"
                  onClick={() => setRecordPage(p => p + 1)}>Load older records</button>}
                </>}
              </motion.div>
            )}
          </AnimatePresence>
          </Suspense>
        )}
      </main>

      <footer className="relative z-10 mx-auto max-w-6xl px-4 pb-10 md:px-6">
        <div className="flex flex-col items-center justify-between gap-4 rounded-2xl border border-white/60 bg-alabaster-200/45 px-6 py-5 backdrop-blur-xl md:flex-row">
          <div className="flex items-center gap-3.5">
            <div className="grid h-10 w-10 place-items-center rounded-full bg-gradient-to-br from-champagne-300 to-champagne-500 text-forest-950 shadow-md ring-1 ring-champagne-600/20">
              <Icon name="phone" size={15} />
            </div>
            <div>
              <p className="text-[10px] font-semibold uppercase tracking-[0.22em] text-forest-500">
                24/7 Care Concierge
              </p>
              <p className="mt-0.5 text-[13px] font-semibold text-forest-900">
                {activeProfile.concierge.name} · {activeProfile.concierge.phone}
              </p>
            </div>
          </div>
          <div className="flex items-center gap-3 text-[11px] font-semibold uppercase tracking-[0.18em] text-forest-400">
            <span className="flex items-center gap-1.5">
              <Icon name="shield" size={13} className="text-forest-500" />
              HIPAA-compliant vault
            </span>
            <span className="h-3 w-px bg-forest-900/15" />
            <span>Aurelis Health</span>
          </div>
        </div>
      </footer>
    </div>
  );
}
