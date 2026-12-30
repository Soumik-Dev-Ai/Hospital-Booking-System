import { readWithBackoff } from "../../../clinic";
export const API_BASE = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/+$/, "");

const SESSION_KEY = "aurelis.session.v1";
const LEGACY_KEYS = ["aurelis_token", "aurelis_role", "aurelis_name", "admin_token", "token", "doctor_token"];

export type StoredSession = {
  token: string;
  user: {
    id: string;
    fullName: string;
    accountName: string;
    email: string;
    role: "patient" | "doctor" | "admin";
  };
};

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

export function getStoredSession(): StoredSession | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = localStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as StoredSession;
    return parsed?.token ? parsed : null;
  } catch {
    return null;
  }
}

export function setStoredSession(session: StoredSession): void {
  if (typeof window === "undefined") return;
  try {
    localStorage.setItem(SESSION_KEY, JSON.stringify(session));
    localStorage.setItem("aurelis_token", session.token);
    localStorage.setItem("aurelis_role", session.user.role);
    localStorage.setItem("aurelis_name", session.user.fullName);
  } catch {
    // ignore storage quota errors
  }
}

export function clearAuthStorage(): void {
  if (typeof window === "undefined") return;
  try {
    localStorage.removeItem(SESSION_KEY);
    for (const k of LEGACY_KEYS) localStorage.removeItem(k);
  } catch {
    // ignore
  }
}

export async function logoutSession(): Promise<void> {
  const session = getStoredSession();
  clearAuthStorage();
  if (session?.token) {
    await fetch(`${API_BASE}/api/v1/auth/logout`, {
      method: "POST",
      headers: { Authorization: `Bearer ${session.token}` },
      keepalive: true,
    }).catch(() => {});
  }
}

export function getAuthToken(): string | null {
  const s = getStoredSession();
  if (s?.token) return s.token;
  if (typeof window === "undefined") return null;
  return localStorage.getItem("aurelis_token");
}

