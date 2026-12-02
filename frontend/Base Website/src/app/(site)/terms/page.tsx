import type { Metadata } from "next";
import { LegalPage, type LegalSection } from "@/components/site/LegalPage";

export const metadata: Metadata = {
  title: "Terms of Service · Aurelis Private Medical Concierge",
  description:
    "Public terms governing use of the Aurelis Medical Concierge booking platform, portals, and scheduling workflows.",
};

const SECTIONS: LegalSection[] = [
  {
    heading: "1. Scope of Service & Medical Disclaimer",
    paragraphs: [
      "Aurelis provides digital appointment scheduling, pre-visit medical intake collection, physician preparation briefs, and care coordination tools.",
      "This platform does not provide emergency medical services or automated diagnosis. If you are experiencing a medical emergency, contact local emergency services immediately rather than waiting for an appointment or portal response.",
    ],
  },
  {
    heading: "2. Accounts & Portal Access",
    paragraphs: [
      "You agree to provide accurate identity and clinical intake details and to safeguard access to your signed-in account. Role-restricted portals (Patient Portal, Doctor Desk, and Admin Console) are strictly limited to authorized individuals.",
      "Any unauthorized scraping, automated abuse, credential sharing, or attempted bypass of security controls may result in immediate suspension of access.",
    ],
  },
  {
    heading: "3. Appointments & Intake Compliance",
    paragraphs: [
      "Patients are expected to complete required pre-visit intake checklists ahead of their scheduled consultation window. Appointments without required intake documentation inside the clinic compliance cutoff may trigger automated reminders or cancellation in accordance with clinic policy.",
    ],
  },
  {
    heading: "4. Availability & External Integrations",
    paragraphs: [
      "While Aurelis maintains redundant cloud infrastructure, calendar synchronization, and automated notifications, uninterrupted availability of third-party providers (such as Google OAuth, Google Calendar, or email delivery networks) is not guaranteed beyond reasonable operational care.",
    ],
  },
  {
    heading: "5. Updates & Contact",
    paragraphs: [
      "We may update these Terms of Service as platform capabilities evolve; continued use after updates constitutes acceptance of the revised terms. Questions may be directed to hospitalbookingsystem.0512@gmail.com.",
    ],
  },
];

export default function TermsPage() {
  return (
    <LegalPage
      title="Terms of Service"
      subtitle="These terms govern your access to the Aurelis concierge platform, consultation booking flows, and associated patient and clinical portals."
      lastUpdated="Effective December 2026"
      crossLink={{ href: "/privacy", label: "Privacy Policy →" }}
      sections={SECTIONS}
    />
  );
}
