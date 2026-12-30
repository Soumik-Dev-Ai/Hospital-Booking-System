"use client";

import { useEffect, useState } from "react";
import dynamic from "next/dynamic";
import { StaffAuthGate } from "@/components/admin/StaffAuthGate";
import { API_BASE, getStoredSession, type StoredSession } from "@/lib/api";

const AdminCommandCenter = dynamic(
  () => import("@/components/admin/AdminCommandCenter").then(m => m.AdminCommandCenter),
  { ssr: false, loading: () => <p role="status">Loading worklists…</p> }
);

export default function AdminPage() {
  const [session, setSession] = useState<StoredSession | null>(null);
  useEffect(() => {
    const sync = () => setSession(getStoredSession());
    sync();
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, []);
  const [todayISO, setTodayISO] = useState("");
  const [zone, setZone] = useState("");
  useEffect(() => {
    const refresh = () => fetch(API_BASE + "/api/v1/public/clinic")
      .then(response => {
        if (!response.ok) throw new Error("Clinic time unavailable");
        return response.json();
      })
      .then(clock => { setTodayISO(clock.today); setZone(clock.timezone); })
      .catch(() => setZone("Clinic time unavailable"));
    void refresh();
    const timer = window.setInterval(refresh, 60000);
    return () => window.clearInterval(timer);
  }, []);

  return <><div className="text-center text-xs" role="status">{zone}</div>
    <main>{session
      ? <AdminCommandCenter key={session.user.id} todayISO={todayISO} session={session} setSession={setSession} />
      : <StaffAuthGate onAuthenticated={setSession} />}</main></>;
}
