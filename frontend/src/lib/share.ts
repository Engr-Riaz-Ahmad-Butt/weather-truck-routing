import type { FormValues } from "../components/TripForm";
import { toDateTimeLocalValue } from "./format";

/**
 * Trip parameters in the URL.
 *
 * Two reasons this exists. A dispatcher can send a planned trip to a driver as
 * a link rather than a screenshot, and the state that produced a plan is
 * reproducible -- useful when someone reports that a recommendation looked
 * wrong.
 *
 * `auto=1` plans immediately on load, which is what makes a shared link land
 * on the result rather than on a pre-filled form.
 */
export interface ShareState {
  values: Partial<FormValues>;
  auto: boolean;
}

export function readShareState(search: string): ShareState {
  const params = new URLSearchParams(search);
  const values: Partial<FormValues> = {};

  const origin = params.get("from");
  const destination = params.get("to");
  const departure = params.get("at");
  const load = params.get("load");
  const interval = params.get("every");
  const simulate = params.get("sim");

  if (origin) values.origin = origin;
  if (destination) values.destination = destination;
  if (departure) {
    const parsed = new Date(departure);
    if (!Number.isNaN(parsed.getTime())) values.departure = toDateTimeLocalValue(parsed);
  }
  if (load && Number.isFinite(Number(load))) values.loadLb = String(Number(load));
  if (interval && [10, 25, 50].includes(Number(interval))) {
    values.intervalMiles = Number(interval);
  }
  if (simulate) values.simulate = simulate;

  return { values, auto: params.get("auto") === "1" };
}

export function buildShareUrl(values: FormValues, departureIso: string): string {
  const params = new URLSearchParams({
    from: values.origin,
    to: values.destination,
    at: departureIso,
    load: String(Number(values.loadLb) || 0),
    every: String(values.intervalMiles),
    auto: "1",
  });
  if (values.simulate && values.simulate !== "none") params.set("sim", values.simulate);
  return `${window.location.origin}${window.location.pathname}?${params.toString()}`;
}
