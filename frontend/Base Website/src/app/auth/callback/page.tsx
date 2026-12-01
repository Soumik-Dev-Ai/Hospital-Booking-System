"use client";

import { Suspense, useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { motion } from "motion/react";
import { useAuth, dashPath } from "@/components/providers/AuthProvider";
import { apiExchangeGoogleCode } from "@/lib/client-api";
import type { Role } from "@/lib/types";

const ALLOWED_ROLES = new Set<Role>(["patient", "doctor", "admin"]);

function AuthCallbackContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { setAuthOpen, setSessionDirect } = useAuth();
  const [status, setStatus] = useState<"processing" | "success" | "error">("processing");
  const [errorMsg, setErrorMsg] = useState("Returning to home page...");
  const [roleDest, setRoleDest] = useState<Role>("patient");

  useEffect(() => {
    const code = searchParams.get("code");
    const errParam = searchParams.get("error");

    if (!code || errParam) {
      setStatus("error");
      setErrorMsg(errParam || "Authorization code missing or expired.");
      const t = window.setTimeout(() => router.push("/"), 2600);
      return () => window.clearTimeout(t);
    }

    let cancelled = false;
    apiExchangeGoogleCode(code)
      .then((session) => {
        if (cancelled) return;
        const safeRole: Role = ALLOWED_ROLES.has(session.user.role) ? session.user.role : "patient";
        setSessionDirect({ ...session, user: { ...session.user, role: safeRole } });
        setAuthOpen(false);
        setRoleDest(safeRole);
        setStatus("success");
        window.setTimeout(() => {
          if (!cancelled) window.location.href = dashPath(safeRole);
        }, 1200);
      })
      .catch((err) => {
        if (cancelled) return;
        setStatus("error");
        setErrorMsg(err instanceof Error ? err.message : "Authentication failed.");
        window.setTimeout(() => router.push("/"), 2800);
      });

    return () => {
      cancelled = true;
    };
  }, [searchParams, router, setAuthOpen, setSessionDirect]);

  return (
    <div className="flex min-h-screen items-center justify-center overflow-hidden bg-[#050B08] font-sans">
      <motion.div
        initial={{ opacity: 0, scale: 0.9, y: 20 }}
        animate={{ opacity: 1, scale: 1, y: 0 }}
        transition={{ duration: 0.6, ease: [0.16, 1, 0.3, 1] }}
        className="relative flex flex-col items-center p-8 text-center"
      >
        {status === "processing" && (
          <motion.div
            animate={{ rotate: 360 }}
            transition={{ repeat: Infinity, duration: 1.4, ease: "linear" }}
            className="mb-6 h-16 w-16 rounded-full border-4 border-[#C8B08F]/20 border-t-[#C8B08F]"
          />
        )}

        {status === "success" && (
          <div className="relative mb-8">
            <motion.div
              initial={{ scale: 0 }}
              animate={{ scale: [0, 1.15, 1] }}
              transition={{ duration: 0.5, ease: "circOut" }}
              className="flex h-24 w-24 items-center justify-center rounded-full bg-gradient-to-tr from-[#9B8766] to-[#C8B08F] shadow-[0_0_40px_rgba(200,176,143,0.3)]"
            >
              <svg viewBox="0 0 50 50" className="h-12 w-12 text-[#050B08]" fill="none" stroke="currentColor" strokeWidth="4" strokeLinecap="round" strokeLinejoin="round">
                <path d="M14.1 27.2l7.1 7.2 16.7-16.8" />
              </svg>
            </motion.div>
          </div>
        )}

        {status === "error" && (
          <div className="mb-8 flex h-24 w-24 items-center justify-center rounded-full border border-red-500 bg-red-900/30 text-3xl text-red-400">
            !
          </div>
        )}

        <h1 className="mb-3 font-serif text-3xl tracking-wide text-[#F4F0EA]">
          {status === "processing" ? "Authenticating..." : status === "success" ? "Sign in successful" : "Authentication failed"}
        </h1>
        <p className="max-w-sm text-[#9CA3AF]">
          {status === "processing"
            ? "Exchanging verified session credentials."
            : status === "success"
              ? `Redirecting to your ${roleDest} dashboard...`
              : errorMsg}
        </p>
      </motion.div>
    </div>
  );
}

export default function AuthCallbackPage() {
  return (
    <Suspense
      fallback={
        <div className="flex min-h-screen items-center justify-center bg-[#050B08]">
          <div className="h-16 w-16 animate-spin rounded-full border-4 border-[#C8B08F]/20 border-t-[#C8B08F]" />
        </div>
      }
    >
      <AuthCallbackContent />
    </Suspense>
  );
}
