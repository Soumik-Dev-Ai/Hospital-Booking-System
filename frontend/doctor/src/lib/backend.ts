import { apiFetch } from "./api";
import type { Appointment, DoctorProfile, Patient } from "./mock";

type Raw = Record<string, any>;
const str = (v: unknown, f = "") => (typeof v === "string" && v.trim() ? v : f);
const idStr = (v: unknown) => String(v ?? "");

function mapAppointmentStatus(raw: unknown): Appointment["status"] {
  const s = String(raw || "PENDING_INTAKE").toUpperCase();
  if (s === "COMPLETED") return "completed";
  if (s.includes("CANCEL")) return "cancelled";
  if (s === "IN_PROGRESS" || s === "INTAKE_SUBMITTED") return "in-progress";
  return "upcoming";
}

function localDateTimeParts(iso?: string | null): { date: string; time: string } {
  if (!iso) {
    const now = new Date();
    return { date: now.toISOString().slice(0, 10), time: "09:00" };
  }
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) {
    return { date: new Date().toISOString().slice(0, 10), time: "09:00" };
  }
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return { date: `${y}-${m}-${day}`, time: `${hh}:${mm}` };
}

export function mapAppointment(r: Raw): Appointment {
  const dt = r.scheduled_at ? localDateTimeParts(r.scheduled_at) : {
    date: str(r.date ?? r.scheduled_date, new Date().toISOString().slice(0, 10)),
    time: str(r.time, "09:00"),
  };
  return {
    id: idStr(r.id),
    patientId: idStr(r.patient_id ?? r.patient?.id),
    date: dt.date,
    time: dt.time,
    type: str(r.type ?? r.kind, "Consultation") as Appointment["type"],
    status: mapAppointmentStatus(r.status),
    duration: Number(r.duration_minutes ?? r.duration ?? 45),
    notes: r.ref_code ? `Ref ${r.ref_code}` : (r.notes ?? r.note ?? undefined),
  };
}

export function mapPatient(r: Raw): Patient {
  const name = str(r.full_name ?? r.name, "Patient");
  return {
    id: idStr(r.id),
    name,
    age: Number(r.age ?? 34),
    gender: (str(r.gender, "Female") as Patient["gender"]),
    blood: str(r.blood_type ?? r.blood, "On file"),
    phone: str(r.phone, "On file"),
    email: str(r.email, ""),
    conditions: Array.isArray(r.conditions) ? r.conditions : [],
    allergies: Array.isArray(r.allergies) ? r.allergies : [],
    insurance: str(r.insurance, "Concierge Care"),
    hue: Number(r.hue ?? (name.charCodeAt(0) % 180) + 100),
    memberSince: r.created_at ? new Date(r.created_at).getFullYear() : new Date().getFullYear(),
  };
}

export async function fetchDoctorBundle(): Promise<{
  profile: DoctorProfile | null;
  appointments: Appointment[];
  patients: Patient[];
}> {
  const [profileRes, aptsRes] = await Promise.all([
    apiFetch<Raw>("/api/doctor/me").catch(() => null),
    apiFetch<{ items?: Raw[] } | Raw[]>("/api/doctor/appointments?page_size=100"),
  ]);

  const rawList = Array.isArray(aptsRes) ? aptsRes : Array.isArray(aptsRes?.items) ? aptsRes.items : [];
  const appointments = rawList.map(mapAppointment);
  const patientsMap = new Map<string, Patient>();
  for (const r of rawList) {
    const p = r.patient ?? r.patient_data;
    const pid = idStr(p?.id ?? r.patient_id);
    if (pid && !patientsMap.has(pid)) {
      patientsMap.set(pid, mapPatient(p ?? { id: pid, full_name: "Patient" }));
    }
  }

  const profile: DoctorProfile | null = profileRes
    ? {
        name: str(profileRes.full_name, "Attending Physician"),
        title: "MD",
        specialty: str(profileRes.specialty, "Concierge Medicine"),
        clinic: "Aurelis Clinical Suite",
        hue: 155,
      }
    : null;

  return { profile, appointments, patients: Array.from(patientsMap.values()) };
}

export async function fetchIntakeSummary(appointmentId: string) {
  return apiFetch<{
    appointment_id: string;
    chief_complaint: string;
    current_medications: string[];
    allergies: string[];
    past_medical_history: string;
    past_surgical_history: string;
    completeness_score: number;
    missing_fields: string[];
    ai_provider?: string | null;
    ai_model_version?: string | null;
  }>(`/api/doctor/${encodeURIComponent(appointmentId)}/intake-summary`);
}

export async function issuePrescriptionApi(
  appointmentId: string,
  payload: {
    medication_name: string;
    dosage: string;
    frequency?: string;
    duration?: string;
    notes?: string;
  }
) {
  return apiFetch<Raw>(`/api/doctor/${encodeURIComponent(appointmentId)}/prescription`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function assignChecklistApi(
  appointmentId: string,
  payload: {
    title: string;
    assigned_for?: string;
    due_date?: string;
    items: { label: string; required?: boolean; placeholder?: string }[];
  }
) {
  return apiFetch<Raw>(`/api/doctor/${encodeURIComponent(appointmentId)}/checklist`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function completeAppointmentApi(
  appointmentId: string,
  prescription_text: string,
  checklist_tests: string[] = []
) {
  return apiFetch<Raw>(`/api/appointments/${encodeURIComponent(appointmentId)}/complete`, {
    method: "POST",
    body: JSON.stringify({ prescription_text, checklist_tests }),
  });
}

export async function fetchTodayBriefing(dateIso: string) {
  try {
    return await apiFetch<{
      date: string;
      summary_text?: string;
      total_appointments?: number;
      flagged_count?: number;
    }>(`/api/briefings/${encodeURIComponent(dateIso)}`);
  } catch {
    const res = await apiFetch<{ items?: Raw[] }>("/api/briefings?page_size=1").catch(() => null);
    return res?.items?.[0] ?? null;
  }
}

export async function fetchDoctorSlots() {
  return apiFetch<Raw[]>("/api/doctor/slots");
}

export async function createDoctorSlot(payload: { date: string; start_time: string; end_time: string }) {
  return apiFetch<Raw>("/api/doctor/slots", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function deleteDoctorSlot(slotId: string) {
  return apiFetch<{ deleted: boolean }>(`/api/doctor/slots/${encodeURIComponent(slotId)}`, {
    method: "DELETE",
  });
}
