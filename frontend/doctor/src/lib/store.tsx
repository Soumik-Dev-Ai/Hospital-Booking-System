import { initialWindow, PAGE_SIZE, type StaffWindow } from "../../../clinic";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { AnimatePresence, motion } from "framer-motion";
import { AlertTriangle, CheckCircle2, Info } from "lucide-react";
import type {
  Appointment,
  Checklist,
  ChecklistItem,
  DoctorProfile,
  Medication,
  Patient,
  Prescription,
} from "./mock";
import { cn } from "../utils/cn";
import { ApiError, type StoredSession } from "./api";
import {
  assignChecklistApi,
  fetchDoctorBundle,
  issuePrescriptionApi,
} from "./backend";
import { useLiveUpdates } from "./useLiveUpdates";

export type TabId = "schedule" | "actions";

export interface ActionIntent {
  mode: "prescription" | "checklist";
  patientId: string;
}

export interface Toast {
  id: number;
  title: string;
  body?: string;
  tone: "success" | "warn" | "info";
}

interface WorkspaceValue {
  doctor: DoctorProfile;
  role: "doctor" | "admin";
  patients: Patient[];
  appointments: Appointment[];
  checklists: Checklist[];
  prescriptions: Prescription[];
  toasts: Toast[];
  loading: boolean;
  error: string | null;
  connected: boolean;
  refresh: () => Promise<void>;
  filter: StaffWindow;
  selectWindow: (value: StaffWindow) => void;
  total: number;
  today: string;
  patientById: (id: string) => Patient | undefined;
  pushToast: (t: Omit<Toast, "id">) => void;
  dismissToast: (id: number) => void;
  assignChecklist: (
    patientId: string,
    data: { title: string; items: Omit<ChecklistItem, "id" | "done">[] }
  ) => Promise<void>;
  issuePrescription: (
    patientId: string,
    data: {
      fileName: string;
      medications: Omit<Medication, "id">[];
      notes?: string;
    }
  ) => Promise<Prescription>;
}

const WorkspaceCtx = createContext<WorkspaceValue | null>(null);
const uid = () => Math.random().toString(36).slice(2, 9);

