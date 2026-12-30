import { initialWindow, PAGE_SIZE, type StaffWindow } from "../../clinic";
import { useState } from "react";
import { lazy, Suspense } from "react";
import { AnimatePresence, motion } from "framer-motion";
import Background from "./components/Background";
import Header from "./components/Header";
const AppointmentsHub = lazy(() => import("./components/AppointmentsHub"));
const ActionsDesk = lazy(() => import("./components/ActionsDesk"));
import PatientModal from "./components/PatientModal";
import { DoctorFeatureDock } from "./components/DoctorFeatureDock";
import { StaffAuthGate } from "./components/StaffAuthGate";
import { TransitionDissolve } from "./components/TransitionDissolve";
import { getStoredSession, logoutSession, type StoredSession } from "./lib/api";
import {
  ToastStack,
  WorkspaceProvider,
  useWorkspace,
  type ActionIntent,
  type TabId,
} from "./lib/store";

function Workspace({ onLogout }: { onLogout: () => void }) {
  const {
    patients,
    appointments,
    loading,
    error,
    connected,
    refresh, filter,selectWindow,total,today,
    patientById,
    pushToast,
  } = useWorkspace();

  const [tab, setTab] = useState<TabId>("schedule");
  const [selected, setSelected] = useState<{
    patientId: string;
    appointmentId: string;
  } | null>(null);
  const [intent, setIntent] = useState<ActionIntent | null>(null);

  const openPatient = (p: { id: string }, a: { id: string }) =>
    setSelected({ patientId: p.id, appointmentId: a.id });

  const runAction = (mode: ActionIntent["mode"], patientId: string) => {
    const p = patientById(patientId);
    pushToast({
      title:
        mode === "prescription"
          ? "Prescription desk opened"
          : "Checklist builder opened",
      body: p ? `${p.name} · ${p.id}` : patientId,
      tone: "info",
    });
    setIntent({ mode, patientId });
    setSelected(null);
    setTab("actions");
  };

  const patient = selected ? patients.find((p) => p.id === selected.patientId) : null;
  const appointment = selected
    ? appointments.find((a) => a.id === selected.appointmentId)
    : null;

  return (
    <div className="min-h-screen">
      <Background />
      <Header tab={tab} onTab={setTab} onLogout={onLogout} />

      <main className="mx-auto w-full max-w-[88rem] px-4 pt-28 pb-28 sm:px-6">
        {tab==="schedule" && <nav aria-label="Schedule pages" className="mb-5 flex flex-wrap items-center gap-3 rounded-2xl border border-white/20 bg-black/30 p-4 text-sm text-white">
          <select className="min-h-11 rounded-xl bg-white px-3 text-black" aria-label="Schedule range" value={filter.scope}
            onChange={e=>selectWindow({...filter,scope:e.target.value as StaffWindow["scope"],page:1})}>
            <option value="day">One day</option><option value="week">Seven days</option>
            <option value="open">All open, including overdue</option><option value="all">All dates</option>
          </select>
          {(filter.scope==="day"||filter.scope==="week") && <label>From <input type="date" aria-label="Clinic start date"
            className="min-h-11 rounded-xl bg-white px-3 text-black" value={filter.day||today}
            onChange={e=>selectWindow({...filter,day:e.target.value,page:1})}/></label>}
          <button className="min-h-11 underline" onClick={()=>selectWindow({...initialWindow,scope:"day"})}>Today</button>
          <button className="min-h-11 px-3 disabled:opacity-50" disabled={loading||filter.page===1}
            onClick={()=>selectWindow({...filter,page:filter.page-1})}>Previous</button>
          <span role="status">{loading ? "Loading…" : error ? "Unavailable" : "Page "+filter.page+" of "+Math.max(1,Math.ceil(total/PAGE_SIZE))+" · "+total+" visits"}</span>
          <button className="min-h-11 px-3 disabled:opacity-50" disabled={loading||filter.page*PAGE_SIZE>=total}
            onClick={()=>selectWindow({...filter,page:filter.page+1})}>Next</button>
          <p className="w-full text-xs">Schedules, actions and totals use this page. Select all dates for history.</p>
        </nav>}
        {error && (
          <div className="mb-6 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-amber/35 bg-amber/10 px-5 py-3.5 text-sm text-alabaster">
            <span role="alert">{error}</span>
            <button
              type="button"
              onClick={() => void refresh()}
              className="btn-gold min-h-[44px] px-4 py-2 text-xs uppercase tracking-[0.14em]"
            >
              Retry sync
            </button>
          </div>
        )}

        {tab === "schedule" && (
          <DoctorFeatureDock
            appointments={appointments}
            connected={connected}
            onRefresh={refresh}
            onToast={(message) => pushToast({ title: message, tone: "success" })}
          />
        )}

        {loading && appointments.length === 0 && !error ? (
          <div className="space-y-4">
            <div className="h-44 animate-pulse rounded-3xl bg-white/5" />
            <div className="grid gap-4 md:grid-cols-2">
              <div className="h-44 animate-pulse rounded-3xl bg-white/5" />
              <div className="h-44 animate-pulse rounded-3xl bg-white/5" />
            </div>
          </div>
        ) : (
          <Suspense fallback={<p role="status">Loading workspace…</p>}>
          <AnimatePresence mode="wait">
            {tab === "schedule" ? (
              <motion.div
                key="schedule"
                initial={{ opacity: 0, y: 22, filter: "blur(8px)" }}
                animate={{ opacity: 1, y: 0, filter: "blur(0px)" }}
                exit={{ opacity: 0, y: -16, filter: "blur(8px)" }}
                transition={{ duration: 0.38, ease: [0.22, 1, 0.36, 1] }}
              >
                <AppointmentsHub onOpen={openPatient} />
              </motion.div>
            ) : (
              <motion.div
                key="actions"
                initial={{ opacity: 0, y: 22, filter: "blur(8px)" }}
                animate={{ opacity: 1, y: 0, filter: "blur(0px)" }}
                exit={{ opacity: 0, y: -16, filter: "blur(8px)" }}
                transition={{ duration: 0.38, ease: [0.22, 1, 0.36, 1] }}
              >
                <ActionsDesk intent={intent} />
              </motion.div>
            )}
          </AnimatePresence>
          </Suspense>
        )}
      </main>

      <AnimatePresence>
        {patient && appointment && (
          <PatientModal
            patient={patient}
            appointment={appointment}
            onClose={() => setSelected(null)}
            onAction={runAction}
          />
        )}
      </AnimatePresence>

      <ToastStack />
    </div>
  );
}

