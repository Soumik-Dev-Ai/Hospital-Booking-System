"use client";

import dynamic from "next/dynamic";
import { AnimatePresence, motion } from "framer-motion";
import { useCallback, useEffect, useRef, useState } from "react";
import type { ComplianceItem, MockData } from "@/lib/mock";
import { ApiError, getStoredSession, logoutSession, type StoredSession } from "@/lib/api";
import { initialWindow, PAGE_SIZE } from "../../../../clinic";
import { loadAdminData, type AdminWindow } from "@/lib/backend";
import { useLiveUpdates } from "@/lib/useLiveUpdates";
import { cn, formatDate } from "@/lib/utils";
const DoctorOversight = dynamic(() => import("./DoctorOversight").then(m => m.DoctorOversight), {loading: () => <p role="status">Loading workspace…</p>});
import { PatientTracking } from "./PatientTracking";
const ServicesBookings = dynamic(() => import("./ServicesBookings").then(m => m.ServicesBookings), {loading: () => <p role="status">Loading workspace…</p>});
const OperationsSuite = dynamic(() => import("./OperationsSuite").then(m => m.OperationsSuite), {loading: () => <p role="status">Loading workspace…</p>});
import {
  CalendarIcon,
  CheckCircleIcon,
  ClipboardIcon,
  StethoscopeIcon,
} from "./ui/icons";
import { Avatar, Kicker } from "./ui/primitives";
import { PanelSwitcherModal } from "./ui/PanelSwitcherModal";

type TabKey = "patients" | "doctors" | "services" | "operations";

interface Toast {
  id: number;
  message: string;
}

function emptyData(todayISO: string): MockData {
  return {
    anchor: todayISO,
    patients: [],
    doctors: [],
    services: [],
    appointments: [],
    items: [],
    bookings: [],
  };
}