export async function apiFetch<T>(path: string, options: RequestInit = {}, timeoutMs = 45000): Promise<T> {
  const token = getAuthToken();
  const headers = new Headers(options.headers);
  if (!headers.has("Content-Type") && !(options.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  if (token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);

  try {
    const response = await readWithBackoff(`${API_BASE}${path}`, {
      ...options,
      headers,
      signal: options.signal ? AbortSignal.any([controller.signal, options.signal]) : controller.signal,
    });
    const raw = await response.text();
    let parsed: unknown = null;
    try {
      parsed = raw ? JSON.parse(raw) : null;
    } catch {
      parsed = raw;
    }

    if (response.status === 401) {
      clearAuthStorage();
      throw new ApiError("Session expired. Please sign in again.", 401);
    }

    if (response.status === 429) {
      const wait = Number(response.headers.get("Retry-After"));
      throw new ApiError(wait > 0 ? "Busy. Please retry in " + wait + " seconds." : "Busy. Please retry shortly.",429);
    }
    if (!response.ok) {
      const msg =
        typeof parsed === "object" && parsed && "detail" in parsed
          ? String((parsed as { detail?: unknown }).detail)
          : String(parsed || response.statusText || `HTTP ${response.status}`);
      throw new ApiError(msg, response.status);
    }

    return parsed as T;
  } catch (err) {
    if (err instanceof ApiError) throw err;
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new ApiError("Server waking up or request timed out. Please retry.", 504);
    }
    throw new ApiError("Unable to reach server. Please retry.", 503);
  } finally {
    window.clearTimeout(timer);
  }
}

export interface LiveSystemHealth {
  postgres_connected: boolean;
  gmail_watch_active: boolean;
  gmail_watch_expiration?: string | null;
  ai_openrouter?: string;
  ai_nim?: string;
  ai_groq?: string;
  ai_cerebras?: string;
  ai_provider_distribution?: Record<string, number>;
  last_sheets_sync_at?: string | null;
  last_sheets_sync_ok?: boolean | null;
  recent_cron_runs?: Array<{ id: string; status: string; date: string }>;
  http_metrics?: { total_requests?: number; avg_latency_ms?: number };
}

export interface LiveAuditLog {
  id: string;
  created_at: string;
  actor_type: string;
  action: string;
  entity_type: string;
  entity_id: string;
  metadata?: Record<string, any> | null;
  details?: Record<string, any> | null;
}

export interface LiveStaffUser {
  id: string;
  email: string;
  role: string;
  full_name?: string | null;
  doctor_id?: string | null;
  created_at?: string;
}

export interface LiveDoctor {
  id: string;
  email: string;
  full_name: string;
  specialty?: string | null;
  bio?: string | null;
  price_per_visit?: number | null;
}

export interface LiveClinicSettings {
  warning_hours_before: number;
  reminder_hours_before: number;
  compliance_threshold_pct: number;
  daily_cron_time: string;
  dry_run_mode: boolean;
}

export async function fetchLiveSystemHealth(): Promise<LiveSystemHealth | null> {
  try {
    return await apiFetch<LiveSystemHealth>("/api/admin/system-health");
  } catch {
    return null;
  }
}

export async function fetchLiveAuditLogs(): Promise<LiveAuditLog[] | null> {
  try {
    const res = await apiFetch<{ items: LiveAuditLog[] }>("/api/audit-log?page=1&page_size=50");
    return res.items || [];
  } catch {
    return null;
  }
}

export async function fetchLiveStaffUsers(): Promise<LiveStaffUser[] | null> {
  try {
    return await apiFetch<LiveStaffUser[]>("/api/admin/staff-users");
  } catch {
    return null;
  }
}

export async function createLiveStaffUser(payload: {
  email: string;
  full_name: string;
  role: string;
  password: string;
  doctor_id?: string | null;
}): Promise<LiveStaffUser> {
  return await apiFetch<LiveStaffUser>("/api/admin/staff-users", {
    method: "POST",
    body: JSON.stringify({
      email: payload.email.trim().toLowerCase(),
      full_name: payload.full_name.trim(),
      role: payload.role,
      password: payload.password,
      doctor_id: payload.role.toUpperCase() === "DOCTOR" ? payload.doctor_id || null : null,
    }),
  });
}

export async function deleteLiveStaffUser(userId: string): Promise<void> {
  await apiFetch(`/api/admin/staff-users/${encodeURIComponent(userId)}`, { method: "DELETE" });
}

export async function fetchLiveDoctors(): Promise<LiveDoctor[] | null> {
  try {
    return await apiFetch<LiveDoctor[]>("/api/admin/doctors");
  } catch {
    return null;
  }
}

export async function createLiveDoctor(payload: {
  email: string;
  full_name: string;
  specialty?: string;
  price_per_visit?: number;
}): Promise<LiveDoctor> {
  return await apiFetch<LiveDoctor>("/api/admin/doctors", {
    method: "POST",
    body: JSON.stringify({
      email: payload.email.trim().toLowerCase(),
      full_name: payload.full_name.trim(),
      specialty: payload.specialty || "General Medicine",
      price_per_visit: payload.price_per_visit || 240,
    }),
  });
}

export async function deleteLiveDoctor(doctorId: string): Promise<void> {
  await apiFetch(`/api/admin/doctors/${encodeURIComponent(doctorId)}`, { method: "DELETE" });
}

export async function fetchLiveSettings(): Promise<LiveClinicSettings | null> {
  try {
    return await apiFetch<LiveClinicSettings>("/api/settings");
  } catch {
    return null;
  }
}

export async function saveLiveSettings(payload: LiveClinicSettings): Promise<LiveClinicSettings> {
  return await apiFetch<LiveClinicSettings>("/api/settings", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function overrideAppointment(
  appointmentId: string,
  action: "mark_compliant" | "prevent_cancellation",
  reason: string
): Promise<void> {
  await apiFetch(`/api/appointments/${encodeURIComponent(appointmentId)}/override`, {
    method: "POST",
    body: JSON.stringify({ action, reason }),
  });
}

export async function forceCancelAppointment(appointmentId: string): Promise<void> {
  await apiFetch(`/api/appointments/${encodeURIComponent(appointmentId)}/force-cancel`, {
    method: "POST",
  });
}

export async function downloadLiveAuditCsv(): Promise<boolean> {
  const token = getAuthToken();
  try {
    const headers: Record<string, string> = {};
    if (token) headers["Authorization"] = `Bearer ${token}`;
    const res = await fetch(`${API_BASE}/api/export/audit.csv`, { headers });
    if (!res.ok) throw new Error("CSV download request failed");
    const blob = await res.blob();
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `aurelis-audit-trail-${new Date().toISOString().split("T")[0]}.csv`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    window.URL.revokeObjectURL(url);
    return true;
  } catch {
    return false;
  }
}
