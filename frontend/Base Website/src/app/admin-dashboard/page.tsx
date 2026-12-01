"use client";

import { useEffect } from "react";

export default function AdminDashboardPage() {
  useEffect(() => {
    window.location.replace("/admin/");
  }, []);

  return (
    <main className="mx-auto flex min-h-[60vh] max-w-xl flex-col items-center justify-center px-6 text-center text-alabaster/75">
      <p className="text-sm">Redirecting to Admin Console…</p>
    </main>
  );
}