export default function App() {
  const [session, setSession] = useState<StoredSession | null>(() => getStoredSession());

  if (!session) {
    return (
      <>
        <TransitionDissolve />
        <main><StaffAuthGate onAuthenticated={setSession} /></main>
      </>
    );
  }

  if (session.user.role !== "doctor" && session.user.role !== "admin") {
    return (
      <div className="flex min-h-screen items-center justify-center bg-forest-950 px-4 text-alabaster">
        <TransitionDissolve />
        <div className="glass-strong w-full max-w-md rounded-3xl p-8 text-center">
          <p className="text-[11px] font-bold uppercase tracking-[0.26em] text-gold">
            Staff Only Workspace
          </p>
          <h1 className="mt-3 font-display text-2xl text-alabaster">
            Signed in as {session.user.role}
          </h1>
          <p className="mt-2 text-sm text-sage">
            Clinical physician console requires a doctor or admin account.
          </p>
          <div className="mt-6 flex flex-wrap justify-center gap-3">
            <a href="/patient/" className="btn-gold min-h-[44px] px-5 text-xs uppercase tracking-[0.14em]">
              Open Patient Portal
            </a>
            <button
              type="button"
              onClick={async () => {
                await logoutSession();
                setSession(null);
              }}
              className="btn-ghost min-h-[44px] px-5 text-xs uppercase tracking-[0.14em]"
            >
              Sign Out
            </button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <WorkspaceProvider
      session={session}
      onUnauthorized={() => setSession(null)}
    >
      <TransitionDissolve />
      <Workspace onLogout={() => setSession(null)} />
    </WorkspaceProvider>
  );
}
