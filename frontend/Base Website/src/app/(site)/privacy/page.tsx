import type { Metadata } from "next";
import { LegalPage, type LegalPillar, type LegalSection } from "@/components/site/LegalPage";

export const metadata: Metadata = {
  title: "Privacy Policy · Aurelis Private Medical Concierge",
  description:
    "Truthful disclosure of the personal, scheduling, clinical intake, AI triage, and Google account data processed by Aurelis.",
};

const PILLARS: LegalPillar[] = [
  {
    icon: "lock",
    badge: "Field Encryption",
    title: "Fernet-Encrypted Clinical Text",
    detail:
      "Medical history notes, patient intake replies, and structured summaries are Fernet-encrypted before PostgreSQL storage.",
  },
  {
    icon: "shield",
    badge: "OAuth 2.0",
    title: "Minimal Login Scopes",
    detail:
      "Patient and staff Google sign-in requests only OpenID, email, and basic profile scopes—never your personal inbox or calendar.",
  },
  {
    icon: "user",
    badge: "No Tracking Ads",
    title: "Zero Ad Sharing or Card Storage",
    detail:
      "We run no third-party advertising trackers, do not sell user data, and do not collect or store payment card numbers.",
  },
];

const SECTIONS: LegalSection[] = [
  {
    id: "information-collected",
    index: "01",
    heading: "Information We Collect",
    paragraphs: [
      "Aurelis collects only the account, scheduling, and pre-visit clinical details required to book consultations, prepare doctor briefings, and coordinate care.",
    ],
    bullets: [
      "Identity & auth: full name, email address, optional phone number, and bcrypt-hashed password (if set)",
      "Appointments: selected service or doctor, scheduled date/time (IST), 8-character reference code, and status",
      "Clinical records: checklist answers, medical history notes, patient email replies, and doctor prescriptions",
      "Security state: signed 60-minute JWT sessions, Redis token revocation IDs, and API rate-limit counters",
    ],
  },
  {
    id: "encryption-and-storage",
    index: "02",
    heading: "How Data Is Stored & Encrypted",
    paragraphs: [
      "All web and API traffic runs over HTTPS/TLS. Sensitive free-text clinical fields—specifically medical history, inbound patient intake replies, and AI-extracted clinical summaries—are encrypted at the application layer with Fernet symmetric encryption before database persistence.",
      "Operational scheduling attributes such as your name, email, phone number, appointment timestamps, and booking reference codes are stored in TLS-protected PostgreSQL on Supabase so lookups, slot locking, and reminders operate reliably. Ephemeral rate-limit counters, magic-link single-use guards, and logged-out JWT blacklists are stored over TLS (rediss://) in Upstash Redis.",
    ],
  },
  {
    id: "subprocessors-and-ai",
    index: "03",
    heading: "Infrastructure & AI Intake Processing",
    paragraphs: [
      "To operate the service reliably across frontend portals, scheduling APIs, background queues, and pre-visit clinical intake parsing, Aurelis relies on dedicated infrastructure and inference providers:",
    ],
    bullets: [
      "Vercel & Render: static portal hosting and FastAPI backend API execution",
      "Supabase & Upstash: TLS PostgreSQL database and TLS Redis cache/job queue",
      "AI structuring (OpenRouter / NVIDIA NIM): parses inbound intake text into chief complaint, severity, and completeness score",
      "No ad networks or data brokers: submitted clinical text is never used to serve ads or sold to third parties",
    ],
  },
  {
    id: "google-api-compliance",
    index: "04",
    heading: "Google Account & Workspace Integrations",
    paragraphs: [
      "When you sign in via Google, Aurelis requests only openid, email, and profile scopes to verify your identity and assign your portal session (Patient, Doctor, or Admin). We never store your Google password.",
      "Separately, clinic-side backend integrations use the clinic's own authorized Google Service Account and Gmail OAuth credentials strictly to: (a) create, reschedule, or delete consultation events on the clinic's Google Calendar, (b) record appointment status rows in monthly clinic Google Sheets (\"Patient Intake - <Month> YYYY\"), (c) prepare optional briefing documents in Google Docs, and (d) send booking notifications or read patient intake replies via the clinic Gmail inbox.",
    ],
    callout: {
      label: "Google API Services User Data Policy",
      text: "Aurelis uses information received from Google APIs strictly for user authentication and clinic scheduling workflows, in adherence with the Google API Services User Data Policy, including Limited Use requirements.",
    },
  },
  {
    id: "retention-and-rights",
    index: "05",
    heading: "Your Controls, Retention & Contact",
    paragraphs: [
      "Signed-in patients can directly view upcoming appointments, reschedule or cancel bookings, submit pre-visit checklists, and read intake summaries or issued prescriptions inside the Patient Portal. Logged-out JWT tokens are blacklisted in Redis immediately upon sign-out.",
      "Automated self-serve account deletion is not built into the portal UI; instead, you may request account correction, export, or deletion at any time by emailing our clinic operator directly, and you may revoke Google sign-in access anytime from your Google Account security settings.",
    ],
    bullets: [
      "Cancel or reschedule bookings anytime in the Patient Portal",
      "Revoke Google OAuth access via myaccount.google.com/permissions",
      "Request data correction or erasure: hospitalbookingsystem.0512@gmail.com",
      "Redis rate limits & blacklists expire automatically by TTL",
    ],
  },
];

export default function PrivacyPage() {
  return (
    <LegalPage
      eyebrow="Privacy Policy"
      title="Privacy Policy"
      subtitle="A clear, accurate account of what information Aurelis actually collects, which fields are Fernet-encrypted, which cloud & AI providers process requests, and how to exercise your rights."
      lastUpdated="Updated December 2026"
      crossLink={{ href: "/terms", label: "Terms of Service →" }}
      pillars={PILLARS}
      sections={SECTIONS}
    />
  );
}
