import type { Metadata } from "next";
import { LegalPage, type LegalPillar, type LegalSection } from "@/components/site/LegalPage";

export const metadata: Metadata = {
  title: "Terms of Service · Aurelis Private Medical Concierge",
  description:
    "Public terms governing use of the Aurelis Medical Concierge scheduling platform, clinical intake workflows, and role-isolated portals.",
};

const PILLARS: LegalPillar[] = [
  {
    icon: "medical",
    badge: "Clinical Boundary",
    title: "Scheduling & Coordination",
    detail: "Aurelis streamlines concierge booking and intake prep; it never replaces urgent or emergency care.",
  },
  {
    icon: "clock",
    badge: "24h / 48h Window",
    title: "Intake Compliance Rules",
    detail: "Timely pre-visit intake ensures physicians arrive briefed ahead of your scheduled appointment.",
  },
  {
    icon: "check",
    badge: "Portal Security",
    title: "Role-Verified Accounts",
    detail: "Patient, Doctor, and Operations workspaces enforce isolated credentials and transparent audit trails.",
  },
];

const SECTIONS: LegalSection[] = [
  {
    id: "service-scope",
    index: "01",
    heading: "Platform Scope & Medical Disclaimer",
    paragraphs: [
      "Aurelis provides private consultation booking, pre-visit medical intake collection, structured clinical briefing preparation, and automated appointment notifications.",
      "The platform facilitates scheduling and preparation between patients and licensed clinic personnel and does not provide automated diagnoses.",
    ],
    callout: {
      label: "Emergency Care Notice",
      text: "Aurelis is not monitored for life-threatening emergencies. If you experience severe symptoms or an urgent medical emergency, dial your local emergency services or visit the nearest emergency department immediately.",
    },
  },
  {
    id: "accounts-conduct",
    index: "02",
    heading: "Accounts & Acceptable Use",
    paragraphs: [
      "Users must supply truthful identity and clinical intake details and protect account credentials from unauthorized access.",
    ],
    bullets: [
      "Maintain accurate contact email and appointment details",
      "Do not probe, scrape, or bypass API rate-limit controls",
      "Staff and physician workspaces are restricted to invited personnel",
      "Report suspected unauthorized session activity promptly",
    ],
  },
  {
    id: "booking-compliance",
    index: "03",
    heading: "Appointments & Intake Compliance",
    paragraphs: [
      "Each confirmed booking relies on timely pre-visit intake readiness. Automated reminders are dispatched prior to scheduled consultations so patients can submit required checklists or clinical notes.",
      "Incomplete intake dossiers within the clinic cutoff window may result in automated follow-up alerts or booking cancellation per clinic policy, unless overridden by an attending staff member.",
    ],
  },
  {
    id: "integrations-availability",
    index: "04",
    heading: "Integrations & Service Availability",
    paragraphs: [
      "Aurelis connects with external cloud providers including Google OAuth, Google Calendar, Google Workspace APIs, and notification relays to keep schedules synchronized.",
      "While resilient fallbacks and queues are maintained, Aurelis is not liable for temporary interruptions caused by upstream third-party network outages or revoked external permissions.",
    ],
  },
  {
    id: "terms-updates",
    index: "05",
    heading: "Revisions & Contact",
    paragraphs: [
      "These public Terms of Service may be updated periodically to reflect operational improvements or regulatory guidance. Continued use of the platform following posted updates constitutes acceptance. Reach our team at hospitalbookingsystem.0512@gmail.com.",
    ],
  },
];

export default function TermsPage() {
  return (
    <LegalPage
      eyebrow="Platform Governance"
      title="Terms of Service"
      subtitle="Clear, transparent terms governing consultation booking, pre-visit intake preparation, and portal access across the Aurelis Private Medical Concierge platform."
      lastUpdated="Effective December 2026"
      crossLink={{ href: "/privacy", label: "Privacy Policy →" }}
      pillars={PILLARS}
      sections={SECTIONS}
    />
  );
}
