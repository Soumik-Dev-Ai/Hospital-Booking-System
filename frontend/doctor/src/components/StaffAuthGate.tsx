import { useState, type FormEvent } from "react";
import { motion } from "framer-motion";
import { API_BASE, apiFetch, setStoredSession, type StoredSession } from "../lib/api";

type StaffTokenOut = {
  access_token: string;
  role?: string;
  full_name?: string;
  name?: string;
  doctor_id?: string | null;
  email?: string;
};

interface Props {
  onAuthenticated: (session: StoredSession) => void;
}

export function StaffAuthGate({ onAuthenticated }: Props) {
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
      const res = await apiFetch<StaffTokenOut>("/api/v1/auth/staff/login", {
        method: "POST",
        body: JSON.stringify({ email: normalized, password }),
      });
      const rawRole = String(res.role || "doctor").toLowerCase();
      const role: "doctor" | "admin" = rawRole === "admin" ? "admin" : "doctor";
      const session: StoredSession = {
        token: res.access_token,
        user: {
          id: res.doctor_id || normalized,
          fullName: res.full_name || res.name || normalized.split("@")[0] || "Physician",
          accountName: normalized,
          email: normalized,
          role,
        },
      };
      setStoredSession(session);
      onAuthenticated(session);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Staff sign-in failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="relative flex min-h-screen items-center justify-center bg-forest-950 px-4 py-12 text-alabaster">
      <div
        className="pointer-events-none fixed inset-0"
        style={{
          background:
            "radial-gradient(60% 45% at 18% 12%, rgba(210,174,116,0.12), transparent), radial-gradient(55% 50% at 82% 88%, rgba(43,95,74,0.22), transparent)",
        }}
      />
      <motion.div
        initial={{ opacity: 0, y: 18, scale: 0.98 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        transition={{ type: "spring", stiffness: 220, damping: 24 }}
        className="glass-strong relative z-10 w-full max-w-md rounded-3xl p-7 sm:p-9"
      >
        <div className="flex items-center justify-between gap-3">
          <div>
            <p className="text-[10px] font-bold uppercase tracking-[0.26em] text-gold">
              Aurelis · Clinical Workspace
            </p>
            <h1 className="mt-1.5 font-display text-2xl font-medium text-alabaster">
              Physician & Staff Sign-In
            </h1>
          </div>
          <a
            href="/"
            className="btn-ghost min-h-[44px] px-4 py-2 text-xs font-semibold"
          >
            Home
          </a>
        </div>

        <form onSubmit={handleSubmit} className="mt-6 space-y-4">
          <div>
            <label htmlFor="doc-email" className="field-label">
              Clinic Email
            </label>
            <input
              id="doc-email"
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="doctor@aurelis.health"
              className="field-input min-h-[44px]"
            />
          </div>
          <div>
            <label htmlFor="doc-password" className="field-label">
              Password
            </label>
            <input
              id="doc-password"
              type="password"
              required
              maxLength={72}
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Enter password"
              className="field-input min-h-[44px]"
            />
          </div>

          {error && (
            <p role="alert" className="rounded-xl border border-crimson/40 bg-crimson/15 px-3.5 py-2.5 text-xs font-medium text-alabaster">
              {error}
            </p>
          )}

          <button type="submit" disabled={busy} className="btn-gold min-h-[44px] w-full text-xs uppercase tracking-[0.16em]">
            {busy ? "Signing in…" : "Enter Clinical Console"}
          </button>
        </form>

        <div className="mt-5 border-t border-white/10 pt-4">
          <a
            href={`${API_BASE}/api/v1/auth/google/login?role=doctor`}
            className="btn-ghost min-h-[44px] w-full text-xs font-semibold uppercase tracking-[0.12em]"
          >
            Continue with Google Workspace
          </a>
        </div>
      </motion.div>
    </div>
  );
}
