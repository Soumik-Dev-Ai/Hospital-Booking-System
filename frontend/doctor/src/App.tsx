import { useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import Background from "./components/Background";
import Header from "./components/Header";
import AppointmentsHub from "./components/AppointmentsHub";
import ActionsDesk from "./components/ActionsDesk";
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
    refresh,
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
        {error && (
          <div className="mb-6 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-amber/35 bg-amber/10 px-5 py-3.5 text-sm text-alabaster">
            <span>{error}</span>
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
        <StaffAuthGate onAuthenticated={setSession} />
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
