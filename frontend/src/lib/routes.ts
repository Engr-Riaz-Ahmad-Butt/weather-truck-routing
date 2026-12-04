import type { Checkpoint, Route } from "./types";

/**
 * Per-route line colours.
 *
 * Deliberately chosen from hues the risk ramp does not use (green, yellow,
 * orange, red, magenta). If a route line were orange it would read as a High
 * risk warning, so routes get sky / violet / teal and risk keeps the warm end
 * of the spectrum to itself.
 */
export const ROUTE_COLORS = ["#38bdf8", "#a78bfa", "#2dd4bf", "#f472b6"] as const;

export function routeColor(index: number): string {
  return ROUTE_COLORS[index % ROUTE_COLORS.length] as string;
}

/**
 * Where the truck is after `elapsedSeconds` of driving.
 *
 * Interpolates between the two checkpoints that bracket the elapsed time,
 * using their known positions and cumulative driving times. Returns null when
 * the truck has not departed yet or has already arrived, so the marker simply
 * disappears rather than sticking to an endpoint.
 */
export function truckPositionAt(
  route: Route,
  elapsedSeconds: number,
): { coord: [number, number]; distanceMiles: number; checkpoint: Checkpoint } | null {
  const points = route.checkpoints;
  if (points.length < 2) return null;
  if (elapsedSeconds < 0) return null;

  const total = route.duration_seconds;
  if (elapsedSeconds > total) return null;

  let upper = points.findIndex((p) => p.elapsed_seconds >= elapsedSeconds);
  if (upper === -1) upper = points.length - 1;
  const lowerIndex = Math.max(0, upper - 1);
  const a = points[lowerIndex]!;
  const b = points[upper]!;

  const span = b.elapsed_seconds - a.elapsed_seconds;
  const fraction = span > 0 ? (elapsedSeconds - a.elapsed_seconds) / span : 0;

  return {
    coord: [
      a.longitude + (b.longitude - a.longitude) * fraction,
      a.latitude + (b.latitude - a.latitude) * fraction,
    ],
    distanceMiles: a.distance_miles + (b.distance_miles - a.distance_miles) * fraction,
    // Attribute conditions to the nearer checkpoint, which is the one whose
    // forecast actually describes where the truck is.
    checkpoint: fraction < 0.5 ? a : b,
  };
}

/**
 * The worst risk level the selected route meets in each of the next N hours.
 *
 * Drives the coloured band behind the time slider, so the control itself shows
 * when the trip is exposed rather than requiring the user to scrub blindly.
 */
export function riskByHour(route: Route, departureIso: string, hours: string[]): number[] {
  const departure = new Date(departureIso).getTime();
  return hours.map((hourIso) => {
    const hourStart = new Date(hourIso).getTime();
    const hourEnd = hourStart + 3600_000;
    let worst = -1;
    for (const checkpoint of route.checkpoints) {
      const arrival = departure + checkpoint.elapsed_seconds * 1000;
      if (arrival >= hourStart && arrival < hourEnd) {
        worst = Math.max(worst, checkpoint.risk_score);
      }
    }
    return worst;
  });
}

/** Total trip arrival time as an ISO string. */
export function arrivalIso(route: Route, departureIso: string): string {
  return new Date(new Date(departureIso).getTime() + route.duration_seconds * 1000).toISOString();
}
