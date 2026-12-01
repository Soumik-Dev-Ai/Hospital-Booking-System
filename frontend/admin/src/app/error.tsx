"use client";

import { useEffect } from "react";

export default function AdminError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    document.getElementById("app-loader")?.remove();
  }, []);

  return (
    <div className="flex min-h-screen items-center justify-center bg-alabaster-100 px-4 text-ink-900">
      <div className="w-full max-w-md rounded-3xl border border-forest-900/12 bg-white/85 p-8 text-center shadow-2xl backdrop-blur-xl">
        <p className="text-[11px] font-bold uppercase tracking-[0.26em] text-champagne-500">
          Aurelis · Operations Recovery
        </p>
        <h1 className="mt-3 font-display text-2xl font-semibold text-forest-950">
          Something interrupted the console
        </h1>
        <p className="mt-2 text-sm leading-relaxed text-ink-600">
          {error?.message || "An unexpected error occurred while loading admin telemetry."}
        </p>
        <div className="mt-6 flex flex-wrap justify-center gap-3">
          <button
            type="button"
            onClick={() => reset()}
            className="min-h-[44px] rounded-full bg-forest-900 px-5 py-2.5 text-xs font-bold uppercase tracking-[0.14em] text-alabaster-50 transition hover:bg-forest-800"
          >
            Retry view
          </button>
          <a
            href="/"
            className="inline-flex min-h-[44px] items-center rounded-full border border-forest-900/15 px-5 py-2.5 text-xs font-bold uppercase tracking-[0.14em] text-forest-800 transition hover:bg-forest-900/5"
          >
            Return home
          </a>
        </div>
      </div>
    </div>
  );
}