export function AdminCommandCenter({ todayISO, session, setSession }: {
  todayISO: string;
  session: StoredSession;
  setSession: (session: StoredSession | null) => void;
}) {
  const [data, setData] = useState<MockData>(() => emptyData(todayISO));
  const [items, setItems] = useState<ComplianceItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [tab, setTab] = useState<TabKey>("patients");
  const [switcherOpen, setSwitcherOpen] = useState(false);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const toastSeq = useRef(0);

  const notify = useCallback((message: string) => {
    const id = ++toastSeq.current;
    setToasts((t) => [...t.slice(-2), { id, message }]);
    window.setTimeout(() => {
      setToasts((t) => t.filter((toast) => toast.id !== id));
    }, 3200);
  }, []);

  const [filter, setFilter] = useState<AdminWindow>({...initialWindow,view:"visits"});
  const [total,setTotal] = useState(0);
  const catalogue = useRef<{stamp:number; data:Pick<MockData,"services"|"doctors">} | null>(null);
  const revision = useRef(0);
  const request = useRef<AbortController | null>(null);
  const lastSuccess = useRef("never");
  const refresh = useCallback(async (silent = false) => {
    const active = getStoredSession();
    if (!active || active.user.role !== "admin") return;
    if (!silent) setLoading(true);
    setLoadError(null);
    const current = ++revision.current;
    request.current?.abort();
    const { signal } = request.current = new AbortController();
    try {
      const cached = catalogue.current;
      const reuse = cached && Date.now()-cached.stamp < 60000 ? cached.data : undefined;
      const next = await loadAdminData(todayISO, signal,filter,reuse);
      if (current === revision.current && filter.page>1 && next.total <= (filter.page-1)*PAGE_SIZE) {
        setFilter({...filter,page:Math.max(1, Math.ceil(next.total/PAGE_SIZE))});
        return;
      }
      if (current !== revision.current) return;
      lastSuccess.current = new Date().toLocaleString();
      if (!reuse) catalogue.current = {stamp:Date.now(),data:{services:next.services, doctors:next.doctors}};
      setTotal(next.total);
      setData(next);
      setItems(next.items);
    } catch (err) {
      if (current !== revision.current) return;
      if (err instanceof ApiError && err.status === 401) {
        setSession(null);
      } else {
        setLoadError(err instanceof Error ? err.message : "Unable to load live admin telemetry.");
      }
    } finally {
      if (current === revision.current) setLoading(false);
    }
  }, [todayISO,filter,setSession]);

  useEffect(() => {
    if (session?.user.role === "admin") {
      setData(emptyData(todayISO));
      setItems([]);
      setTotal(0);
      void refresh(false);
    }
    return () => { revision.current++; request.current?.abort(); };
  }, [session, refresh]);

  const { connected } = useLiveUpdates(session?.user.role === "admin", (ev) => {
    notify(`Live update · ${String(ev.type).replace(/\./g, " ")}`);
    if (/doctor|service|sync/i.test(ev.type)) catalogue.current = null;
    void refresh(true);
  });

  if (session.user.role !== "admin") {
    const dest = session.user.role === "doctor" ? "/doctor/" : "/patient/";
    return (
      <div className="flex min-h-screen items-center justify-center bg-alabaster-100 px-4 text-ink-900">
        <div className="w-full max-w-md rounded-3xl border border-forest-900/12 bg-white/85 p-8 text-center shadow-2xl backdrop-blur-xl">
          <p className="text-[11px] font-bold uppercase tracking-[0.26em] text-champagne-500">
            Admin Authorization Required
          </p>
          <h1 className="mt-3 font-display text-2xl font-semibold text-forest-950">
            Signed in as {session.user.role}
          </h1>
          <p className="mt-2 text-sm text-ink-600">
            Admin Command Center requires administrator privileges. Open your portal or sign out.
          </p>
          <div className="mt-6 flex flex-wrap justify-center gap-3">
            <a
              href={dest}
              className="inline-flex min-h-[44px] items-center rounded-full bg-forest-900 px-5 text-xs font-bold uppercase tracking-[0.14em] text-alabaster-50"
            >
              Open {session.user.role} portal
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

  const openCompliance = items.filter((i) => i.status !== "closed").length;

  const tabs: Array<{
    key: TabKey;
    label: string;
    Icon: typeof ClipboardIcon;
    badge?: number;
  }> = [
    {
      key: "patients",
      label: "Patient Tracking & Compliance",
      Icon: ClipboardIcon,
      badge: openCompliance,
    },
    { key: "doctors", label: "Doctor Oversight", Icon: StethoscopeIcon },
    { key: "services", label: "Services & Bookings", Icon: CalendarIcon },
    { key: "operations", label: "Operations Suite", Icon: CheckCircleIcon },
  ];

  return (
    <div className="relative min-h-screen overflow-x-clip">
      {/* ––––– Ambient background ––––– */}
      <div aria-hidden="true" className="pointer-events-none fixed inset-0 -z-10">
        <div className="absolute -top-44 left-[6%] h-[540px] w-[540px] rounded-full bg-forest-300/25 blur-[130px]" />
        <div className="absolute -right-44 top-[26%] h-[580px] w-[580px] rounded-full bg-forest-200/45 blur-[140px]" />
        <div className="absolute -bottom-56 left-[28%] h-[520px] w-[520px] rounded-full bg-alabaster-300/60 blur-[120px]" />
        <div className="absolute inset-0 noise opacity-[0.05]" />
      </div>

      <div className="mx-auto w-full max-w-6xl px-4 pb-24 sm:px-6 lg:px-8">
        {/* ––––– Brand bar ––––– */}
        <header className="flex flex-wrap items-center justify-between gap-4 py-5 border-b border-forest-900/10 mb-6">
          <div className="flex items-center gap-3">
            {/* Top-Left Home Button */}
            <a
              href="/"
              className="flex items-center gap-1.5 rounded-full border border-forest-600/25 bg-forest-600/10 px-3 py-1.5 text-xs font-semibold text-forest-800 hover:bg-forest-600/20 hover:text-forest-950 transition-all shadow-sm group"
              title="Return to Aurelis Homepage"
            >
              <svg className="w-3.5 h-3.5 text-forest-700 group-hover:-translate-x-0.5 transition-transform" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M3 12l2-2m0 0l7-7 7 7M5 10v10a1 1 0 001 1h3m10-11l2 2m-2-2v10a1 1 0 01-1 1h-3m-6 0a1 1 0 001-1v-4a1 1 0 011-1h2a1 1 0 011 1v4a1 1 0 001 1m-6 0h6" />
              </svg>
              <span>Home</span>
            </a>

            {/* Brand Logo & Emblem with Switcher Trigger */}
            <motion.button
              type="button"
              onClick={() => setSwitcherOpen(true)}
              whileHover={{ scale: 1.02 }}
              whileTap={{ scale: 0.98 }}
              className="flex items-center gap-3 text-left group cursor-pointer focus:outline-none"
              title="Click to switch panels"
            >
              <span className="flex h-10 w-10 items-center justify-center rounded-2xl bg-forest-800 text-alabaster-50 shadow-lg shadow-forest-900/25 group-hover:bg-forest-900 transition-colors">
                <svg viewBox="0 0 36 36" fill="none" className="h-6 w-6">
                  <circle cx="18" cy="18" r="15" stroke="rgba(230,205,161,0.5)" strokeWidth="1.5" />
                  <circle cx="18" cy="18" r="10.5" stroke="rgba(244,242,232,0.5)" strokeWidth="1" />
                  <path d="M18 10.5v15M10.5 18h15" stroke="rgba(244,242,232,0.9)" strokeWidth="2" strokeLinecap="round" />
                  <circle cx="18" cy="18" r="3" fill="#c9a26b" />
                </svg>
              </span>
              <div>
                <div className="flex items-center gap-1.5">
                  <p className="font-display text-lg font-semibold leading-none text-forest-900 uppercase tracking-widest group-hover:text-forest-700 transition-colors">
                    AURELIS
                  </p>
                  <svg className="w-3.5 h-3.5 text-forest-500 opacity-60 group-hover:opacity-100 group-hover:translate-y-0.5 transition-all" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2.5} d="M19 9l-7 7-7-7" />
                  </svg>
                </div>
                <p className="mt-1 text-[10px] font-bold uppercase tracking-[0.24em] text-forest-500">
                  Private Medical Concierge
                </p>
              </div>
            </motion.button>
          </div>

          <div className="flex items-center gap-2.5 sm:gap-3">
            {/* Master Account Switcher Button (Always Visible) */}
            <motion.button
              type="button"
              onClick={() => setSwitcherOpen(true)}
              whileHover={{ scale: 1.04, y: -1 }}
              whileTap={{ scale: 0.96 }}
              className="inline-flex items-center gap-2 rounded-full border border-champagne-400/40 bg-champagne-400/15 px-3.5 py-1.5 text-xs font-bold uppercase tracking-wider text-forest-900 hover:bg-champagne-400/25 transition-all cursor-pointer shadow-sm"
              title="Master Account Switcher (Admin / Doctor / Patient)"
            >
              <span className="h-2 w-2 rounded-full bg-emerald-500 animate-pulse" />
              <span>Switch Portal</span>
              <svg className="w-3 h-3 text-forest-600" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M8 9l4-4 4 4m0 6l-4 4-4-4" />
              </svg>
            </motion.button>

            {/* Avatar */}
            <button
              type="button"
              onClick={() => setSwitcherOpen(true)}
              className="cursor-pointer focus:outline-none rounded-full ring-2 ring-forest-600/20 hover:ring-forest-600/40 transition"
              title="Switch panel"
            >
              <Avatar name="A. Mercer" hue={152} size={36} />
            </button>

            {/* Top-Right Logout Button */}
            <button
              type="button"
              onClick={async () => {
                await logoutSession();
                setSession(null);
              }}
              className="flex min-h-[44px] items-center gap-1.5 rounded-full border border-warn-500/30 bg-warn-500/10 px-4 py-1.5 text-xs font-semibold text-warn-700 hover:bg-warn-500/20 transition-all cursor-pointer shadow-sm group"
              title="Sign out and return to Homepage"
            >
              <svg className="w-3.5 h-3.5 text-warn-600 group-hover:translate-x-0.5 transition-transform" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M17 16l4-4m0 0l-4-4m4 4H7m6 4v1a3 3 0 01-3 3H6a3 3 0 01-3-3V7a3 3 0 013-3h4a3 3 0 013 3v1" />
              </svg>
              <span className="hidden xs:inline">Sign Out</span>
            </button>
          </div>
        </header>

        {/* Master Panel Switcher Modal */}
        <PanelSwitcherModal isOpen={switcherOpen} onClose={() => setSwitcherOpen(false)} />

        {/* ––––– Hero ––––– */}
        <div className="flex flex-col gap-6 pb-9 pt-6 md:flex-row md:items-end md:justify-between">
          <div>
            <Kicker>Phase 05 · Operations</Kicker>
            <h1 className="mt-3 font-display text-[clamp(2.3rem,5vw,3.7rem)] font-semibold leading-[1.04] tracking-tight text-forest-900">
              Admin Command{" "}
              <span className="font-light italic text-forest-600">Center</span>
            </h1>
            <p className="mt-4 max-w-xl text-[15px] leading-relaxed text-ink-600">
              Patient compliance, physician workloads and service bookings –
              orchestrated from a single, calm vantage point.
            </p>
          </div>
          <div className="glass flex items-center gap-3.5 rounded-2xl px-4 py-3.5">
            <span className="relative flex h-2.5 w-2.5 shrink-0">
              <span className={`absolute inline-flex h-full w-full animate-ping rounded-full opacity-60 ${connected ? "bg-emerald-400" : "bg-forest-400"}`} />
              <span className={`relative inline-flex h-2.5 w-2.5 rounded-full ${connected ? "bg-emerald-500" : "bg-forest-600"}`} />
            </span>
            <div>
              <p className="text-[10px] font-bold uppercase tracking-[0.18em] text-ink-400">
                {connected ? "Portal Pusher · Live" : "Operations Sync"}
              </p>
              <p className="mt-0.5 text-sm font-semibold text-forest-800">
                {data.anchor ? formatDate(data.anchor) : "Loading clinic date…"}
              </p>
            </div>
          </div>
        </div>

        {loadError && (
          <div className="mb-6 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-warn-500/40 bg-warn-50 px-5 py-3.5 text-sm text-warn-700">
            <span role="alert">Worklists unavailable. {loadError} Last updated {lastSuccess.current}</span>
            <button
              type="button"
              onClick={() => void refresh()}
              className="min-h-[44px] rounded-full bg-forest-900 px-4 text-xs font-bold uppercase tracking-[0.14em] text-alabaster-50"
            >
              Retry sync
            </button>
          </div>
        )}

        {loading && data.patients.length === 0 && data.appointments.length === 0 && !loadError && (
          <div className="mb-6 grid gap-4 md:grid-cols-3">
            <div className="h-28 animate-pulse rounded-2xl bg-forest-900/10" />
            <div className="h-28 animate-pulse rounded-2xl bg-forest-900/10" />
            <div className="h-28 animate-pulse rounded-2xl bg-forest-900/10" />
          </div>
        )}

        {/* ––––– Tabs ––––– */}
        <nav className="sticky top-4 z-40 mx-auto mb-10 flex w-fit max-w-full items-center rounded-full p-1 glass">
          {tabs.map((t) => {
            const active = tab === t.key;
            return (
              <button
                key={t.key}
                type="button"
                onClick={() => {
                  setTab(t.key);
                  if (t.key !== "operations") setFilter(f => ({...f, page:1, patient:undefined,
                    view:t.key==="services" ? "services":"visits", scope:t.key==="doctors" ? "day":f.scope}));
                }}
                className={cn(
                  "relative flex cursor-pointer items-center gap-2 whitespace-nowrap rounded-full px-4 py-2.5 text-[13px] font-semibold transition-colors sm:px-5 sm:text-sm",
                  active
                    ? "text-forest-950"
                    : "text-sage hover:text-alabaster"
                )}
              >
                {active && (
                  <motion.span
                    layoutId="admin-tab-pill"
                    className="absolute inset-0 rounded-full bg-gradient-to-b from-gold-soft via-gold to-[#b89155] shadow-[0_8px_24px_-8px_rgba(210,174,116,0.7)]"
                    transition={{ type: "spring", stiffness: 420, damping: 34 }}
                  />
                )}
                <t.Icon className="relative z-10 h-4 w-4" />
                <span className="relative z-10 hidden md:inline">{t.label}</span>
                <span className="relative z-10 md:hidden">
                  {t.label.split(" ")[0]}
                </span>
                {t.badge !== undefined && (
                  <span
                    className={cn(
                      "relative z-10 rounded-full px-1.5 py-0.5 text-[10px] font-bold leading-none",
                      active
                        ? "bg-warn-500 text-white"
                        : t.badge > 0
                          ? "bg-warn-500/15 text-warn-700"
                          : "bg-forest-600/10 text-forest-600"
                    )}
                  >
                    {t.badge}
                  </span>
                )}
              </button>
            );
          })}
        </nav>

        {/* ––––– Active tab content ––––– */}
        {tab !== "operations" && <nav aria-label="Worklist pages" className="glass mb-5 flex flex-wrap items-center gap-3 rounded-2xl p-4 text-sm text-forest-900">
          {tab === "patients" && <select aria-label="Worklist" className="min-h-11 rounded-xl bg-white px-3" value={filter.view}
            onChange={e => setFilter({...filter, patient:undefined, page:1,view:e.target.value as AdminWindow["view"]})}>
            <option value="visits">Visits</option><option value="directory">Patient directory</option>
          </select>}
          {filter.view !== "directory" && <>
            {tab !== "doctors" && <select aria-label="Schedule range" className="min-h-11 rounded-xl bg-white px-3" value={filter.scope}
              onChange={e => setFilter({...filter,page:1,scope:e.target.value as AdminWindow["scope"]})}>
              <option value="day">One day</option><option value="week">Seven days</option>
              <option value="open">All open, including overdue</option><option value="all">All dates</option>
            </select>}
            {(filter.scope==="day" || filter.scope==="week") && <label>From <input aria-label="Clinic start date" type="date"
              className="min-h-11 rounded-xl bg-white px-3" value={filter.day||data.anchor}
              onChange={e=>setFilter({...filter,page:1,day:e.target.value})}/></label>}
            <select aria-label="Service" className="min-h-11 max-w-full rounded-xl bg-white px-3" value={filter.service}
              onChange={e => setFilter({...filter,page:1,service:e.target.value})}>
              <option value="">All services</option>{data.services.map(s=><option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
          </>}
          <button type="button" className="min-h-11 px-3 disabled:opacity-50" disabled={loading||filter.page<=1}
            onClick={()=>setFilter({...filter,page:filter.page-1})}>Previous</button>
          <span role="status">{loading ? "Loading…" : loadError ? "Unavailable" : "Page "+filter.page+" of "+Math.max(1,Math.ceil(total/PAGE_SIZE))+" · "+total+" matches"}</span>
          <button type="button" className="min-h-11 px-3 disabled:opacity-50" disabled={loading||filter.page*PAGE_SIZE>=total}
            onClick={()=>setFilter({...filter,page:filter.page+1})}>Next</button>
          {filter.patient && <button type="button" className="min-h-11 underline" onClick={()=>setFilter({...filter,patient:undefined,page:1})}>Clear patient filter</button>}
          <button type="button" className="min-h-11 underline" onClick={()=>setFilter({...initialWindow,scope:"day",view:tab==="services"?"services":"visits"})}>Today</button>
          <p className="w-full text-xs">Cards and totals reflect this page only. Select all dates for history.</p>
        </nav>}
        <AnimatePresence mode="wait">
          <motion.div
            key={tab}
            initial={{ opacity: 0, y: 18 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -12 }}
            transition={{ duration: 0.24, ease: "easeOut" }}
          >
            {tab === "patients" && (
              <PatientTracking
                data={data}
                items={items}
                directory={filter.view==="directory"}
                showVisits={patient=>setFilter({...initialWindow, view:"visits",scope:"all",patient})}
              />
            )}
            {tab === "doctors" && <DoctorOversight data={data} items={items} date={filter.day||data.anchor} />}
            {tab === "services" && <ServicesBookings data={data} items={items} />} 
            {tab === "operations" && <OperationsSuite onToast={notify} />}
          </motion.div>
        </AnimatePresence>

        {/* ––––– Footer ––––– */}
        <footer className="mt-16 border-t border-white/60 pt-6">
        </footer>
      </div>

      {/* ––––– Toasts ––––– */}
      <div className="pointer-events-none fixed bottom-6 right-6 z-[90] flex flex-col items-end gap-2">
        <AnimatePresence>
          {toasts.map((toast) => (
            <motion.div
              key={toast.id}
              layout
              initial={{ opacity: 0, y: 18, scale: 0.95 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, x: 26, scale: 0.95 }}
              transition={{ type: "spring", stiffness: 380, damping: 28 }}
              className="glass-deep pointer-events-auto flex max-w-sm items-center gap-2.5 rounded-2xl px-4 py-3 text-sm font-semibold text-forest-900 shadow-2xl"
            >
              <CheckCircleIcon className="h-4 w-4 shrink-0 text-forest-600" />
              {toast.message}
            </motion.div>
          ))}
        </AnimatePresence>
      </div>
    </div>
  );
}

