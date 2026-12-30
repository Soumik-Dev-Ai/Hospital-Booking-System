import { useCallback, useEffect, useRef, useState } from "react";
import { API_BASE, getStoredSession } from "./api";

export type LiveEvent = {
  type:
    | "appointment.created"
    | "appointment.cancelled"
    | "appointment.rescheduled"
    | "appointment.completed"
    | "appointment.overridden"
    | "checklist.assigned"
    | "checklist.submitted"
    | "prescription.issued"
    | "cron.enforcement.completed"
    | string;
  payload: Record<string, unknown>;
};

export function useLiveUpdates(enabled: boolean, onEvent?: (event: LiveEvent) => void) {
  const [connected, setConnected] = useState(false);
  const [lastEvent, setLastEvent] = useState<LiveEvent | null>(null);
  const onEventRef = useRef(onEvent);
  onEventRef.current = onEvent;

  const handle = useCallback((event: LiveEvent) => {
    setLastEvent(event);
    onEventRef.current?.(event);
  }, []);

  useEffect(() => {
    if (!enabled) {
      setConnected(false);
      return;
    }

    let active = true;
    let ws: WebSocket | null = null;
    let retryTimer: number | null = null;
    let pingTimer: number | null = null;
    let attempt = 0;
    let pending: LiveEvent | undefined;
    let flush: number | undefined;
    const sync = { type: "sync.required", payload: {} };
    const queue = (event: LiveEvent) => {
      pending = pending ? sync : event;
      if (flush !== undefined) return;
      flush = window.setTimeout(() => {
        flush = undefined;
        if (active && pending) handle(pending);
        pending = undefined;
      }, 180);
    };
    const resume = () => { if (!document.hidden) queue(sync); };
    document.addEventListener("visibilitychange", resume);

    const connect = () => {
      if (!active) return;
      const session = getStoredSession();
      if (!session?.token) return;

      const wsBase = API_BASE.replace(/^http/i, "ws");
      const url = `${wsBase}/api/live?token=${encodeURIComponent(session.token)}`;

      try {
        ws = new WebSocket(url);
      } catch {
        setConnected(false);
        return;
      }

      ws.onopen = () => {
        if (!active) return;
        if (attempt) queue(sync);
        attempt = 0;
        setConnected(true);
        pingTimer = window.setInterval(() => {
          if (ws?.readyState === WebSocket.OPEN) {
            ws.send("ping");
          }
        }, 25000);
      };

      ws.onmessage = (msg) => {
        if (!active || msg.data === "pong") return;
        try {
          const data = JSON.parse(msg.data) as { type?: string; event?: string; data?: Record<string, unknown> };
          const evType = data?.type ?? data?.event;
          if (evType && evType !== "pong") {
            queue({ type: evType, payload: data.data ?? {} });
          }
        } catch {
          // ignore non-JSON frames
        }
      };

      ws.onclose = () => {
        if (pingTimer) window.clearInterval(pingTimer);
        pingTimer = null;
        if (!active) return;
        setConnected(false);
        attempt += 1;
        const delay = Math.min(30000, 1000 * Math.pow(2, attempt));
        retryTimer = window.setTimeout(connect, delay);
      };

      ws.onerror = () => {
        ws?.close();
      };
    };

    connect();
    return () => {
      active = false;
      document.removeEventListener("visibilitychange", resume);
      window.clearTimeout(flush);
      setConnected(false);
      if (retryTimer) window.clearTimeout(retryTimer);
      if (pingTimer) window.clearInterval(pingTimer);
      ws?.close();
    };
  }, [enabled, handle]);

  return { connected, lastEvent };
}