export function WorkspaceProvider({
  session,
  onUnauthorized,
  children,
}: {
  session: StoredSession;
  onUnauthorized: () => void;
  children: ReactNode;
}) {
  const [doctor, setDoctor] = useState<DoctorProfile>(() => ({
    name: session.user.fullName || "Attending Physician",
    title: session.user.role === "admin" ? "Director" : "MD",
    specialty: "Concierge Medicine",
    clinic: "Aurelis Clinical Suite",
    hue: 155,
  }));
  const [patients, setPatients] = useState<Patient[]>([]);
  const [appointments, setAppointments] = useState<Appointment[]>([]);
  const [checklists, setChecklists] = useState<Checklist[]>([]);
  const [prescriptions, setPrescriptions] = useState<Prescription[]>([]);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const toastId = useRef(0);

  const pushToast = useCallback((t: Omit<Toast, "id">) => {
    const id = ++toastId.current;
    setToasts((prev) => [...prev.slice(-3), { ...t, id }]);
    window.setTimeout(
      () => setToasts((prev) => prev.filter((x) => x.id !== id)),
      4600
    );
  }, []);

  const dismissToast = useCallback((id: number) => {
    setToasts((prev) => prev.filter((x) => x.id !== id));
  }, []);

  const revision = useRef(0);
  const request = useRef<AbortController | null>(null);
  const [filter, selectWindow] = useState(initialWindow);
  const [total,setTotal] = useState(0);
  const [today,setToday] = useState("");
  const lastSuccess = useRef("never");
  const refresh = useCallback(async () => {
    setError(null);
    const current = ++revision.current;
    request.current?.abort();
    const { signal } = request.current = new AbortController();
    try {
      const bundle = await fetchDoctorBundle(signal,filter);
      if (current !== revision.current) return;
      lastSuccess.current = new Date().toLocaleString();
      if (filter.page>1 && bundle.total <= (filter.page-1)*PAGE_SIZE) {
        selectWindow({...filter,page:Math.max(1,Math.ceil(bundle.total/PAGE_SIZE))});
        return;
      }
      setToday(bundle.today);
      setTotal(bundle.total);
      if (bundle.profile) setDoctor(bundle.profile);
      setAppointments(bundle.appointments);
      setPatients(bundle.patients);
    } catch (err) {
      if (current !== revision.current) return;
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setError(`Schedule unavailable. Last updated ${lastSuccess.current}. ${err instanceof Error ? err.message : ""}`);
    } finally {
      if (current === revision.current) setLoading(false);
    }
  }, [onUnauthorized,filter]);

  useEffect(() => {
    setLoading(true);
    setAppointments([]);
    setPatients([]);
    setTotal(0);
    void refresh();
    return () => { revision.current++; request.current?.abort(); };
  }, [refresh]);

  const { connected } = useLiveUpdates(true, (event) => {
    pushToast({
      title: "Portal Pusher update",
      body: String(event.type).replace(/\./g, " · "),
      tone: "info",
    });
    void refresh();
  });

  const patientById = useCallback(
    (id: string) => patients.find((p) => p.id === id),
    [patients]
  );

  const activeAppointmentForPatient = useCallback(
    (patientId: string) =>
      appointments.find((a) => a.patientId === patientId && a.status !== "cancelled") ??
      appointments.find((a) => a.patientId === patientId),
    [appointments]
  );

  const assignChecklist = useCallback<WorkspaceValue["assignChecklist"]>(
    async (patientId, data) => {
      const patient = patientById(patientId);
      const apt = activeAppointmentForPatient(patientId);
      if (!apt) {
        throw new Error("No appointment found for this patient.");
      }
      const res = await assignChecklistApi(apt.id, {
        title: data.title,
        assigned_for: doctor.name,
        items: data.items.map((i) => ({ label: i.label, required: i.required })),
      });
      const checklist: Checklist = {
        id: String(res.id ?? `CL-${uid()}`),
        patientId,
        title: data.title,
        status: "pending",
        assignedAt: new Date().toISOString(),
        updatedAt: null,
        items: data.items.map((i) => ({
          ...i,
          id: `CLI-${uid()}`,
          done: false,
        })),
      };
      setChecklists((prev) => [
        ...prev.filter((c) => c.patientId !== patientId),
        checklist,
      ]);
      pushToast({
        title: "Checklist assigned",
        body: patient ? `${data.title} · ${patient.name}` : data.title,
        tone: "success",
      });
    },
    [activeAppointmentForPatient, doctor.name, patientById, pushToast]
  );

  const issuePrescription = useCallback<WorkspaceValue["issuePrescription"]>(
    async (patientId, data) => {
      const patient = patientById(patientId);
      const apt = activeAppointmentForPatient(patientId);
      if (!apt) {
        throw new Error("No active appointment found for this patient.");
      }
      const primary = data.medications[0] ?? {
        name: data.fileName || "Clinical Prescription",
        dosage: "As directed",
        frequency: "1× daily",
        duration: "30 days",
      };
      const summaryMeds = data.medications
        .map((m) => `${m.name} (${m.dosage} ${m.frequency} for ${m.duration})`)
        .join("; ");
      const res = await issuePrescriptionApi(apt.id, {
        medication_name: primary.name,
        dosage: primary.dosage || "As directed",
        frequency: primary.frequency,
        duration: primary.duration,
        notes: [summaryMeds, data.notes].filter(Boolean).join(" — ") || undefined,
      });
      const rx: Prescription = {
        id: String(res.id ?? `RX-${uid()}`),
        patientId,
        fileName: data.fileName,
        medications: data.medications.map((m) => ({
          ...m,
          id: `RXM-${uid()}`,
        })),
        notes: data.notes,
        issuedAt: new Date().toISOString(),
        ref: `RX-${String(res.id ?? uid()).slice(0, 6).toUpperCase()}`,
      };
      setPrescriptions((prev) => [
        ...prev.filter((p) => p.patientId !== patientId),
        rx,
      ]);
      pushToast({
        title: "Prescription issued",
        body: patient ? `${patient.name} · ${primary.name}` : primary.name,
        tone: "success",
      });
      return rx;
    },
    [activeAppointmentForPatient, patientById, pushToast]
  );

  const value: WorkspaceValue = {
    doctor,
    role: session.user.role === "admin" ? "admin" : "doctor",
    patients,
    appointments,
    checklists,
    prescriptions,
    toasts,
    loading,
    error,
    connected,
    refresh, filter, selectWindow, total, today,
    patientById,
    pushToast,
    dismissToast,
    assignChecklist,
    issuePrescription,
  };

  return <WorkspaceCtx.Provider value={value}>{children}</WorkspaceCtx.Provider>;
}

export function useWorkspace() {
  const ctx = useContext(WorkspaceCtx);
  if (!ctx) throw new Error("useWorkspace must be used inside WorkspaceProvider");
  return ctx;
}

const TOAST_ICONS = {
  success: <CheckCircle2 size={17} className="text-mint" />,
  warn: <AlertTriangle size={17} className="text-amber" />,
  info: <Info size={17} className="text-gold-soft" />,
};

export function ToastStack() {
  const { toasts, dismissToast } = useWorkspace();
  return (
    <div className="pointer-events-none fixed right-5 bottom-5 z-[80] flex w-[min(360px,calc(100vw-2.5rem))] flex-col gap-3">
      <AnimatePresence>
        {toasts.map((t) => (
          <motion.button
            key={t.id}
            layout
            initial={{ opacity: 0, y: 26, scale: 0.94 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, x: 48, scale: 0.94 }}
            transition={{ type: "spring", stiffness: 420, damping: 32 }}
            onClick={() => dismissToast(t.id)}
            className="glass-strong pointer-events-auto flex items-start gap-3 rounded-2xl p-4 text-left"
          >
            <span
              className={cn(
                "mt-0.5 grid h-8 w-8 shrink-0 place-items-center rounded-full border",
                t.tone === "success" && "border-mint/25 bg-mint/10",
                t.tone === "warn" && "border-amber/25 bg-amber/10",
                t.tone === "info" && "border-gold/25 bg-gold/10"
              )}
            >
              {TOAST_ICONS[t.tone]}
            </span>
            <span className="flex-1">
              <span className="block text-[13px] font-semibold text-alabaster">
                {t.title}
              </span>
              {t.body && <span className="mt-0.5 block text-xs text-sage">{t.body}</span>}
            </span>
          </motion.button>
        ))}
      </AnimatePresence>
    </div>
  );
}
