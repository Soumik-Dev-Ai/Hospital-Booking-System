"use client";

import { useEffect, useState } from "react";
import { AdminCommandCenter } from "@/components/admin/AdminCommandCenter";
import { isoFromUTC } from "@/lib/utils";

export default function AdminPage() {
  const [todayISO, setTodayISO] = useState(() => isoFromUTC(new Date()));

  useEffect(() => {
    setTodayISO(isoFromUTC(new Date()));
  }, []);

  return <AdminCommandCenter todayISO={todayISO} />;
}
