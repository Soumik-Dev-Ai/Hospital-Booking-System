import { readWithBackoff } from "../../../clinic";
const env = (import.meta as ImportMeta & { env?: { VITE_API_URL?: string; NEXT_PUBLIC_API_URL?: string } }).env;
export const API_BASE = (env?.VITE_API_URL || env?.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/+$/, "");

const SESSION_KEY = "aurelis.session.v1";
const LEGACY_KEYS = ["aurelis_token", "aurelis_role", "aurelis_name"];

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
  try {
    localStorage.removeItem(SESSION_KEY);
    for (const k of LEGACY_KEYS) localStorage.removeItem(k);
    sessionStorage.removeItem("aurelis.magic.completed");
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

export async function apiFetch<T>(path: string, options: RequestInit = {}, timeoutMs = 45000): Promise<T> {
  const session = getStoredSession();
  const headers = new Headers(options.headers);
  if (!headers.has("Content-Type") && !(options.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  if (session?.token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${session.token}`);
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
          : String(parsed || response.statusText || "Request failed");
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
