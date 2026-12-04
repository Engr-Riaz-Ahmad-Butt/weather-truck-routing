/**
 * Formatting helpers.
 *
 * The API speaks UTC. Drivers think in local time, so every timestamp is
 * rendered in the browser's zone with the zone abbreviation shown once in the
 * header -- an ETA with no zone is worse than useless on a cross-country trip.
 */

const LOCAL_ZONE = Intl.DateTimeFormat().resolvedOptions().timeZone;

export function timeZoneLabel(): string {
  const parts = new Intl.DateTimeFormat(undefined, { timeZoneName: "short" }).formatToParts(
    new Date(),
  );
  return parts.find((p) => p.type === "timeZoneName")?.value ?? LOCAL_ZONE;
}

export function formatClock(iso: string): string {
  return new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).format(
    new Date(iso),
  );
}

export function formatDayClock(iso: string): string {
  return new Intl.DateTimeFormat(undefined, {
    weekday: "short",
    hour: "numeric",
    minute: "2-digit",
  }).format(new Date(iso));
}

export function formatFullDateTime(iso: string): string {
  return new Intl.DateTimeFormat(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  }).format(new Date(iso));
}

export function formatDuration(seconds: number): string {
  const totalMinutes = Math.round(seconds / 60);
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  if (hours && minutes) return `${hours}h ${minutes}m`;
  if (hours) return `${hours}h`;
  return `${minutes}m`;
}

export function formatMiles(miles: number): string {
  if (miles >= 100) return `${Math.round(miles).toLocaleString()} mi`;
  if (miles >= 10) return `${miles.toFixed(0)} mi`;
  return `${miles.toFixed(1)} mi`;
}

export function formatPounds(lb: number): string {
  return `${Math.round(lb).toLocaleString()} lb`;
}

export function formatWind(mph: number): string {
  return `${Math.round(mph)} mph`;
}

export function formatRate(inchesPerHour: number): string {
  if (inchesPerHour <= 0) return "0";
  if (inchesPerHour < 0.01) return "<0.01";
  return inchesPerHour.toFixed(2);
}

/** A datetime-local input value for a Date, in the browser's own zone. */
export function toDateTimeLocalValue(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}

/** Interprets a datetime-local value as local time and returns a UTC ISO string. */
export function fromDateTimeLocalValue(value: string): string {
  return new Date(value).toISOString();
}
