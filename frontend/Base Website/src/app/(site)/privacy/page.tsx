import type { Metadata } from "next";
import { LegalPage, type LegalPillar, type LegalSection } from "@/components/site/LegalPage";

export const metadata: Metadata = {
  title: "Privacy Policy · Aurelis Private Medical Concierge",
  description:
    "How Aurelis collects, encrypts, uses, and safeguards patient scheduling, clinical intake, and Google OAuth account data.",
};

const PILLARS: LegalPillar[] = [
  {
    icon: "lock",
    badge: "At-Rest Security",
    title: "Fernet Encrypted PHI",
    detail: "Sensitive intake context and patient summaries are encrypted at rest and transported solely over TLS.",
  },
  {
    icon: "shield",
    badge: "Google Limited Use",
    title: "Strict OAuth Scopes",
    detail: "Google sign-in and calendar permissions are used strictly for authentication and appointment coordination.",
  },
  {
    icon: "user",
    badge: "Patient Sovereignty",
    title: "Zero Ad Monetization",
    detail: "Aurelis never sells, rents, or shares patient records or Google user data with third-party advertisers.",
  },
];

const SECTIONS: LegalSection[] = [
  {
    id: "information-collected",
    index: "01",
    heading: "Information We Collect",
    paragraphs: [
      "When you create an account, sign in with Google, or schedule a consultation through Aurelis, we collect only the details necessary to operate private concierge care.",
    ],
    bullets: [
      "Account identity: full name, email address, and role assignment",
      "Scheduling records: selected service, physician, time slot, and booking status",
      "Pre-visit intake: symptoms, intake checklist responses, and uploaded clinical notes",
      "Security telemetry: rate-limit counters and request audit timestamps",
    ],
  },
  {
    id: "usage-and-protection",
    index: "02",
    heading: "How We Use & Protect Data",
    paragraphs: [
      "All collected information is dedicated to scheduling consultations, generating structured physician preparation briefs, sending pre-visit compliance notifications, and safeguarding portal integrity.",
      "Protected health fields are encrypted at rest via Fernet symmetric cryptography, stored in access-controlled databases, and separated strictly between Patient, Doctor, and Operations consoles.",
    ],
  },
  {
    id: "google-api-compliance",
    index: "03",
    heading: "Google User Data & API Disclosure",
    paragraphs: [
      "Signing in through Google OAuth requests only basic identity scopes (email address and profile name) to establish your verified session.",
      "Authorized clinic administrators connect Google Calendar, Google Sheets, and clinic Gmail services strictly to synchronize booked appointments, maintain monthly clinic logs, and process patient intake reminders.",
    ],
    callout: {
      label: "Google API Services User Data Policy",
      text: "Aurelis's use and transfer of information received from Google APIs strictly adhere to the Google API Services User Data Policy, including the Limited Use requirements.",
    },
  },
  {
    id: "retention-and-rights",
    index: "04",
    heading: "Retention & Patient Controls",
    paragraphs: [
      "We retain account and appointment data only while required to deliver care coordination or satisfy applicable clinical recordkeeping obligations.",
    ],
    bullets: [
      "Cancel upcoming bookings directly in your Patient Portal",
      "Revoke OAuth consent anytime via Google Account Permissions",
      "Request profile updates or eligible account deletion",
      "Inspect your upcoming schedule and submitted intake status",
    ],
  },
  {
    id: "privacy-contact",
    index: "05",
    heading: "Data Protection Contact",
    paragraphs: [
      "For privacy requests, record access inquiries, or security disclosures, contact the Aurelis Compliance Desk directly at hospitalbookingsystem.0512@gmail.com.",
    ],
  },
];

export default function PrivacyPage() {
  return (
    <LegalPage
      eyebrow="Privacy & Data Protection"
      title="Privacy Policy"
      subtitle="Aurelis treats your clinical and personal information as a fiduciary trust. Below is a transparent breakdown of what data is collected, how it is encrypted, and the controls you retain."
      lastUpdated="Effective December 2026"
      crossLink={{ href: "/terms", label: "Terms of Service →" }}
      pillars={PILLARS}
      sections={SECTIONS}
    />
  );
}
