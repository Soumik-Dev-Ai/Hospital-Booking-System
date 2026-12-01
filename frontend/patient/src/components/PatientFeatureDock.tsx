import { useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import type { LiveEvent } from "../lib/useLiveUpdates";

interface Props {
  connected: boolean;
  events: LiveEvent[];
}

export function PatientFeatureDock({ connected, events }: Props) {
  const [open, setOpen] = useState(false);

  const labelFor = (e: LiveEvent) => {
    const t = String(e.type || "").replace(/\./g, " · ");
    return `${t} synced live`;
  };

  return (
    <section className="mb-6 rounded-2xl border border-forest-900/8 bg-white/55 p-4 shadow-[0_20px_50px_-34px_rgba(18,43,34,0.45)] backdrop-blur-xl">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="flex items-center gap-2 text-[10px] font-bold uppercase tracking-[0.2em] text-forest-400">
            <span
              className={`inline-block h-2 w-2 rounded-full ${
                connected ? "bg-emerald-500 shadow-[0_0_8px_rgba(16,185,129,0.7)]" : "bg-champagne-400"
              }`}
            />
            {connected ? "Portal Pusher · Live" : "Care Coordination"}
          </p>
          <p className="mt-1 text-sm font-semibold text-forest-950">
            {events.length > 0 ? labelFor(events[0]) : "Your care team & schedule are in sync."}
          </p>
        </div>
        <button
          type="button"
          onClick={() => setOpen((value) => !value)}
          className="min-h-[44px] rounded-full border border-forest-900/10 px-4 py-2 text-[11px] font-semibold text-forest-600 transition hover:bg-forest-600/[0.05]"
        >
          {open ? "Hide stream" : events.length ? `${events.length} live update${events.length === 1 ? "" : "s"}` : "Live status"}
        </button>
      </div>
      <AnimatePresence>
        {open && (
          <motion.div
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            className="overflow-hidden"
          >
            <div className="mt-3 space-y-2 border-t border-forest-900/8 pt-3">
              {(events.length > 0
                ? events.map(labelFor)
                : ["Connected to Aurelis Portal Pusher. Appointment, checklist, and prescription changes appear automatically."]
              ).map((text, index) => (
                <motion.p
                  key={`${text}-${index}`}
                  initial={{ opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ delay: index * 0.04 }}
                  className="text-xs text-forest-600"
                >
                  {text}
                </motion.p>
              ))}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </section>
  );
}
