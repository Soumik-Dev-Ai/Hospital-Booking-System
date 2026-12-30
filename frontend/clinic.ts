/** Shared clinic civil dates. Parse API instants in the facility's IANA time zone. */
export type ClinicClock = { timezone: string; today: string };
type Fetch = <T>(path: string) => Promise<T>;

export function clinicParts(iso: string, timezone: string) {
  // SQLite serializes UTC instants without the offset stored by PostgreSQL.
  const date = new Date(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(iso) ? iso + "Z" : iso);
  if (!iso || !Number.isFinite(date.getTime())) throw new Error("Invalid appointment timestamp");
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: timezone, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(date);
  const get = (type: string) => parts.find((p) => p.type === type)!.value;
  return {
    date: `${get("year")}-${get("month")}-${get("day")}`,
    time: `${get("hour")}:${get("minute")}`,
  };
}

export async function worklist<T extends { id?: unknown }>(get: Fetch, path: string): Promise<T[]> {
  const rows = new Map<string, T>();
  for (let page = 1; ; page++) {
    const result = await get<{ items: T[]; total: number }>(
      `${path}${path.includes("?") ? "&" : "?"}page=${page}&page_size=100`
    );
    const before = rows.size;
    for (const row of result.items) rows.set(String(row.id), row);
    if (rows.size >= result.total) return Array.from(rows.values());
    if (rows.size === before) throw new Error("Schedule changed while loading. Refresh the list.");
  }
}

export type StaffWindow = {
  scope: "day" | "week" | "open" | "all";
  day: string;
  service: string;
  page: number;
};
export const initialWindow: StaffWindow = { scope: "week", day: "", service: "", page: 1 };
export const PAGE_SIZE = 50;

export function doctorWindow(window: StaffWindow, today: string) {
  const query = new URLSearchParams({page: String(window.page), page_size: String(PAGE_SIZE)});
  if (window.scope === "open") query.set("open_only", "true");
  if (window.service) query.set("service", window.service);
  if (window.scope === "day" || window.scope === "week") {
    const first = window.day || today;
    const last = new Date(first + "T00:00:00Z");
    if (window.scope === "week") last.setUTCDate(last.getUTCDate()+6);
    query.set("from", first);
    query.set("to", last.toISOString().slice(0,10));
  }
  return query;
}

// Only retry idempotent reads. Keep cancellation and the original request timeout.
export async function readWithBackoff(url: string, options: RequestInit) {
  const response = await fetch(url, options);
  if (response.status !== 429 || (options.method ?? "GET").toUpperCase() !== "GET") return response;
  const seconds = Number(response.headers.get("Retry-After"));
  if (!Number.isFinite(seconds) || seconds <= 0 || seconds > 5) return response;
  const signal = options.signal;
  signal?.throwIfAborted();
  await new Promise<void>((resolve, reject) => {
    const abort = () => { clearTimeout(timer); reject(signal?.reason); };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort",abort);
      resolve();
    },seconds*1000);
    signal?.addEventListener("abort",abort,{once:true});
  });
  return fetch(url, options);
}
