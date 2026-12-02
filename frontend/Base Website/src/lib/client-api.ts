import type { AuthUser, Role, Session } from "@/lib/types";

export const API_BASE = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/+$/, "");

export function pingBackend(): void {
  if (typeof window !== "undefined") {
    fetch(`${API_BASE}/health`, { method: "GET", keepalive: true }).catch(() => {});
  }
}

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

export interface LoginInput {
  accountName: string;
  password: string;
  role: Role;
}

export interface SignupInput {
  fullName: string;
  accountName: string;
  email: string;
  password: string;
  role: Role;
}

type TokenResponse = {
  access_token: string;
  patient_id?: string;
  full_name?: string;
  role?: string;
  doctor_id?: string | null;
  email?: string;
  name?: string;
};

export async function request<T>(path: string, options: RequestInit = {}, token?: string, timeoutMs = 45000): Promise<T> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  const headers = new Headers(options.headers);
  if (!headers.has("Content-Type") && !(options.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  if (token) headers.set("Authorization", `Bearer ${token}`);

  try {
    const res = await fetch(`${API_BASE}${path}`, { ...options, headers, signal: controller.signal });
    const raw = await res.text();
    let data: unknown = null;
    try {
      data = raw ? JSON.parse(raw) : null;
    } catch {
      data = raw;
    }
    if (!res.ok) {
      const msg =
        typeof data === "object" && data && "detail" in data
          ? String((data as { detail?: unknown }).detail)
          : String(data || res.statusText || "Request failed");
      throw new ApiError(msg, res.status);
    }
    return data as T;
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

export function userFromToken(token: string, role: Role, name?: string, email?: string, id?: string): AuthUser {
  let claims: Record<string, unknown> = {};
  try {
    claims = JSON.parse(atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/")));
  } catch {
    // ignore malformed JWT payload
  }
  const claimRole = String(claims.role || role).toLowerCase();
  const finalRole: Role = claimRole === "doctor" || claimRole === "admin" ? claimRole : "patient";
  const resolvedEmail = email || String(claims.sub || "");
  return {
    id: id || String(claims.sub || resolvedEmail || "member"),
    fullName: name || String(claims.full_name || resolvedEmail || "Aurelis Member"),
    accountName: resolvedEmail,
    email: resolvedEmail,
    role: finalRole,
  };
}

export function sessionFromTokenResponse(r: TokenResponse, fallback: { email?: string; role: Role; name?: string }): Session {
  const email = r.email || fallback.email || "";
  const rawRole = (r.role || fallback.role).toLowerCase();
  const role: Role = rawRole === "doctor" || rawRole === "admin" ? rawRole : "patient";
  return {
    token: r.access_token,
    user: userFromToken(
      r.access_token,
      role,
      r.full_name || r.name || fallback.name || email,
      email,
      r.patient_id || r.doctor_id || undefined,
    ),
  };
}

export async function apiLogin(i: LoginInput): Promise<Session> {
  const email = i.accountName.trim().toLowerCase();
  const path = i.role === "patient" ? "/api/patient/login" : "/api/v1/auth/staff/login";
  const r = await request<TokenResponse>(path, {
    method: "POST",
    body: JSON.stringify({ email, password: i.password }),
  });
  return sessionFromTokenResponse(r, { email, role: i.role });
}

export async function apiSignup(i: SignupInput): Promise<Session> {
  const email = (i.email || i.accountName).trim().toLowerCase();
  const r = await request<TokenResponse>("/api/patient/register", {
    method: "POST",
    body: JSON.stringify({ email, password: i.password, full_name: i.fullName.trim() }),
  });
  return sessionFromTokenResponse(r, { email, role: "patient", name: i.fullName.trim() });
}

export async function apiExchangeGoogleCode(code: string): Promise<Session> {
  const r = await request<TokenResponse>("/api/v1/auth/google/exchange", {
    method: "POST",
    body: JSON.stringify({ code }),
  });
  const role = ((r.role || "patient").toLowerCase() as Role);
  return sessionFromTokenResponse(r, { email: r.email, role, name: r.name });
}

export async function apiMe(token: string): Promise<AuthUser> {
  const baseUser = userFromToken(token, "patient");
  if (baseUser.role === "patient") {
    const p = await request<{ id: string; full_name: string; email: string }>("/api/patient/me", {}, token);
    return { id: p.id, fullName: p.full_name, accountName: p.email, email: p.email, role: "patient" };
  }
  if (baseUser.role === "doctor") {
    const d = await request<{ id: string; full_name: string; email: string }>("/api/doctor/me", {}, token);
    return { id: d.id, fullName: d.full_name, accountName: d.email, email: d.email, role: "doctor" };
  }
  await request("/api/admin/system-health", {}, token);
  return { ...baseUser, role: "admin" };
}

export async function apiLogout(token: string): Promise<void> {
  await request("/api/v1/auth/logout", { method: "POST" }, token);
}
