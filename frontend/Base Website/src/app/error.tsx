"use client";

import { useEffect } from "react";

export default function GlobalError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    const loader = document.getElementById("app-loader");
    if (loader?.parentNode) loader.parentNode.removeChild(loader);
  }, []);

  return (
    <div className="flex min-h-screen items-center justify-center bg-forest-950 p-6 text-alabaster">
      <div className="glass-deep max-w-md rounded-[28px] border border-alabaster/15 p-8 text-center">
        <p className="eyebrow">Recovery</p>
        <h1 className="mt-3 font-display text-3xl text-alabaster">Aurelis encountered an interruption</h1>
        <p className="mt-3 text-sm leading-relaxed text-alabaster/65">
          {error.message || "An unexpected interface error occurred."}
        </p>
        <div className="mt-6 flex flex-wrap justify-center gap-3">
          <button
            type="button"
            onClick={() => reset()}
            className="btn btn-gold min-h-[44px] px-6 py-2.5 text-xs uppercase tracking-wider"
          >
            Retry view
          </button>
          <a
            href="/"
            className="min-h-[44px] rounded-full border border-alabaster/20 px-6 py-2.5 text-xs font-semibold uppercase tracking-wider text-alabaster/80 hover:border-gold/50"
          >
            Return home
          </a>
        </div>
      </div>
    </div>
  );
}
