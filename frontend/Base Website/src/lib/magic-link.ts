import { request, sessionFromTokenResponse } from "@/lib/client-api";
import type { Role, Session } from "@/lib/types";

export const SESSION_KEY = "aurelis.session.v1";

export type MagicLinkRequest = { email: string };
export type MagicLinkSession = Session & { needsPassword: boolean };

export async function requestMagicLink({ email }: MagicLinkRequest): Promise<{ sent: boolean; message: string }> {
  const clean = email.trim().toLowerCase();
  if (!clean.includes("@")) throw new Error("Enter a valid email address.");
  return request<{ sent: boolean; message: string }>("/api/patient/magic-link", {
    method: "POST",
    body: JSON.stringify({ email: clean }),
  });
}

export async function verifyMagicLink(email: string, code: string): Promise<MagicLinkSession> {
  const cleanEmail = email.trim().toLowerCase();
  const cleanCode = code.trim().toUpperCase();
  const res = await request<{ access_token: string; patient_id: string; full_name: string }>(
    "/api/patient/magic-link/verify",
    {
      method: "POST",
      body: JSON.stringify({ email: cleanEmail, code: cleanCode }),
    },
  );
  const session = sessionFromTokenResponse(
    { ...res, role: "patient" as Role },
    { email: cleanEmail, role: "patient", name: res.full_name },
  );
  return { ...session, needsPassword: true };
}

export async function setPassword(newPassword: string, token: string, currentPassword?: string) {
  return request<{ status: string }>(
    "/api/patient/set-password",
    {
      method: "POST",
      body: JSON.stringify({
        new_password: newPassword,
        ...(currentPassword ? { current_password: currentPassword } : {}),
      }),
    },
    token,
  );
}
