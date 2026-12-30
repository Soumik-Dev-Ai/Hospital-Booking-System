"use client";

import { useEffect, useMemo, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  apiFetch,
  getStoredSession,
  fetchLiveSystemHealth,
  fetchLiveAuditLogs,
  fetchLiveStaffUsers,
  createLiveStaffUser,
  deleteLiveStaffUser,
  fetchLiveDoctors,
  createLiveDoctor,
  deleteLiveDoctor,
  fetchLiveSettings,
  saveLiveSettings,
  overrideAppointment,
  forceCancelAppointment,
  downloadLiveAuditCsv,
  type LiveClinicSettings,
  type LiveSystemHealth,
  type LiveAuditLog,
} from "@/lib/api";

type QueueStats = { pending: number; exhausted: number; oldest_seconds: number };
type Operations = {
  jobs: { worker: { overdue: boolean }; daily: { overdue: boolean } };
  delivery: QueueStats;
  intake: QueueStats;
  slot_discrepancies: number;
};

function QueueHealth() {
  const [state,setState] = useState<Operations | null>(null);
  const [failed,setFailed] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    const {signal} = controller;
    let busy = false;
    async function check() {
      if (busy || document.hidden) return;
      busy = true;
      try {
        const data = await apiFetch<Operations>("/api/cron/operations",{signal});
        if (!signal.aborted) { setState(data); setFailed(false); }
      } catch {
        if (!signal.aborted) { setState(null); setFailed(true); }
      } finally { busy = false; }
    }
    void check();
    const timer = window.setInterval(check,60000);
    document.addEventListener("visibilitychange",check);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange",check);
    };
  },[]);
  if (!state) return <p role="status" className="col-span-full p-4">{failed ? "Queue status unavailable. Verify worker operation." : "Checking queues…"}</p>;
  const alert = state.jobs.worker.overdue || state.jobs.daily.overdue || state.slot_discrepancies > 0 ||
    [state.delivery,state.intake].some(q => q.exhausted > 0 || q.oldest_seconds > 120);
  return <section aria-label="Queue monitoring" role={alert ? "alert" : "status"}
    className={"col-span-full rounded-2xl border p-5 text-sm "+(alert ? "border-amber-500 bg-amber-50 text-amber-950" : "bg-white text-forest-900")}>
    <h4 className="mb-2 font-semibold">{state.jobs.worker.overdue ? "Worker heartbeat overdue" : "Worker heartbeat current"}</h4>
    <p>Daily job {state.jobs.daily.overdue ? "overdue":"current"} · {state.slot_discrepancies} slot discrepancies</p>
    {(["delivery","intake"] as const).map(key=><p key={key}>
      {key==="delivery"?"Delivery":"Intake"} · {state[key].pending} pending · {state[key].exhausted} exhausted · oldest {state[key].oldest_seconds}s
    </p>)}
    {alert && <p className="mt-2 font-semibold">Review the worker and pending actions before confirming delivery.</p>}
  </section>;
}

type Tab = "audit" | "health" | "settings" | "staff" | "doctors";

const pill = "inline-flex items-center rounded-full bg-forest-600/10 px-2.5 py-1 text-[10px] font-bold uppercase tracking-[0.14em] text-forest-700 ring-1 ring-forest-600/15";

