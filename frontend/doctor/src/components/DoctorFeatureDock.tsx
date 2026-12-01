import { useEffect, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { completeAppointmentApi, fetchTodayBriefing } from "../lib/backend";
import { todayKey, type Appointment } from "../lib/mock";

interface Props {
  appointments: Appointment[];
  connected: boolean;
  onToast?: (message: string) => void;
  onRefresh?: () => Promise<void> | void;
}

export function DoctorFeatureDock({ appointments, connected, onToast, onRefresh }: Props) {
  const [briefingOpen, setBriefingOpen] = useState(false);
  const [briefingText, setBriefingText] = useState<string | null>(null);
  const [selectedAptId, setSelectedAptId] = useState<string>("");
  const [completing, setCompleting] = useState(false);
  const [completed, setCompleted] = useState(false);
  const [prescription, setPrescription] = useState("");
  const [error, setError] = useState<string | null>(null);

  const activeApts = appointments.filter(
    (a) => a.status === "upcoming" || a.status === "in-progress"
  );

  useEffect(() => {
    if (!selectedAptId && activeApts[0]?.id) {
      setSelectedAptId(activeApts[0].id);
    }
  }, [activeApts, selectedAptId]);

  useEffect(() => {
    let active = true;
    fetchTodayBriefing(todayKey)
      .then((b) => {
        if (active && b?.summary_text) setBriefingText(b.summary_text);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  const todayCount = appointments.filter((a) => a.date === todayKey && a.status !== "cancelled").length;
  const inProgressCount = appointments.filter((a) => a.status === "in-progress").length;

  const handleComplete = async () => {
    if (!selectedAptId || !prescription.trim() || completing) return;
    setCompleting(true);
    setError(null);
    try {
      await completeAppointmentApi(selectedAptId, prescription.trim(), []);
      setCompleted(true);
      setPrescription("");
      onToast?.("Visit completed and prescription issued.");
      await onRefresh?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not complete appointment.");
    } finally {
      setCompleting(false);
    }
  };

  return (
    <section className="mb-7 grid gap-4 lg:grid-cols-[1.4fr_1fr]">
      <article className="glass rounded-3xl p-5 sm:p-6">
        <div className="flex items-start justify-between gap-4">
          <div>
            <p className="flex items-center gap-2 text-[10px] font-bold uppercase tracking-[0.2em] text-sage-dim">
              <span
                className={`inline-block h-2 w-2 rounded-full ${
                  connected ? "bg-mint shadow-[0_0_8px_rgba(142,211,176,0.8)]" : "bg-gold"
                }`}
              />
              {connected ? "Portal Pusher · Live" : "Today's briefing"}
            </p>
            <h2 className="mt-2 font-display text-2xl text-alabaster">A focused clinical day.</h2>
            <p className="mt-2 max-w-xl text-sm leading-relaxed text-sage">
              {todayCount} visit{todayCount === 1 ? "" : "s"} today · {activeApts.length} active queue ·{" "}
              {inProgressCount} intake ready.
            </p>
          </div>
          <span className="grid h-11 w-11 place-items-center rounded-2xl border border-gold/25 bg-gold/10 text-gold-soft">
            ▤
          </span>
        </div>
        <button
          type="button"
          onClick={() => setBriefingOpen((value) => !value)}
          className="mt-4 min-h-[44px] rounded-full text-xs font-bold text-gold-soft underline-offset-4 hover:underline"
        >
          {briefingOpen ? "Close briefing details" : "View clinical briefing"}
        </button>
        <AnimatePresence>
          {briefingOpen && (
            <motion.div
              initial={{ opacity: 0, height: 0 }}
              animate={{ opacity: 1, height: "auto" }}
              exit={{ opacity: 0, height: 0 }}
              className="overflow-hidden"
            >
              <p className="mt-3 border-t border-white/10 pt-3 text-sm leading-7 text-sage">
                {briefingText ||
                  "Morning and afternoon visits are synced from live patient records. Select any patient card below to inspect encrypted AI-parsed intake summaries before consultation."}
              </p>
            </motion.div>
          )}
        </AnimatePresence>
      </article>

      <article className="glass rounded-3xl p-5 sm:p-6">
        <div className="flex items-center justify-between">
          <div>
            <p className="text-[10px] font-bold uppercase tracking-[0.2em] text-sage-dim">
              Quick Complete
            </p>
            <p className="mt-1 text-sm font-semibold text-alabaster">Complete visit & issue Rx</p>
          </div>
          <span className={`h-2.5 w-2.5 rounded-full ${completed ? "bg-mint" : "bg-gold"}`} />
        </div>

        <AnimatePresence mode="wait">
          {completed ? (
            <motion.div
              key="done"
              initial={{ opacity: 0, y: 8 }}
              animate={{ opacity: 1, y: 0 }}
              className="mt-4 space-y-3 rounded-xl border border-mint/25 bg-mint/10 p-3.5 text-xs font-semibold text-mint"
            >
              <p>Visit marked COMPLETED & prescription saved to history.</p>
              <button
                type="button"
                onClick={() => setCompleted(false)}
                className="min-h-[36px] rounded-full border border-mint/30 px-3 text-[11px] text-alabaster"
              >
                Complete another
              </button>
            </motion.div>
          ) : (
            <motion.div key="form" className="mt-4 space-y-3">
              {activeApts.length > 0 ? (
                <select
                  aria-label="Appointment to complete"
                  value={selectedAptId}
                  onChange={(e) => setSelectedAptId(e.target.value)}
                  className="field-input min-h-[44px] py-2 text-xs"
                >
                  {activeApts.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.date} · {a.time} — {a.notes || a.type}
                    </option>
                  ))}
                </select>
              ) : (
                <p className="text-xs text-sage-dim">No active upcoming appointments right now.</p>
              )}
              <textarea
                aria-label="Prescription text"
                value={prescription}
                onChange={(event) => setPrescription(event.target.value)}
                placeholder="Clinical prescription / follow-up instructions"
                className="field-input min-h-[84px] text-xs"
              />
              {error && <p className="text-xs font-medium text-crimson">{error}</p>}
              <button
                type="button"
                disabled={completing || !selectedAptId || !prescription.trim()}
                onClick={() => void handleComplete()}
                className="btn-gold min-h-[44px] w-full text-xs uppercase tracking-[0.14em]"
              >
                {completing ? "Saving…" : "Complete & issue prescription"}
              </button>
            </motion.div>
          )}
        </AnimatePresence>
      </article>
    </section>
  );
}
