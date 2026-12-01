"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { decodeJwt } from "jose";
import {
  ApiError,
  apiLogin,
  apiLogout,
  apiMe,
  apiSignup,
  pingBackend,
  type LoginInput,
  type SignupInput,
} from "@/lib/client-api";
import type { AuthUser, Role, Session } from "@/lib/types";
import { AuthModal } from "@/components/auth/AuthModal";
import { TransitionLoader } from "@/components/transition/TransitionLoader";

export const SESSION_KEY = "aurelis.session.v1";

type AuthStatus = "loading" | "authed" | "guest";

export interface OpenAuthOptions {
  mode?: "login" | "signup";
  intent?: "book";
}

interface AuthContextValue {
  user: AuthUser | null;
  token: string | null;
  status: AuthStatus;
  backendReachable: boolean;
  authOpen: boolean;
  setAuthOpen: (open: boolean) => void;
  authIntent: "book" | null;
  authMode: "login" | "signup";
  openAuth: (opts?: OpenAuthOptions) => void;
  closeAuth: () => void;
  login: (input: LoginInput) => Promise<{ ok: boolean; error?: string; user?: AuthUser }>;
  signup: (input: SignupInput) => Promise<{ ok: boolean; error?: string; user?: AuthUser }>;
  setSessionDirect: (session: Session) => void;
  logout: () => void;
  transitioning: boolean;
  triggerTransition: (destPath: string) => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}

export function dashPath(role: Role): string {
  return `/${role}/`;
}

export function clearAuthStorage(): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(SESSION_KEY);
    window.localStorage.removeItem("aurelis_token");
    window.localStorage.removeItem("aurelis_role");
    window.localStorage.removeItem("aurelis_name");
  } catch {
    // ignore storage access errors in private browsing
  }
}

function readStoredSession(): Session | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Session;
    if (!parsed?.token || !parsed?.user) return null;
    const claims = decodeJwt(parsed.token);
    if (claims.exp && typeof claims.exp === "number" && claims.exp * 1000 < Date.now()) {
      clearAuthStorage();
      return null;
    }
    return parsed;
  } catch {
    return null;
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [token, setToken] = useState<string | null>(null);
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [backendReachable, setBackendReachable] = useState(true);
  const [authOpen, setAuthOpen] = useState(false);
  const [authMode, setAuthMode] = useState<"login" | "signup">("login");
  const [authIntent, setAuthIntent] = useState<"book" | null>(null);

  useEffect(() => {
    pingBackend();
  }, []);

  useEffect(() => {
    const stored = readStoredSession();
    if (!stored) {
      setStatus("guest");
      return;
    }
    setUser(stored.user);
    setToken(stored.token);
    setStatus("authed");
    apiMe(stored.token)
      .then((fresh) => {
        setUser(fresh);
        setStatus("authed");
        setBackendReachable(true);
      })
      .catch((err) => {
        if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
          clearAuthStorage();
          setUser(null);
          setToken(null);
          setStatus("guest");
        } else {
          // Keep session intact during Render cold starts / transient 502-504s
          setBackendReachable(false);
        }
      });
  }, []);

  const persist = useCallback((session: Session) => {
    try {
      window.localStorage.setItem(SESSION_KEY, JSON.stringify(session));
      window.localStorage.setItem("aurelis_token", session.token);
      window.localStorage.setItem("aurelis_role", session.user.role);
      window.localStorage.setItem("aurelis_name", session.user.fullName);
    } catch {
      // ignore storage quota errors
    }
    setUser(session.user);
    setToken(session.token);
    setStatus("authed");
    setBackendReachable(true);
  }, []);

  const openAuth = useCallback((opts?: OpenAuthOptions) => {
    setAuthMode(opts?.mode ?? "login");
    setAuthIntent(opts?.intent ?? null);
    setAuthOpen(true);
  }, []);

  const closeAuth = useCallback(() => {
    setAuthOpen(false);
    setAuthIntent(null);
  }, []);

  const login = useCallback(
    async (input: LoginInput) => {
      try {
        const session = await apiLogin(input);
        persist(session);
        return { ok: true, user: session.user };
      } catch (err) {
        return { ok: false, error: err instanceof Error ? err.message : "Login failed. Please try again." };
      }
    },
    [persist],
  );

  const signup = useCallback(
    async (input: SignupInput) => {
      try {
        const session = await apiSignup(input);
        persist(session);
        return { ok: true, user: session.user };
      } catch (err) {
        return { ok: false, error: err instanceof Error ? err.message : "Sign-up failed. Please try again." };
      }
    },
    [persist],
  );

  const logout = useCallback(() => {
    if (token) void apiLogout(token).catch(() => undefined);
    clearAuthStorage();
    setUser(null);
    setToken(null);
    setStatus("guest");
  }, [token]);

  const [transitioning, setTransitioning] = useState(false);
  const triggerTransition = useCallback((destPath: string) => {
    setTransitioning(true);
    window.setTimeout(() => {
      window.location.href = destPath;
    }, 650);
  }, []);

  const value = useMemo(
    () => ({
      user,
      token,
      status,
      backendReachable,
      authOpen,
      setAuthOpen,
      authIntent,
      authMode,
      openAuth,
      closeAuth,
      login,
      signup,
      setSessionDirect: persist,
      logout,
      transitioning,
      triggerTransition,
    }),
    [
      user,
      token,
      status,
      backendReachable,
      authOpen,
      authIntent,
      authMode,
      openAuth,
      closeAuth,
      login,
      signup,
      persist,
      logout,
      transitioning,
      triggerTransition,
    ],
  );

  return (
    <AuthContext.Provider value={value}>
      {children}
      <AuthModal />
      {transitioning && <TransitionLoader />}
    </AuthContext.Provider>
  );
}
