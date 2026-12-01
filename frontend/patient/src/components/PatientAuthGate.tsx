import { useState, type FormEvent } from "react";
import { motion } from "framer-motion";
import { API_BASE, apiFetch, setStoredSession, type StoredSession } from "../lib/api";

type TabMode = "login" | "signup" | "magic";

type TokenOut = {
  access_token: string;
  patient_id?: string;
  full_name?: string;
  email?: string;
  role?: string;
};

interface Props {
  onAuthenticated: (session: StoredSession) => void;
}

export function PatientAuthGate({ onAuthenticated }: Props) {
  const [tab, setTab] = useState<TabMode>("login");
  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [otp, setOtp] = useState("");
  const [magicSent, setMagicSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);

  const finishToken = (res: TokenOut, fallbackEmail: string, fallbackName?: string, fromMagic = false) => {
    const cleanEmail = (res.email || fallbackEmail).trim().toLowerCase();
    const session: StoredSession = {
      token: res.access_token,
      user: {
        id: res.patient_id || cleanEmail,
        fullName: res.full_name || fallbackName || cleanEmail.split("@")[0] || "Patient",
        accountName: cleanEmail,
        email: cleanEmail,
        role: "patient",
      },
    };
    setStoredSession(session);
    if (fromMagic) {
      sessionStorage.setItem("aurelis.magic.completed", "true");
    }
    onAuthenticated(session);
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setInfo(null);
    setBusy(true);
    try {
      const normalized = email.trim().toLowerCase();
      if (tab === "login") {
        const res = await apiFetch<TokenOut>("/api/patient/login", {
          method: "POST",
          body: JSON.stringify({ email: normalized, password }),
        });
        finishToken(res, normalized);
      } else if (tab === "signup") {
        if (password.length < 8) {
          throw new Error("Password must be at least 8 characters (include upper, lower, and a digit).");
        }
        const res = await apiFetch<TokenOut>("/api/patient/register", {
          method: "POST",
          body: JSON.stringify({ email: normalized, password, full_name: fullName.trim() }),
        });
        finishToken(res, normalized, fullName.trim());
      } else if (!magicSent) {
        await apiFetch("/api/patient/magic-link", {
          method: "POST",
          body: JSON.stringify({ email: normalized }),
        });
        setMagicSent(true);
        setInfo("If an account matches this email, a 6-character code has been dispatched.");
      } else {
        const res = await apiFetch<TokenOut>("/api/patient/magic-link/verify", {
          method: "POST",
          body: JSON.stringify({ email: normalized, code: otp.trim().toUpperCase() }),
        });
        finishToken(res, normalized, undefined, true);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Authentication failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="relative flex min-h-screen items-center justify-center bg-alabaster-50 px-4 py-12 text-forest-950">
      <div
        className="pointer-events-none fixed inset-0"
        style={{
          background:
            "radial-gradient(60% 45% at 15% 10%, rgba(199,163,92,0.12), transparent), radial-gradient(60% 50% at 85% 90%, rgba(17,40,30,0.08), transparent)",
        }}
      />
      <motion.div
        initial={{ opacity: 0, y: 18, scale: 0.98 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        transition={{ type: "spring", stiffness: 220, damping: 24 }}
        className="relative z-10 w-full max-w-md rounded-3xl border border-forest-900/12 bg-white/85 p-7 shadow-[0_32px_90px_-32px_rgba(17,40,30,0.35)] backdrop-blur-xl sm:p-9"
      >
        <div className="flex items-center justify-between gap-3">
          <div>
            <p className="text-[10px] font-bold uppercase tracking-[0.26em] text-champagne-600">
              Aurelis · Patient Vault
            </p>
            <h1 className="mt-1.5 font-serif text-2xl font-semibold text-forest-950">
              {tab === "login" ? "Sign in to your care" : tab === "signup" ? "Open your patient account" : "Magic OTP sign-in"}
            </h1>
          </div>
          <a
            href="/"
            className="inline-flex min-h-[44px] items-center rounded-full border border-forest-900/12 px-3.5 text-xs font-semibold text-forest-700 transition hover:bg-forest-900/5"
          >
            Home
          </a>
        </div>

        <div className="mt-6 grid grid-cols-3 gap-1.5 rounded-2xl border border-forest-900/10 bg-alabaster-100/80 p-1">
          {(
            [
              ["login", "Sign in"],
              ["signup", "Register"],
              ["magic", "OTP code"],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => {
                setTab(id);
                setError(null);
                setInfo(null);
              }}
              className={`min-h-[44px] rounded-xl text-xs font-bold uppercase tracking-[0.12em] transition ${
                tab === id
                  ? "bg-forest-900 text-alabaster-50 shadow-sm"
                  : "text-forest-700 hover:text-forest-950"
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        <form onSubmit={handleSubmit} className="mt-5 space-y-4">
          {tab === "signup" && (
            <div>
              <label htmlFor="pt-name" className="block text-[11px] font-bold uppercase tracking-[0.16em] text-forest-700">
                Full name
              </label>
              <input
                id="pt-name"
                type="text"
                required
                value={fullName}
                onChange={(e) => setFullName(e.target.value)}
                placeholder="Your full name"
                className="mt-1.5 min-h-[44px] w-full rounded-xl border border-forest-900/15 bg-white px-3.5 text-sm text-forest-950 outline-none focus:border-champagne-500 focus:ring-2 focus:ring-champagne-400/25"
              />
            </div>
          )}

          <div>
            <label htmlFor="pt-email" className="block text-[11px] font-bold uppercase tracking-[0.16em] text-forest-700">
              Email address
            </label>
            <input
              id="pt-email"
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="patient@example.com"
              className="mt-1.5 min-h-[44px] w-full rounded-xl border border-forest-900/15 bg-white px-3.5 text-sm text-forest-950 outline-none focus:border-champagne-500 focus:ring-2 focus:ring-champagne-400/25"
            />
          </div>

          {tab !== "magic" && (
            <div>
              <label htmlFor="pt-password" className="block text-[11px] font-bold uppercase tracking-[0.16em] text-forest-700">
                Password
              </label>
              <input
                id="pt-password"
                type="password"
                required
                minLength={tab === "signup" ? 8 : 1}
                maxLength={72}
                autoComplete={tab === "signup" ? "new-password" : "current-password"}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder={tab === "signup" ? "Min 8 chars, upper/lower/digit" : "Enter password"}
                className="mt-1.5 min-h-[44px] w-full rounded-xl border border-forest-900/15 bg-white px-3.5 text-sm text-forest-950 outline-none focus:border-champagne-500 focus:ring-2 focus:ring-champagne-400/25"
              />
            </div>
          )}

          {tab === "magic" && magicSent && (
            <div>
              <label htmlFor="pt-otp" className="block text-[11px] font-bold uppercase tracking-[0.16em] text-forest-700">
                6-character OTP
              </label>
              <input
                id="pt-otp"
                type="text"
                required
                value={otp}
                onChange={(e) => setOtp(e.target.value)}
                placeholder="ABCDEF"
                className="mt-1.5 min-h-[44px] w-full rounded-xl border border-forest-900/15 bg-white px-3.5 font-mono text-sm uppercase tracking-widest text-forest-950 outline-none focus:border-champagne-500 focus:ring-2 focus:ring-champagne-400/25"
              />
            </div>
          )}

          {error && (
            <p role="alert" className="rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs font-medium text-red-800">
              {error}
            </p>
          )}
          {info && (
            <p className="rounded-xl border border-forest-900/12 bg-forest-50 px-3.5 py-2.5 text-xs font-medium text-forest-800">
              {info}
            </p>
          )}

          <button
            type="submit"
            disabled={busy}
            className="min-h-[44px] w-full rounded-full bg-forest-900 px-6 py-3 text-xs font-bold uppercase tracking-[0.18em] text-alabaster-50 shadow-lg shadow-forest-900/25 transition hover:bg-forest-800 disabled:opacity-60"
          >
            {busy
              ? "Please wait…"
              : tab === "login"
                ? "Sign in"
                : tab === "signup"
                  ? "Create account"
                  : magicSent
                    ? "Verify & continue"
                    : "Send OTP code"}
          </button>
        </form>

        <div className="mt-5 border-t border-forest-900/10 pt-4">
          <a
            href={`${API_BASE}/api/v1/auth/google/login?role=patient`}
            className="flex min-h-[44px] w-full items-center justify-center gap-2.5 rounded-full border border-forest-900/15 bg-white px-4 text-xs font-bold uppercase tracking-[0.14em] text-forest-900 transition hover:bg-alabaster-100"
          >
            Continue with Google
          </a>
        </div>
      </motion.div>
    </div>
  );
}
