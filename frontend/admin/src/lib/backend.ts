import { clinicParts, initialWindow, type StaffWindow } from "../../../clinic";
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
  if (s === "PENDING_RESULTS" || s === "PENDING" || s === "IN_PROGRESS") return "pending-results";
  return "confirmed";
}

export type AdminWindow = StaffWindow & {view: "visits" | "services" | "directory"; patient?: string};
export async function loadAdminData(todayISO: string, signal?: AbortSignal,
  window: AdminWindow = {...initialWindow,view:"visits"},
  cached?: Pick<MockData, "doctors" | "services">,
): Promise<MockData & {total:number}> {
  const query = new URLSearchParams({page:String(window.page),scope:window.scope,view:window.view});
  if (window.day) query.set("day",window.day);
  if (window.service && window.view !== "directory") query.set("service",window.service);
  if (window.patient) query.set("patient",window.patient);
  const [bundle, doctorsRes, servicesRes] = await Promise.all([
    apiFetch<Raw>("/api/admin/worklist?"+query, {signal}),
    cached ? [] : apiFetch<Raw[]>("/api/admin/doctors", {signal}),
    cached ? [] : apiFetch<Raw[]>("/api/v1/public/services", {signal}),
  ]);
  const {patients:patientsRes,appointments:appointmentsRes,records:serviceRecordsRes} = bundle;
  const clock = {today:bundle.today,timezone:bundle.timezone};
  if (!Array.isArray(patientsRes) || !Array.isArray(appointmentsRes) || !Array.isArray(serviceRecordsRes)
      || !Number.isInteger(bundle.total)) throw new Error("Incomplete worklist response");

  const rawDoctors = unwrapItems<Raw>(doctorsRes);
  const doctors: Doctor[] = cached?.doctors ?? rawDoctors.map((d, idx) => ({
    id: String(d.id),
    name: String(d.full_name || d.name || "Doctor"),
    specialty: String(d.specialty || "General Medicine"),
    room: String(d.room || `Suite ${idx + 1}`),
    hue: typeof d.hue === "number" ? d.hue : (140 + idx * 37) % 360,
  }));

  const assigned = new Map([...appointmentsRes,...serviceRecordsRes].map(a=>[a.patient_id,a.doctor_id]));

  const rawServices = unwrapItems<Raw>(servicesRes);
  const icons: ServiceIconId[] = ["cardio", "blood", "mri", "ct", "ultrasound", "xray", "physio", "derm"];
  const services: Service[] = cached?.services ?? rawServices.map((s, idx) => ({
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
    primaryDoctorId: assigned.get(p.id) || "",
    registeredAt: p.created_at ? clinicParts(p.created_at, clock.timezone).date : todayISO,
    hue: (130 + idx * 29) % 360,
  }));

  const rawApts = unwrapItems<Raw>(appointmentsRes);
  const appointments: Appointment[] = rawApts.map((a) => ({
    id: String(a.id),
    patientId: String(a.patient_id),
    doctorId: String(a.doctor_id || ""),
    serviceId: String(a.clinical_service_id || "consult"),
    ...clinicParts(a.scheduled_at, clock.timezone),
    status: mapApptStatus(a.status),
  }));

  const complianceItems: ComplianceItem[] = [];
  const names = new Map(patients.map(p => [p.id,p.name]));
  for (const row of appointmentsRes) {
    if (row.pending_results) {
      complianceItems.push({
        id:"result-"+row.id, appointmentId:row.id, kind:"lab",
        label:"Pending results · "+(names.get(row.patient_id) ?? "Unavailable"),status:"pending-results",
      });
    }
    if (row.assigned && !row.pending) continue;
    complianceItems.push({
      id: "check-" + row.id, appointmentId: row.id, kind:"checklist",
      label: (row.assigned ? "Awaiting patient intake · " : "Checklist unsent · ") + (names.get(row.patient_id) ?? "Unavailable"),
      status: row.assigned ? "sent" : "not-sent",
    });
  }

  const rawBookings = unwrapItems<Raw>(serviceRecordsRes);
  const bookings: Booking[] = rawBookings.map((b) => ({
    id: String(b.id),
    patientId: String(b.patient_id),
    doctorId: String(b.doctor_id || ""),
    serviceId: String(b.clinical_service_id || "service"),
    date: String(b.booking_date || todayISO).slice(0, 10),
    time: String(b.time_slot || "Unscheduled"),
    status: mapBookingStatus(b.status),
  }));

  return {
    total: bundle.total,
    anchor: clock.today,
    patients,
    doctors,
    services: [...services, ...Array.from(new Map(rawBookings.filter(b =>
      !services.some(s => s.id === String(b.clinical_service_id || "service"))
    ).map(b=>[b.clinical_service_id, {id:String(b.clinical_service_id || "service"),name:b.service_name,tagline:b.department,price:0,icon:"blood" as const}])).values())],
    appointments,
    items: complianceItems,
    bookings,
  };
}
