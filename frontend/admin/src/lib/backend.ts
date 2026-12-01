import { apiFetch } from "./api";
import type {
  Appointment,
  AppointmentStatus,
  Booking,
  BookingStatus,
  ComplianceItem,
  Doctor,
  MockData,
  Patient,
  Service,
  ServiceIconId,
} from "./mock";

type Raw = Record<string, any>;

function unwrapItems<T>(res: { items?: T[] } | T[] | null | undefined): T[] {
  if (!res) return [];
  if (Array.isArray(res)) return res;
  if (Array.isArray(res.items)) return res.items;
  return [];
}

function mapApptStatus(raw: unknown): AppointmentStatus {
  const s = String(raw || "").toUpperCase();
  if (s === "COMPLETED") return "completed";
  if (s.includes("CANCEL")) return "cancelled";
  if (s === "IN_PROGRESS" || s === "INTAKE_SUBMITTED") return "in-progress";
  return "confirmed";
}

function mapBookingStatus(raw: unknown): BookingStatus {
  const s = String(raw || "").toUpperCase();
  if (s === "COMPLETED") return "completed";
  if (s.includes("CANCEL")) return "cancelled";
  if (s === "PENDING" || s === "IN_PROGRESS") return "pending-results";
  return "confirmed";
}

function isoDatePart(iso?: string | null, fallback = ""): string {
  if (!iso) return fallback;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso).slice(0, 10);
  return d.toISOString().slice(0, 10);
}

function isoTimePart(iso?: string | null): string {
  if (!iso) return "09:00";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "09:00";
  return `${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")}`;
}

export async function loadAdminData(todayISO: string): Promise<MockData> {
  const [patientsRes, doctorsRes, servicesRes, appointmentsRes, complianceRes, serviceRecordsRes] =
    await Promise.all([
      apiFetch<{ items?: Raw[] } | Raw[]>("/api/patients?page=1&page_size=100"),
      apiFetch<Raw[]>("/api/admin/doctors"),
      apiFetch<Raw[]>("/api/v1/public/services").catch(() => [] as Raw[]),
      apiFetch<{ items?: Raw[] } | Raw[]>("/api/appointments?page=1&page_size=100"),
      apiFetch<{ not_sent_by_doctor?: Raw[]; not_responded_by_user?: Raw[] }>(
        "/api/v1/admin/patients/compliance"
      ).catch(() => ({ not_sent_by_doctor: [], not_responded_by_user: [] })),
      apiFetch<Raw[]>("/api/v1/service-records").catch(() => [] as Raw[]),
    ]);

  const rawDoctors = unwrapItems<Raw>(doctorsRes);
  const doctors: Doctor[] = rawDoctors.map((d, idx) => ({
    id: String(d.id),
    name: String(d.full_name || d.name || "Doctor"),
    specialty: String(d.specialty || "General Medicine"),
    room: String(d.room || `Suite ${idx + 1}`),
    hue: typeof d.hue === "number" ? d.hue : (140 + idx * 37) % 360,
  }));

  const fallbackDocId = doctors[0]?.id ?? "";

  const rawServices = unwrapItems<Raw>(servicesRes);
  const icons: ServiceIconId[] = ["cardio", "blood", "mri", "ct", "ultrasound", "xray", "physio", "derm"];
  const services: Service[] = rawServices.map((s, idx) => ({
    id: String(s.id),
    name: String(s.name || "Clinical Service"),
    tagline: String(s.department || "Diagnostics"),
    price: Number(s.fee ?? 150),
    icon: icons[idx % icons.length],
  }));

  const rawPatients = unwrapItems<Raw>(patientsRes);
  const patients: Patient[] = rawPatients.map((p, idx) => ({
    id: String(p.id),
    name: String(p.full_name || p.name || "Patient"),
    email: String(p.email || ""),
    phone: String(p.phone || "On file"),
    dob: "On file",
    bloodType: "On file",
    insurance: "Concierge Member",
    condition: "Active Care",
    note: "",
    primaryDoctorId: fallbackDocId,
    registeredAt: isoDatePart(p.created_at, todayISO),
    hue: (130 + idx * 29) % 360,
  }));

  const rawApts = unwrapItems<Raw>(appointmentsRes);
  const appointments: Appointment[] = rawApts.map((a) => ({
    id: String(a.id),
    patientId: String(a.patient_id),
    doctorId: String(a.doctor_id || fallbackDocId),
    serviceId: String(a.clinical_service_id || services[0]?.id || "consult"),
    date: isoDatePart(a.scheduled_at, todayISO),
    time: isoTimePart(a.scheduled_at),
    status: mapApptStatus(a.status),
  }));

  const complianceItems: ComplianceItem[] = [];
  for (const row of complianceRes?.not_sent_by_doctor || []) {
    complianceItems.push({
      id: `ns-${row.appointment_id}`,
      appointmentId: String(row.appointment_id),
      kind: "checklist",
      label: `Checklist unsent · ${row.patient_name || row.email}`,
      status: "not-sent",
    });
  }
  for (const row of complianceRes?.not_responded_by_user || []) {
    complianceItems.push({
      id: `nr-${row.appointment_id}`,
      appointmentId: String(row.appointment_id),
      kind: "checklist",
      label: `Awaiting patient intake · ${row.patient_name || row.email}`,
      status: "sent",
    });
  }

  const rawBookings = unwrapItems<Raw>(serviceRecordsRes);
  const bookings: Booking[] = rawBookings.map((b) => ({
    id: String(b.id),
    patientId: String(b.patient_id),
    doctorId: String(b.doctor_id || fallbackDocId),
    serviceId: String(b.clinical_service_id || services[0]?.id || "service"),
    date: String(b.booking_date || todayISO).slice(0, 10),
    time: String(b.time_slot || "09:00"),
    status: mapBookingStatus(b.status),
  }));

  return {
    anchor: todayISO,
    patients,
    doctors,
    services,
    appointments,
    items: complianceItems,
    bookings,
  };
}
