import { useState } from "react";
import { motion, AnimatePresence } from "framer-motion";
import { setPatientPassword } from "../lib/backend";

export function SetPasswordBanner() {
  const [visible, setVisible] = useState(
    () =>
      typeof window !== "undefined" &&
      localStorage.getItem("aurelis.password.set") !== "true" &&
      sessionStorage.getItem("aurelis.magic.completed") === "true"
  );
  const [value, setValue] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  return (
    <AnimatePresence>
      {visible && (
        <motion.div
          initial={{ height: 0, opacity: 0 }}
          animate={{ height: "auto", opacity: 1 }}
          exit={{ height: 0, opacity: 0 }}
          className="relative z-30 overflow-hidden border-b border-champagne-400/20 bg-champagne-400/10"
        >
          <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-3 px-4 py-3 text-sm text-forest-950 md:px-6">
            <span className="font-semibold">Set a password for faster logins next time.</span>
            <input
              aria-label="New password"
              type="password"
              minLength={8}
              maxLength={72}
              value={value}
              onChange={(event) => setValue(event.target.value)}
              placeholder="Min 8 chars (upper, lower, digit)"
              className="min-h-[44px] min-w-[210px] flex-1 rounded-full border border-forest-900/12 bg-white/75 px-4 py-2 text-xs outline-none focus:ring-2 focus:ring-champagne-400/50"
            />
            <button
              type="button"
              disabled={saving}
              onClick={async () => {
                setSaving(true);
                setError("");
                try {
                  if (value.length < 8) {
                    throw new Error("Password must be at least 8 characters.");
                  }
                  await setPatientPassword(value);
                  localStorage.setItem("aurelis.password.set", "true");
                  sessionStorage.removeItem("aurelis.magic.completed");
                  setVisible(false);
                } catch (err) {
                  setError(err instanceof Error ? err.message : "Unable to save password.");
                } finally {
                  setSaving(false);
                }
              }}
              className="min-h-[44px] rounded-full bg-forest-950 px-5 py-2 text-xs font-bold text-alabaster-50 transition hover:bg-forest-800 disabled:opacity-60"
            >
              {saving ? "Saving…" : "Save password"}
            </button>
            <button
              type="button"
              aria-label="Dismiss password banner"
              onClick={() => {
                sessionStorage.removeItem("aurelis.magic.completed");
                setVisible(false);
              }}
              className="min-h-[44px] min-w-[44px] rounded-full px-2 py-1 text-forest-600 hover:text-forest-950"
            >
              ×
            </button>
            {error && <span className="basis-full text-xs font-medium text-red-700">{error}</span>}
          </div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
