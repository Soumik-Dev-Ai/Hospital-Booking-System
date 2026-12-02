import type { Metadata } from "next";
import { LegalPage, type LegalPillar, type LegalSection } from "@/components/site/LegalPage";

export const metadata: Metadata = {
  title: "Terms of Service · Aurelis Private Medical Concierge",
  description:
    "Public terms governing use of the Aurelis scheduling platform, pre-visit intake compliance workflow, and role-based portals.",
};

const PILLARS: LegalPillar[] = [
  {
    icon: "medical",
    badge: "Not Emergency Care",
    title: "Scheduling & Intake Only",
    detail:
      "Aurelis coordinates appointments, checklists, and doctor prep briefs—it does not provide emergency response or diagnosis.",
  },
  {
    icon: "clock",
    badge: "IST · UTC+05:30",
    title: "Pre-Visit Compliance Rules",
    detail:
      "Daily clinic checks monitor intake completeness against clinic cutoffs and trigger reminders or auto-cancellation when incomplete.",
  },
  {
    icon: "check",
    badge: "Role Separation",
    title: "Isolated Portal Access",
    detail:
      "Patient, Doctor, and Operations Admin endpoints enforce separate JWT roles and rate-limited authentication.",
  },
];

const SECTIONS: LegalSection[] = [
  {
    id: "service-scope",
    index: "01",
    heading: "Platform Scope & Medical Disclaimer",
    paragraphs: [
      "Aurelis is a web-based clinic scheduling and pre-visit intake coordination system connecting patients, physicians, and clinic administrators.",
      "Automated intake structuring and consultation summaries assist physicians in reviewing patient history prior to a visit. Neither automated triage outputs nor portal status messages constitute medical advice, diagnosis, or treatment.",
    ],
    callout: {
      label: "Emergency Notice",
      text: "Do not use Aurelis for urgent or life-threatening medical conditions. If you require emergency assistance, contact local emergency services or go to the nearest hospital emergency room immediately.",
    },
  },
  {
    id: "accounts-and-security",
    index: "02",
    heading: "Accounts, Roles & Rate Limits",
    paragraphs: [
      "Access is separated into Patient accounts (self-registered, Google OAuth, or magic-link verified) and Clinic Staff / Doctor / Administrator accounts provisioned by authorized clinic operators.",
    ],
    bullets: [
      "Provide accurate identity and scheduling contact details",
      "Keep signed-in sessions, magic links, and passwords confidential",
      "Do not attempt to probe or bypass API rate limits (5/min auth, 30/min public)",
      "Respect role boundaries across /patient, /doctor, and /admin portals",
    ],
  },
  {
    id: "appointments-and-compliance",
    index: "03",
    heading: "Booking, Cancellations & Intake Compliance",
    paragraphs: [
      "All appointment times and daily enforcement schedules operate in clinic local time (Asia/Kolkata, UTC+05:30). Displayed consultation fees are informational fee schedules defined by the clinic; no online payment gateway or card checkout is executed inside this web application.",
      "Aurelis runs a daily automated compliance check against upcoming bookings using clinic settings managed by administrators (such as the intake completeness threshold, default 70%, and warning/reminder hour windows):",
    ],
    bullets: [
      "Reschedule or cancel appointments directly from your Patient Portal",
      "Submit required pre-visit intake checklists and symptom details before cutoff",
      "Bookings below threshold inside the enforcement window may receive warnings or auto-cancel",
      "Clinic staff may apply manual compliance overrides where clinically appropriate",
    ],
  },
  {
    id: "third-party-dependencies",
    index: "04",
    heading: "Third-Party Services & Availability",
    paragraphs: [
      "Core platform features depend on external services including Google OAuth, Google Calendar, Google Sheets, Gmail API, Supabase, Upstash Redis, Vercel, Render, and external AI inference endpoints (OpenRouter / NVIDIA NIM).",
      "Service availability is provided on a best-effort operational basis without an uptime SLA guarantee; cold starts on serverless/container hosting or upstream provider outages may occasionally delay background emails or calendar sync.",
    ],
  },
  {
    id: "liability-and-contact",
    index: "05",
    heading: "Limitation of Liability, Changes & Contact",
    paragraphs: [
      "To the maximum extent permitted by applicable law, the platform operators are not liable for indirect, incidental, or consequential damages arising from missed notifications, third-party API disruptions, or reliance on portal data outside professional clinical consultation.",
      "We may revise these Terms of Service as system workflows change; continued use constitutes acceptance of the updated terms. Questions or account inquiries can be sent to hospitalbookingsystem.0512@gmail.com.",
    ],
  },
];

export default function TermsPage() {
  return (
    <LegalPage
      eyebrow="Terms of Service"
      title="Terms of Service"
      subtitle="Clear, plain-spoken terms reflecting how Aurelis actually operates—from IST scheduling and daily intake compliance checks to portal access and medical disclaimers."
      lastUpdated="Updated December 2026"
      crossLink={{ href: "/privacy", label: "Privacy Policy →" }}
      pillars={PILLARS}
      sections={SECTIONS}
    />
  );
}
