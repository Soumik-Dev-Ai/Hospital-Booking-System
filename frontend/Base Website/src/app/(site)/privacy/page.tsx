import type { Metadata } from "next";
import { LegalPage, type LegalSection } from "@/components/site/LegalPage";

export const metadata: Metadata = {
  title: "Privacy Policy · Aurelis Private Medical Concierge",
  description:
    "How Aurelis collects, encrypts, uses, and protects patient scheduling, intake, and Google account data.",
};

const SECTIONS: LegalSection[] = [
  {
    heading: "1. Information We Collect",
    paragraphs: [
      "When you create an account, sign in with Google, or book a consultation through Aurelis, we collect your name, email address, phone number (if provided), appointment timestamps, and intake or clinical context you voluntarily submit.",
      "Technical logs such as request timestamps, rate-limiting counters, and session audit metadata are recorded solely to keep your portal secure and responsive.",
    ],
  },
  {
    heading: "2. How We Use & Protect Health Information",
    paragraphs: [
      "Your information is used exclusively to coordinate appointments, prepare pre-visit intake summaries for your assigned physician, send scheduling notifications or compliance reminders, and maintain clinic records.",
      "Sensitive health and intake fields are encrypted at rest using Fernet symmetric encryption, transmitted over HTTPS, and isolated behind role-verified authentication across our Patient, Doctor, and Operations portals.",
    ],
  },
  {
    heading: "3. Google User Data & Third-Party Services",
    paragraphs: [
      "When you sign in via Google OAuth, Aurelis receives only the basic identity profile scopes you approve (email address and display name) to authenticate your session. Clinic administrators may authorize Google Calendar, Sheets, or Gmail scopes strictly for clinic booking sync and appointment notifications.",
      "Aurelis never sells your personal or Google user data, never uses it for advertising, and adheres to the Google API Services User Data Policy (Limited Use requirements).",
    ],
  },
  {
    heading: "4. Data Retention & Your Rights",
    paragraphs: [
      "Account and booking records are retained only as long as necessary to deliver care coordination or satisfy applicable clinical recordkeeping obligations. You may cancel upcoming appointments, request updates to your profile, or revoke Google OAuth access at any time from your Google Account permissions page.",
    ],
  },
  {
    heading: "5. Contact",
    paragraphs: [
      "For privacy requests, data deletion inquiries, or security questions, contact Aurelis Medical Concierge at hospitalbookingsystem.0512@gmail.com.",
    ],
  },
];

export default function PrivacyPage() {
  return (
    <LegalPage
      title="Privacy Policy"
      subtitle="Aurelis treats your health and account information as a fiduciary trust. This policy explains what we collect, how it is encrypted and used, and your control over your records."
      lastUpdated="Effective December 2026"
      crossLink={{ href: "/terms", label: "Terms of Service →" }}
      sections={SECTIONS}
    />
  );
}