export function OperationsSuite({ onToast }: { onToast: (message: string) => void }) {
  const [tab, setTab] = useState<Tab>("audit");
  const [filter, setFilter] = useState("all");
  const [loading, setLoading] = useState(false);

  const [liveHealth, setLiveHealth] = useState<LiveSystemHealth | null>(null);
  const [dbLogs, setDbLogs] = useState<LiveAuditLog[]>([]);
  const [staff, setStaff] = useState<Array<{ id?: string; name: string; email: string; role: string }>>([]);
  const [doctors, setDoctors] = useState<Array<{ id?: string; name: string; email: string; specialty: string; fee: string }>>([]);
  const [selectedAptId, setSelectedAptId] = useState("");

  const [modal, setModal] = useState<"staff" | "doctor" | null>(null);
  const [draft, setDraft] = useState({
    name: "",
    email: "",
    role: "DOCTOR",
    password: "",
    doctorId: "",
    specialty: "",
    fee: "$240",
  });
  const [saving, setSaving] = useState(false);
  const [settingsReady, setSettingsReady] = useState(false);
  const [clinicSettings, setClinicSettings] = useState<LiveClinicSettings>({
    warning_hours_before: 48,
    reminder_hours_before: 24,
    compliance_threshold_pct: 60,
    daily_cron_time: "07:00",
    dry_run_mode: false,
  });

  useEffect(() => {
    let mounted = true;

    async function loadLiveData() {
      const [healthData, logsData, staffData, docData] = await Promise.all([
        fetchLiveSystemHealth(),
        fetchLiveAuditLogs(),
        fetchLiveStaffUsers(),
        fetchLiveDoctors(),
      ]);
      if (!mounted) return;
      if (healthData) setLiveHealth(healthData);
      if (logsData) setDbLogs(logsData);
      if (staffData) {
        setStaff(
          staffData.map((s) => ({
            id: s.id,
            name: s.full_name || s.email.split("@")[0],
            email: s.email,
            role: s.role.toUpperCase(),
          }))
        );
      }
      if (docData) {
        setDoctors(
          docData.map((d) => ({
            id: d.id,
            name: d.full_name,
            email: d.email,
            specialty: d.specialty || "General Medicine",
            fee: `$${d.price_per_visit || 240}`,
          }))
        );
      }
    }

    void fetchLiveSettings().then(settingsData => {
      if (mounted && settingsData) {
        setClinicSettings(settingsData);
        setSettingsReady(true);
      }
    });

    void loadLiveData();
    return () => {
      mounted = false;
    };
  }, []);

  const displayLogs = useMemo(() => {
    return dbLogs.map((log) => {
      const meta = log.metadata ?? log.details;
      return {
        t: new Date(log.created_at).toLocaleString([], {
          month: "short",
          day: "numeric",
          hour: "2-digit",
          minute: "2-digit",
        }),
        actor: log.actor_type || "ADMIN",
        action: log.action,
        entity: `${log.entity_type} · ${log.entity_id?.slice(0, 8) || ""}`,
        detail: meta ? JSON.stringify(meta) : "Recorded event",
      };
    });
  }, [dbLogs]);

  const visibleLogs = useMemo(
    () => (filter === "all" ? displayLogs : displayLogs.filter((r) => r.action.toLowerCase().includes(filter))),
    [filter, displayLogs]
  );

  // Compute live health items
  const healthCards = useMemo(() => {
    if (!liveHealth) return [{ name: "System health", detail: "Unavailable. Reopen this panel to retry.", healthy: false }];

    const renewDays = liveHealth.gmail_watch_expiration
      ? Math.max(0, Math.round((new Date(liveHealth.gmail_watch_expiration).getTime() - Date.now()) / (1000 * 3600 * 24)))
      : "unknown";

    const aiCount = [
      liveHealth.ai_openrouter,
      liveHealth.ai_nim,
      liveHealth.ai_groq,
      liveHealth.ai_cerebras,
    ].filter((p) => p && p !== "not-configured").length;

    const reqCount = liveHealth.http_metrics?.total_requests ?? 0;
    const avgLatency = Math.round(liveHealth.http_metrics?.avg_latency_ms ?? 0);

    const cronSuccess = liveHealth.recent_cron_runs?.length ?? 0;

    return [
      {
        name: "PostgreSQL",
        detail: liveHealth.postgres_connected ? "Connected" : "Disconnected",
        healthy: liveHealth.postgres_connected,
      },
      {
        name: "Gmail Watch",
        detail: liveHealth.gmail_watch_active ? `Active · renews in ${renewDays} days` : "Inactive",
        healthy: !!liveHealth.gmail_watch_active,
      },
      {
        name: "AI Providers",
        detail: `${aiCount} configured`,
        healthy: aiCount > 0,
      },
      {
        name: "Google Sheets Sync",
        detail: liveHealth.last_sheets_sync_at
          ? `Synced ${liveHealth.last_sheets_sync_ok ? "successfully" : "with warnings"}`
          : "No sync recorded",
        healthy: !!liveHealth.last_sheets_sync_at && !!liveHealth.last_sheets_sync_ok,
      },
      {
        name: "HTTP Metrics",
        detail: liveHealth.http_metrics ? `${reqCount.toLocaleString()} requests · ${avgLatency}ms avg` : "Unavailable",
        healthy: !!liveHealth.http_metrics,
      },
      {
        name: "Recent Cron Runs",
        detail: `${cronSuccess} runs recorded`,
        healthy: cronSuccess > 0,
      },
    ];
  }, [liveHealth]);

  // Export audit CSV handler
  const handleExportCsv = async () => {
    setLoading(true);
    onToast("Preparing audit CSV download...");
    const ok = await downloadLiveAuditCsv();
    if (ok) {
      onToast("Live audit trail CSV downloaded from database");
    } else {
      // Fallback client generation
      const csv = [
        "Timestamp,Actor,Action,Entity,Details",
        ...displayLogs.map((r) => [r.t, r.actor, r.action, r.entity, `"${r.detail.replace(/"/g, '""')}"`].join(",")),
      ].join("\n");
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
      a.download = `aurelis-audit-trail-${new Date().toISOString().split("T")[0]}.csv`;
      a.click();
      onToast("Audit CSV export complete");
    }
    setLoading(false);
  };

  // Save staff or doctor directly to database
  const handleSaveModal = async () => {
    if (!draft.name || !draft.email) return;

    if (modal === "staff") {
      try {
        const created = await createLiveStaffUser({
          email: draft.email,
          full_name: draft.name,
          role: draft.role,
          password: draft.password || "ClinicStaff!2026",
          doctor_id: draft.role === "DOCTOR" ? draft.doctorId || doctors[0]?.id || null : null,
        });
        setStaff((x) => [
          ...x,
          { id: created.id, name: created.full_name || draft.name, email: created.email, role: created.role },
        ]);
        onToast(`Staff user ${draft.name} persisted to database`);
      } catch (err: any) {
        onToast(err instanceof Error ? err.message : "Failed to create staff user");
        return;
      }
    } else {
      try {
        const feeNum = parseFloat(draft.fee.replace(/[^0-9.]/g, "")) || 240;
        const created = await createLiveDoctor({
          email: draft.email,
          full_name: draft.name,
          specialty: draft.specialty || "General Medicine",
          price_per_visit: feeNum,
        });
        setDoctors((x) => [
          ...x,
          {
            id: created.id,
            name: created.full_name,
            email: created.email,
            specialty: created.specialty || "General Medicine",
            fee: `$${created.price_per_visit || 240}`,
          },
        ]);
        onToast(`Doctor ${draft.name} persisted to database`);
      } catch (err: any) {
        onToast(err instanceof Error ? err.message : "Failed to create doctor profile");
        return;
      }
    }

    setDraft({ name: "", email: "", role: "DOCTOR", password: "", doctorId: "", specialty: "", fee: "$240" });
    setModal(null);
  };

  const handleDeleteStaff = async (email: string, id?: string) => {
    if (id) {
      try {
        await deleteLiveStaffUser(id);
      } catch {
        // continue
      }
    }
    setStaff((y) => y.filter((z) => z.email !== email));
    onToast(`Staff member ${email} removed`);
  };

  const tabs: [Tab, string][] = [
    ["audit", "Audit Trail"],
    ["health", "System Health"],
    ["settings", "Settings"],
    ["staff", "Staff"],
    ["doctors", "Doctor CRUD"],
  ];

  return (
    <section className="mt-8 rounded-[2rem] border border-forest-900/10 bg-white/70 p-4 shadow-[0_30px_70px_-34px_rgba(18,43,34,0.35)] backdrop-blur-xl sm:p-6 transition-all duration-300">
      {/* Header bar */}
      <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="text-[10px] font-bold uppercase tracking-[0.2em] text-forest-500">Operations suite</p>
          <h2 className="mt-1 font-display text-2xl text-forest-950 font-semibold tracking-tight">Control with context</h2>
        </div>
        <motion.button
          type="button"
          onClick={handleExportCsv}
          disabled={loading}
          whileHover={{ scale: 1.03, y: -1 }}
          whileTap={{ scale: 0.97 }}
          className="rounded-full border border-forest-900/15 bg-white/80 px-4 py-2 text-[12px] font-semibold text-forest-700 shadow-sm transition hover:bg-forest-50 hover:border-forest-900/25 flex items-center gap-2"
        >
          <svg className="w-3.5 h-3.5 text-forest-600" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" />
          </svg>
          {loading ? "Exporting..." : "Export audit CSV"}
        </motion.button>
      </div>

      {/* Pill tabs navigation */}
      <div className="mb-6 flex gap-1 overflow-x-auto rounded-full bg-forest-950/[0.04] p-1.5 border border-forest-900/5">
        {tabs.map(([key, label]) => (
          <motion.button
            key={key}
            type="button"
            onClick={() => setTab(key)}
            whileHover={{ scale: 1.02 }}
            whileTap={{ scale: 0.98 }}
            className={`whitespace-nowrap rounded-full px-4 py-2 text-[11.5px] font-bold transition-all duration-200 ${
              tab === key
                ? "bg-forest-950 text-alabaster-50 shadow-md shadow-forest-950/20"
                : "text-forest-600 hover:bg-white/80 hover:text-forest-950"
            }`}
          >
            {label}
          </motion.button>
        ))}
      </div>

      <AnimatePresence mode="wait">
        <motion.div
          key={tab}
          initial={{ opacity: 0, y: 10 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: -8 }}
          transition={{ duration: 0.25, ease: [0.16, 1, 0.3, 1] }}
        >
          {/* TAB 1: AUDIT TRAIL */}
          {tab === "audit" && (
            <div>
              <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                <div>
                  <p className="text-sm font-semibold text-forest-950">A living record of operational decisions.</p>
                  <p className="mt-0.5 text-xs text-forest-500">
                    {dbLogs.length > 0 ? "Synchronized directly with PostgreSQL audit ledger." : "Real-time audit ledger ready."}
                  </p>
                </div>
                <select
                  value={filter}
                  onChange={(e) => setFilter(e.target.value)}
                  className="rounded-full border border-forest-900/12 bg-white/80 px-3.5 py-1.5 text-xs text-forest-800 shadow-sm focus:outline-none focus:ring-2 focus:ring-forest-600/20"
                >
                  <option value="all">All actions</option>
                  <option value="appointment">Appointments</option>
                  <option value="checklist">Checklists</option>
                  <option value="staff">Staff Changes</option>
                </select>
              </div>

              <div className="overflow-x-auto rounded-2xl border border-forest-900/8 bg-white/40 shadow-sm">
                <table className="w-full min-w-[650px] text-left">
                  <thead>
                    <tr className="bg-forest-900/[0.02]">
                      {["Timestamp", "Actor", "Action", "Entity", "Details"].map((h) => (
                        <th key={h} className="px-4 py-3 text-[10px] font-bold uppercase tracking-[.18em] text-forest-400">
                          {h}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {visibleLogs.map((r, i) => (
                      <motion.tr
                        key={`${r.entity}-${i}`}
                        initial={{ opacity: 0, y: 4 }}
                        animate={{ opacity: 1, y: 0 }}
                        transition={{ delay: i * 0.03 }}
                        className="border-t border-forest-900/8 transition hover:bg-forest-600/[.03]"
                      >
                        <td className="px-4 py-3 text-xs text-forest-500 whitespace-nowrap">{r.t}</td>
                        <td className="px-4 py-3 text-xs font-semibold text-forest-800">{r.actor}</td>
                        <td className="px-4 py-3">
                          <span className={pill}>{r.action}</span>
                        </td>
                        <td className="px-4 py-3 text-xs font-medium text-forest-700">{r.entity}</td>
                        <td className="px-4 py-3 text-xs text-forest-500 font-mono text-[11px] max-w-xs truncate">
                          {r.detail}
                        </td>
                      </motion.tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <div className="mt-4 flex flex-wrap items-center gap-2 rounded-2xl border border-forest-900/8 bg-white/50 p-3 shadow-sm">
                <span className="mr-2 text-xs font-semibold text-forest-700">Appointment override:</span>
                <input
                  type="text"
                  value={selectedAptId}
                  onChange={(e) => setSelectedAptId(e.target.value)}
                  placeholder="Appointment UUID (from Bookings tab)"
                  className="min-h-[44px] min-w-[220px] flex-1 rounded-xl border border-forest-900/12 bg-white px-3 text-xs text-forest-950"
                />
                <motion.button
                  whileHover={{ scale: 1.04 }}
                  whileTap={{ scale: 0.96 }}
                  type="button"
                  onClick={async () => {
                    if (!selectedAptId.trim()) {
                      onToast("Enter an appointment UUID first");
                      return;
                    }
                    try {
                      await overrideAppointment(selectedAptId.trim(), "mark_compliant", "Verified by admin console");
                      onToast("Appointment marked compliant and logged to audit trail");
                    } catch (e) {
                      onToast(e instanceof Error ? e.message : "Override failed");
                    }
                  }}
                  className="min-h-[44px] rounded-full bg-emerald-500/10 px-4 py-1.5 text-[11px] font-semibold text-emerald-800 ring-1 ring-emerald-500/20 hover:bg-emerald-500/20 transition"
                >
                  Mark compliant
                </motion.button>
                <motion.button
                  whileHover={{ scale: 1.04 }}
                  whileTap={{ scale: 0.96 }}
                  type="button"
                  onClick={async () => {
                    if (!selectedAptId.trim()) {
                      onToast("Enter an appointment UUID first");
                      return;
                    }
                    try {
                      await overrideAppointment(selectedAptId.trim(), "prevent_cancellation", "Protected by admin console");
                      onToast("Cancellation prevented and policy updated");
                    } catch (e) {
                      onToast(e instanceof Error ? e.message : "Override failed");
                    }
                  }}
                  className="min-h-[44px] rounded-full bg-amber-500/10 px-4 py-1.5 text-[11px] font-semibold text-amber-800 ring-1 ring-amber-500/20 hover:bg-amber-500/20 transition"
                >
                  Prevent cancellation
                </motion.button>
                <motion.button
                  whileHover={{ scale: 1.04 }}
                  whileTap={{ scale: 0.96 }}
                  type="button"
                  onClick={async () => {
                    if (!selectedAptId.trim()) {
                      onToast("Enter an appointment UUID first");
                      return;
                    }
                    try {
                      await forceCancelAppointment(selectedAptId.trim());
                      onToast("Appointment force-cancelled and audit event persisted");
                    } catch (e) {
                      onToast(e instanceof Error ? e.message : "Force-cancel failed");
                    }
                  }}
                  className="min-h-[44px] rounded-full bg-red-500/10 px-4 py-1.5 text-[11px] font-semibold text-red-700 ring-1 ring-red-500/20 hover:bg-red-500/20 transition"
                >
                  Force cancel
                </motion.button>
              </div>
            </div>
          )}

          {/* TAB 2: SYSTEM HEALTH (REAL METRICS) */}
          {tab === "health" && (
            <div className="grid gap-3.5 sm:grid-cols-2 lg:grid-cols-3">
              <QueueHealth />
              {healthCards.map((card, i) => (
                <motion.article
                  key={card.name}
                  initial={{ opacity: 0, y: 10 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ delay: i * 0.04 }}
                  whileHover={{ y: -2, boxShadow: "0 12px 30px -10px rgba(18,43,34,0.12)" }}
                  className="rounded-2xl border border-white/80 bg-white/70 p-5 shadow-sm transition"
                >
                  <div className="flex items-center justify-between">
                    <p className="text-sm font-semibold text-forest-950">{card.name}</p>
                    <span className="relative flex h-2.5 w-2.5">
                      <span className={`absolute inline-flex h-full w-full animate-ping rounded-full opacity-75 ${card.healthy ? "bg-emerald-400" : "bg-amber-400"}`} />
                      <span className={`relative inline-flex h-2.5 w-2.5 rounded-full ${card.healthy ? "bg-emerald-500" : "bg-amber-500"}`} />
                    </span>
                  </div>
                  <p className="mt-3 text-xs text-forest-600 font-medium leading-relaxed">{card.detail}</p>
                  <div className="mt-4 flex items-center justify-between">
                    <span className={`${pill} bg-emerald-600/10 text-emerald-800 ring-emerald-600/20`}>
                      {card.healthy ? "HEALTHY" : "CHECK"}
                    </span>
                    <span className="text-[10px] text-forest-400 uppercase font-mono">Live telemetry</span>
                  </div>
                </motion.article>
              ))}
            </div>
          )}

          {/* TAB 3: SETTINGS */}
          {tab === "settings" && !settingsReady && <p role="status">Waiting for clinic settings. Reopen this panel to retry.</p>}
          {tab === "settings" && settingsReady && (
            <form
              onSubmit={async (e) => {
                e.preventDefault();
                if (saving) return;
                setSaving(true);
                try {
                  const saved = await saveLiveSettings(clinicSettings);
                  setClinicSettings(saved);
                  onToast("Clinic configuration saved to database");
                } catch (err) {
                  onToast(err instanceof Error ? err.message : "Failed to save clinic settings");
                } finally {
                  setSaving(false);
                }
              }}
              aria-busy={saving}
            >
              <fieldset disabled={saving} className="grid gap-4 sm:grid-cols-2">
              <label className="text-xs font-semibold text-forest-700">
                Warning Hours Before Visit
                <input
                  type="number"
                  min={1}
                  max={168}
                  value={clinicSettings.warning_hours_before}
                  onChange={(e) => setClinicSettings({ ...clinicSettings, warning_hours_before: Number(e.target.value) })}
                  className="mt-1.5 min-h-[44px] w-full rounded-xl border border-forest-900/10 bg-white/80 px-4 py-2.5 text-sm text-forest-900 shadow-sm focus:outline-none focus:ring-2 focus:ring-forest-600/20"
                />
              </label>
              <label className="text-xs font-semibold text-forest-700">
                Reminder Hours Before Visit
                <input
                  type="number"
                  min={1}
                  max={168}
                  value={clinicSettings.reminder_hours_before}
                  onChange={(e) => setClinicSettings({ ...clinicSettings, reminder_hours_before: Number(e.target.value) })}
                  className="mt-1.5 min-h-[44px] w-full rounded-xl border border-forest-900/10 bg-white/80 px-4 py-2.5 text-sm text-forest-900 shadow-sm focus:outline-none focus:ring-2 focus:ring-forest-600/20"
                />
              </label>
              <label className="text-xs font-semibold text-forest-700">
                Compliance Threshold (%)
                <input
                  type="number"
                  min={0}
                  max={100}
                  value={clinicSettings.compliance_threshold_pct}
                  onChange={(e) => setClinicSettings({ ...clinicSettings, compliance_threshold_pct: Number(e.target.value) })}
                  className="mt-1.5 min-h-[44px] w-full rounded-xl border border-forest-900/10 bg-white/80 px-4 py-2.5 text-sm text-forest-900 shadow-sm focus:outline-none focus:ring-2 focus:ring-forest-600/20"
                />
              </label>
              <label className="text-xs font-semibold text-forest-700">
                Daily Cron Time (UTC HH:MM)
                <input
                  value={clinicSettings.daily_cron_time}
                  readOnly
                  className="mt-1.5 min-h-[44px] w-full rounded-xl border border-forest-900/10 bg-white/80 px-4 py-2.5 text-sm text-forest-900 shadow-sm focus:outline-none focus:ring-2 focus:ring-forest-600/20"
                />
              </label>
              <label className="flex items-center gap-2.5 text-xs font-semibold text-forest-700 sm:col-span-2">
                <input
                  type="checkbox"
                  checked={clinicSettings.dry_run_mode}
                  disabled
                  className="h-4 w-4 rounded border-forest-900/20"
                />
                Dry-run mode · Staff review required. Automatic cancellation disabled.
              </label>
              <div className="sm:col-span-2 pt-2">
                <motion.button
                  whileHover={{ scale: 1.02 }}
                  whileTap={{ scale: 0.98 }}
                  type="submit"
                  className="min-h-[44px] rounded-full bg-forest-950 px-6 py-2.5 text-xs font-bold text-alabaster-50 shadow-md shadow-forest-950/20"
                >
                  Save Changes
                </motion.button>
              </div>
              </fieldset>
            </form>
          )}

          {/* TAB 4: STAFF USERS (CONNECTED TO DB) */}
          {tab === "staff" && (
            <div>
              <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                <div>
                  <p className="text-sm font-semibold text-forest-950">Staff users</p>
                  <p className="mt-0.5 text-xs text-forest-500">
                    Role-aware database management and access control.
                  </p>
                </div>
                <motion.button
                  whileHover={{ scale: 1.03 }}
                  whileTap={{ scale: 0.97 }}
                  type="button"
                  onClick={() => setModal("staff")}
                  className="rounded-full bg-forest-950 px-4 py-2 text-xs font-bold text-alabaster-50 shadow-sm"
                >
                  + Add Staff
                </motion.button>
              </div>

              <div className="grid gap-3 sm:grid-cols-2">
                {staff.map((x) => (
                  <motion.article
                    key={x.email}
                    whileHover={{ y: -1 }}
                    className="rounded-2xl border border-forest-900/8 bg-white/70 p-4 shadow-sm"
                  >
                    <div className="flex items-start justify-between">
                      <div>
                        <p className="font-semibold text-forest-950">{x.name}</p>
                        <p className="mt-1 text-xs text-forest-500">{x.email}</p>
                      </div>
                      <span className={pill}>{x.role}</span>
                    </div>
                    <div className="mt-4 flex items-center justify-between border-t border-forest-900/5 pt-3">
                      <span className="text-[10px] text-forest-400 font-mono">
                        {x.id ? `ID: ${x.id.slice(0, 8)}...` : "System Account"}
                      </span>
                      {x.email.toLowerCase() !== (getStoredSession()?.user?.email || "").toLowerCase() && (
                        <button
                          type="button"
                          onClick={() => handleDeleteStaff(x.email, x.id)}
                          className="rounded-full border border-red-500/20 bg-red-500/10 px-3 py-1 text-[11px] font-semibold text-red-600 hover:bg-red-500/20 transition"
                        >
                          Delete
                        </button>
                      )}
                    </div>
                  </motion.article>
                ))}
              </div>
            </div>
          )}

          {/* TAB 5: DOCTOR DIRECTORY */}
          {tab === "doctors" && (
            <div>
              <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                <div>
                  <p className="text-sm font-semibold text-forest-950">Doctor directory</p>
                  <p className="mt-0.5 text-xs text-forest-500">
                    Create and maintain physicians visible to patient scheduling.
                  </p>
                </div>
                <motion.button
                  whileHover={{ scale: 1.03 }}
                  whileTap={{ scale: 0.97 }}
                  type="button"
                  onClick={() => setModal("doctor")}
                  className="rounded-full border border-forest-900/20 bg-white/80 px-4 py-2 text-xs font-bold text-forest-800 shadow-sm hover:bg-forest-50"
                >
                  + Add Doctor
                </motion.button>
              </div>

              <div className="grid gap-3 sm:grid-cols-2">
                {doctors.map((x) => (
                  <motion.article
                    key={x.email}
                    whileHover={{ y: -2, boxShadow: "0 10px 25px -10px rgba(18,43,34,0.1)" }}
                    className="rounded-2xl border border-forest-900/8 bg-white/70 p-4 transition shadow-sm"
                  >
                    <p className="font-display text-lg font-semibold text-forest-950">{x.name}</p>
                    <p className="mt-1 text-xs text-forest-600">
                      {x.specialty} · <span className="font-semibold text-forest-800">{x.fee}</span>
                    </p>
                    <div className="mt-3 flex items-center justify-between gap-2">
                      <p className="text-xs text-forest-400 font-mono">{x.email}</p>
                      {x.id && (
                        <button
                          type="button"
                          onClick={async () => {
                            try {
                              await deleteLiveDoctor(x.id!);
                              setDoctors((d) => d.filter((doc) => doc.id !== x.id));
                              onToast(`Doctor ${x.name} deactivated`);
                            } catch (err) {
                              onToast(err instanceof Error ? err.message : "Failed to deactivate doctor");
                            }
                          }}
                          className="min-h-[36px] rounded-full border border-red-500/20 bg-red-500/10 px-3 text-[11px] font-semibold text-red-700"
                        >
                          Deactivate
                        </button>
                      )}
                    </div>
                  </motion.article>
                ))}
              </div>
            </div>
          )}
        </motion.div>
      </AnimatePresence>

      {/* MODAL FOR ADDING STAFF / DOCTOR */}
      <AnimatePresence>
        {modal && (
          <motion.div
            className="fixed inset-0 z-50 grid place-items-center bg-forest-950/45 p-4 backdrop-blur-md"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
          >
            <motion.form
              role="dialog"
              aria-modal="true"
              onSubmit={(e) => {
                e.preventDefault();
                handleSaveModal();
              }}
              className="w-full max-w-md rounded-3xl border border-white/80 bg-alabaster-50 p-6 shadow-2xl"
              initial={{ opacity: 0, y: 20, scale: 0.95 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 15, scale: 0.95 }}
              transition={{ type: "spring", stiffness: 280, damping: 26 }}
            >
              <p className="text-[10px] font-bold uppercase tracking-[.2em] text-forest-500">
                {modal === "staff" ? "Staff User Creation" : "Physician Enrollment"}
              </p>
              <h3 className="mt-1.5 font-display text-2xl font-semibold text-forest-950">
                {modal === "staff" ? "Add Staff User" : "Add Physician Profile"}
              </h3>
              <p className="mt-1 text-xs text-forest-500">
                Persists record to Supabase PostgreSQL and logs audit trail.
              </p>

              <div className="mt-5 space-y-3">
                <div>
                  <label className="text-[11px] font-bold uppercase text-forest-600 tracking-wider">Full Name</label>
                  <input
                    required
                    placeholder="e.g. Dr. Jane Doe"
                    value={draft.name}
                    onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                    className="mt-1 w-full rounded-xl border border-forest-900/12 bg-white/90 px-4 py-2.5 text-sm text-forest-900 focus:outline-none focus:ring-2 focus:ring-forest-600/20"
                  />
                </div>
                <div>
                  <label className="text-[11px] font-bold uppercase text-forest-600 tracking-wider">Email Address</label>
                  <input
                    required
                    type="email"
                    placeholder="e.g. user@clinic.example"
                    value={draft.email}
                    onChange={(e) => setDraft({ ...draft, email: e.target.value })}
                    className="mt-1 w-full rounded-xl border border-forest-900/12 bg-white/90 px-4 py-2.5 text-sm text-forest-900 focus:outline-none focus:ring-2 focus:ring-forest-600/20"
                  />
                </div>
                {modal === "staff" ? (
                  <div className="space-y-3">
                    <div>
                      <label className="text-[11px] font-bold uppercase text-forest-600 tracking-wider">Role Scope</label>
                      <select
                        value={draft.role}
                        onChange={(e) => setDraft({ ...draft, role: e.target.value })}
                        className="mt-1 min-h-[44px] w-full rounded-xl border border-forest-900/12 bg-white/90 px-4 py-2.5 text-sm text-forest-900 focus:outline-none focus:ring-2 focus:ring-forest-600/20"
                      >
                        <option value="ADMIN">ADMIN (Full Console Access)</option>
                        <option value="DOCTOR">DOCTOR (Clinical Desk Access)</option>
                      </select>
                    </div>
                    {draft.role === "DOCTOR" && doctors.length > 0 && (
                      <div>
                        <label className="text-[11px] font-bold uppercase text-forest-600 tracking-wider">Linked Doctor Profile</label>
                        <select
                          value={draft.doctorId || doctors[0]?.id || ""}
                          onChange={(e) => setDraft({ ...draft, doctorId: e.target.value })}
                          className="mt-1 min-h-[44px] w-full rounded-xl border border-forest-900/12 bg-white/90 px-4 py-2.5 text-sm text-forest-900 focus:outline-none focus:ring-2 focus:ring-forest-600/20"
                        >
                          {doctors.map((d) => (
                            <option key={d.id || d.email} value={d.id || ""}>
                              {d.name} ({d.specialty})
                            </option>
                          ))}
                        </select>
                      </div>
                    )}
                    <div>
                      <label className="text-[11px] font-bold uppercase text-forest-600 tracking-wider">Initial Password</label>
                      <input
                        type="password"
                        required
                        minLength={8}
                        maxLength={72}
                        placeholder="Min 8 chars"
                        value={draft.password}
                        onChange={(e) => setDraft({ ...draft, password: e.target.value })}
                        className="mt-1 min-h-[44px] w-full rounded-xl border border-forest-900/12 bg-white/90 px-4 py-2.5 text-sm text-forest-900 focus:outline-none focus:ring-2 focus:ring-forest-600/20"
                      />
                    </div>
                  </div>
                ) : (
                  <>
                    <div>
                      <label className="text-[11px] font-bold uppercase text-forest-600 tracking-wider">Medical Specialty</label>
                      <input
                        placeholder="e.g. Cardiology, Concierge Internal Medicine"
                        value={draft.specialty}
                        onChange={(e) => setDraft({ ...draft, specialty: e.target.value })}
                        className="mt-1 w-full rounded-xl border border-forest-900/12 bg-white/90 px-4 py-2.5 text-sm text-forest-900 focus:outline-none focus:ring-2 focus:ring-forest-600/20"
                      />
                    </div>
                    <div>
                      <label className="text-[11px] font-bold uppercase text-forest-600 tracking-wider">Visit Fee</label>
                      <input
                        placeholder="e.g. $240"
                        value={draft.fee}
                        onChange={(e) => setDraft({ ...draft, fee: e.target.value })}
                        className="mt-1 w-full rounded-xl border border-forest-900/12 bg-white/90 px-4 py-2.5 text-sm text-forest-900 focus:outline-none focus:ring-2 focus:ring-forest-600/20"
                      />
                    </div>
                  </>
                )}
              </div>

              <div className="mt-6 flex justify-end gap-2">
                <button
                  type="button"
                  onClick={() => setModal(null)}
                  className="rounded-full px-4 py-2 text-xs font-semibold text-forest-600 hover:bg-forest-100 transition"
                >
                  Cancel
                </button>
                <motion.button
                  whileHover={{ scale: 1.02 }}
                  whileTap={{ scale: 0.98 }}
                  type="submit"
                  className="rounded-full bg-forest-950 px-5 py-2 text-xs font-bold text-alabaster-50 shadow-md shadow-forest-950/20"
                >
                  Save to Database
                </motion.button>
              </div>
            </motion.form>
          </motion.div>
        )}
      </AnimatePresence>
    </section>
  );
}
