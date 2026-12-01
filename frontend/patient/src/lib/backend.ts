import { apiFetch } from "./api";
import type {
  Appointment,
  Checklist,
  ClinicalService,
  Doctor,
  Patient,
  Prescription,
  ServiceRecord,
  Slot,
} from "../data/mock";

type Raw = Record<string, any>;
const text = (v: unknown, f = "") => (typeof v === "string" && v.trim() ? v : f);
const idStr = (v: unknown) => String(v ?? "");

function initialsFromName(name: string): string {
  const parts = name.replace(/^Dr\.?\s+/i, "").trim().split(/\s+/);
  return parts.slice(0, 2).map((p) => p[0]?.toUpperCase() || "").join("") || "PT";
}

function offsetFromIsoDate(iso?: string | null): number {
  if (!iso) return 0;
  const target = new Date(iso);
  if (Number.isNaN(target.getTime())) return 0;
  const now = new Date();
  const a = Date.UTC(target.getUTCFullYear(), target.getUTCMonth(), target.getUTCDate());
  const b = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
  return Math.round((a - b) / 86400000);
}

export function isoDateFromOffset(offset: number): string {
  const d = new Date();
  d.setDate(d.getDate() + offset);
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

export function mapAppointment(r: Raw): Appointment {
  const rawStatus = String(r.status || "PENDING_INTAKE").toUpperCase();
  const status: Appointment["status"] = rawStatus.includes("COMPLETED")
    ? "completed"
    : rawStatus.includes("CANCEL")
      ? "cancelled"
      : "confirmed";

  return {
    id: idStr(r.id),
    kind: r.kind === "service" ? "service" : "consult",
    title: text(r.title, "Consultation"),
    provider: text(r.provider, "Aurelis Care Team"),
    dept: text(r.dept, "Primary Care"),
    dayOffset: Number(r.dayOffset ?? r.day_offset ?? 0),
    time: text(r.time, "09:00"),
    duration: text(r.duration, "45 min"),
    location: text(r.location, "In-clinic"),
    status,
    rawStatus,
    note: r.ref_code ? `Ref ${r.ref_code}` : text(r.note),
    hasRecord: Boolean(r.hasRecord ?? r.has_record),
    recordId: r.recordId || r.record_id ? idStr(r.recordId || r.record_id) : undefined,
    prescriptionId: r.prescriptionId || r.prescription_id ? idStr(r.prescriptionId || r.prescription_id) : undefined,
  };
}

export function mapChecklist(r: Raw): Checklist {
  return {
    id: idStr(r.id),
    title: text(r.title, "Intake checklist"),
    for: text(r.assigned_for ?? r.for, "Your upcoming visit"),
    dueOffset: r.due_date ? offsetFromIsoDate(r.due_date) : Number(r.due_offset ?? r.dueOffset ?? 0),
    submitted: Boolean(r.submitted),
    items: Array.isArray(r.items)
      ? r.items.map((x: Raw) => ({
          label: text(x.label),
          done: Boolean(x.done ?? x.completed),
          value: x.value ?? undefined,
          placeholder: x.placeholder ?? undefined,
        }))
      : [],
  };
}

export function mapServiceRecord(r: Raw): ServiceRecord {
  const rid = idStr(r.id);
  return {
    id: rid,
    refId: `SR-${rid.slice(0, 6).toUpperCase()}`,
    title: text(r.service_name ?? r.title, "Clinical Service"),
    dept: text(r.department ?? r.dept, "Diagnostics"),
    dayOffset: offsetFromIsoDate(r.booking_date ?? r.created_at),
    status: text(r.status, "SCHEDULED"),
    note: text(r.result_summary ?? r.notes, r.time_slot ? `Scheduled window ${r.time_slot}` : "Scheduled"),
    metrics: [],
  };
}

export function mapPatient(r: Raw): Patient {
  const fullName = text(r.full_name ?? r.name, "Aurelis Member");
  const firstName = fullName.split(/\s+/)[0] || "Member";
  const createdYear = r.created_at ? String(new Date(r.created_at).getFullYear()) : String(new Date().getFullYear());
  return {
    name: fullName,
    firstName,
    age: Number(r.age ?? 0),
    id: idStr(r.id),
    initials: initialsFromName(fullName),
    plan: text(r.plan, "Concierge Member"),
    memberSince: text(r.member_since, createdYear),
    bloodType: text(r.blood_type, "On file"),
    email: text(r.email),
    concierge: r.concierge ?? { name: "Aurelis Concierge Desk", phone: "+1 (800) 555-0199" },
  };
}

export async function fetchPatientBundle() {
  const [profile, rawAppointments, rawChecklists, rawServiceRecords] = await Promise.all([
    apiFetch<Raw>("/api/patient/me"),
    apiFetch<Raw[]>("/api/patient/appointments"),
    apiFetch<Raw[]>("/api/patient/checklists"),
    apiFetch<Raw[]>("/api/patient/service-records").catch(() => [] as Raw[]),
  ]);

  const appointments = (Array.isArray(rawAppointments) ? rawAppointments : []).map(mapAppointment);
  const checklists = (Array.isArray(rawChecklists) ? rawChecklists : []).map(mapChecklist);
  const serviceRecords = (Array.isArray(rawServiceRecords) ? rawServiceRecords : []).map(mapServiceRecord);

  let prescriptions: Prescription[] = [];
  if (appointments.length) {
    const groups = await Promise.all(
      appointments.map((a) => apiFetch<Raw[]>(`/api/patient/appointments/${a.id}/prescriptions`).catch(() => []))
    );
    prescriptions = groups.flat().map((r: Raw) => {
      const rxId = idStr(r.id);
      const med = text(r.medication_name ?? r.medication ?? r.prescription_text, "Clinical Prescription");
      const dosageParts = [r.dosage, r.frequency, r.duration].filter((x) => typeof x === "string" && x.trim());
      return {
        id: rxId,
        rx: text(r.ref_code ?? r.rx, `RX-${rxId.slice(0, 6).toUpperCase()}`),
        medication: med,
        dosage: dosageParts.join(" · ") || "As prescribed",
        prescriber: text(r.doctor?.full_name ?? r.prescriber ?? r.doctor_name, "Attending Physician"),
        dept: text(r.doctor?.specialty ?? r.dept, "Clinical Care"),
        dayOffset: offsetFromIsoDate(r.created_at),
        refills: Number(r.refills ?? 0),
        notes: text(r.notes ?? r.prescription_text),
      };
    });
  }

  return {
    profile: mapPatient(profile),
    appointments,
    checklists,
    prescriptions,
    serviceRecords,
  };
}

export async function fetchPatientCatalog() {
  const [d, s] = await Promise.all([
    apiFetch<Raw[]>("/api/v1/public/doctors"),
    apiFetch<Raw[]>("/api/v1/public/services"),
  ]);
  const doctors: Doctor[] = (Array.isArray(d) ? d : []).map((r: Raw) => {
    const name = text(r.full_name ?? r.name, "Clinician");
    return {
      id: idStr(r.id),
      name: name.startsWith("Dr.") ? name : `Dr. ${name}`,
      initials: initialsFromName(name),
      dept: text(r.specialty ?? r.dept, "Primary Care"),
      rating: Number(r.rating ?? 4.9),
      reviews: Number(r.reviews ?? 42),
      fee: Number(r.price_per_visit ?? r.fee ?? 450),
      duration: text(r.duration, "45 min"),
      dayOffset: 1,
      slots: [],
    };
  });
  const clinicalServices: ClinicalService[] = (Array.isArray(s) ? s : []).map((r: Raw) => ({
    id: idStr(r.id),
    name: text(r.name, "Clinical Service"),
    dept: text(r.department ?? r.category, "Clinical Services"),
    duration: text(r.duration, "45 min"),
    fee: Number(r.fee ?? 150),
    dayOffset: 1,
    prep: text(r.prep_instructions ?? r.prep),
    slots: [],
  }));
  return { doctors, clinicalServices };
}

export async function fetchDoctorFreeSlots(doctorId: string, isoDate: string): Promise<Slot[]> {
  const rows = await apiFetch<Raw[]>(
    `/api/v1/public/doctors/${encodeURIComponent(doctorId)}/free-slots?date=${encodeURIComponent(isoDate)}`
  );
  if (!Array.isArray(rows)) return [];
  return rows.map((r) => ({
    time: String(r.start_time || "09:00").slice(0, 5),
    free: r.is_booked ? 0 : 1,
  }));
}

export async function bookAppointment(payload: {
  doctor_id?: string;
  clinical_service_id?: string;
  scheduled_date: string;
  time_slot: string;
  service_type: string;
  duration: string;
  notes?: string;
}): Promise<Appointment> {
  const res = await apiFetch<Raw>("/api/patient/appointments", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  return mapAppointment(res);
}

export async function cancelAppointment(appointmentId: string): Promise<Appointment> {
  const res = await apiFetch<Raw>(`/api/patient/appointments/${encodeURIComponent(appointmentId)}/cancel`, {
    method: "POST",
  });
  return mapAppointment(res);
}

export async function rescheduleAppointment(
  appointmentId: string,
  scheduled_date: string,
  time_slot: string
): Promise<Appointment> {
  const res = await apiFetch<Raw>(`/api/patient/appointments/${encodeURIComponent(appointmentId)}`, {
    method: "PATCH",
    body: JSON.stringify({ scheduled_date, time_slot }),
  });
  return mapAppointment(res);
}

export async function submitChecklist(idValue: string, items: unknown[]) {
  return apiFetch<Raw>(`/api/patient/checklists/${encodeURIComponent(idValue)}/submit`, {
    method: "POST",
    body: JSON.stringify({ items }),
  });
}

export async function setPatientPassword(new_password: string, current_password?: string) {
  return apiFetch<{ status: string }>("/api/patient/set-password", {
    method: "POST",
    body: JSON.stringify({ new_password, ...(current_password ? { current_password } : {}) }),
  });
}
