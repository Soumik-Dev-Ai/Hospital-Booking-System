"use client";

import { useState, type FormEvent } from "react";
import { motion } from "framer-motion";
import { API_BASE, setStoredSession, type StoredSession } from "@/lib/api";

type StaffTokenOut = {
  access_token: string;
  role?: string;
  full_name?: string;
  name?: string;
  doctor_id?: string | null;
  email?: string;
};

export function StaffAuthGate({
  onAuthenticated,
}: {
  onAuthenticated: (session: StoredSession) => void;
}) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const normalized = email.trim().toLowerCase();
      const res = await fetch(`${API_BASE}/api/v1/auth/staff/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: normalized, password }),
      });
      const data = (await res.json().catch(() => null)) as StaffTokenOut & { detail?: string } | null;
      if (!res.ok || !data?.access_token) {
        throw new Error(data?.detail || "Invalid administrator credentials");
      }
      const role = String(data.role || "").toLowerCase();
      if (role !== "admin") {
        throw new Error("Administrator role required for Admin Command Center.");
      }
      const session: StoredSession = {
        token: data.access_token,
        user: {
          id: data.doctor_id || normalized,
          fullName: data.full_name || data.name || "Clinic Administrator",
          accountName: normalized,
          email: normalized,
          role: "admin",
        },
      };
      setStoredSession(session);
      onAuthenticated(session);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="relative flex min-h-screen items-center justify-center bg-alabaster-100 px-4 py-12 text-ink-900">
      <motion.div
        initial={{ opacity: 0, y: 18, scale: 0.98 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        transition={{ type: "spring", stiffness: 220, damping: 24 }}
        className="w-full max-w-md rounded-3xl border border-forest-900/12 bg-white/85 p-7 shadow-[0_32px_90px_-32px_rgba(17,40,30,0.28)] backdrop-blur-xl sm:p-9"
      >
        <div className="flex items-center justify-between gap-3">
          <div>
            <p className="text-[10px] font-bold uppercase tracking-[0.26em] text-champagne-500">
              Aurelis · Operations
            </p>
            <h1 className="mt-1.5 font-display text-2xl font-semibold text-forest-950">
              Administrator Sign-In
            </h1>
          </div>
          <a
            href="/"
            className="inline-flex min-h-[44px] items-center rounded-full border border-forest-900/15 px-4 text-xs font-semibold text-forest-800 transition hover:bg-forest-900/5"
          >
            Home
          </a>
        </div>

        <form onSubmit={handleSubmit} className="mt-6 space-y-4">
          <div>
            <label htmlFor="adm-email" className="block text-[11px] font-bold uppercase tracking-[0.16em] text-forest-700">
              Admin Email
            </label>
            <input
              id="adm-email"
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="admin@aurelis.health"
              className="mt-1.5 min-h-[44px] w-full rounded-xl border border-forest-900/15 bg-white px-3.5 text-sm text-forest-950 outline-none focus:border-champagne-500 focus:ring-2 focus:ring-champagne-400/25"
            />
          </div>
          <div>
            <label htmlFor="adm-password" className="block text-[11px] font-bold uppercase tracking-[0.16em] text-forest-700">
              Password
            </label>
            <input
              id="adm-password"
              type="password"
              required
              maxLength={72}
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Enter password"
              className="mt-1.5 min-h-[44px] w-full rounded-xl border border-forest-900/15 bg-white px-3.5 text-sm text-forest-950 outline-none focus:border-champagne-500 focus:ring-2 focus:ring-champagne-400/25"
            />
          </div>

          {error && (
            <p role="alert" className="rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs font-medium text-red-800">
              {error}
            </p>
          )}

          <button
            type="submit"
            disabled={busy}
            className="min-h-[44px] w-full rounded-full bg-forest-900 px-6 text-xs font-bold uppercase tracking-[0.16em] text-alabaster-50 shadow-lg shadow-forest-900/25 transition hover:bg-forest-800 disabled:opacity-60"
          >
            {busy ? "Signing in…" : "Enter Command Center"}
          </button>
        </form>

        <div className="mt-5 border-t border-forest-900/10 pt-4">
          <a
            href={`${API_BASE}/api/v1/auth/google/login?role=admin`}
            className="flex min-h-[44px] w-full items-center justify-center rounded-full border border-forest-900/15 bg-white px-4 text-xs font-bold uppercase tracking-[0.12em] text-forest-900 transition hover:bg-alabaster-100"
          >
            Continue with Google Workspace
          </a>
        </div>
      </motion.div>
    </div>
  );
}
