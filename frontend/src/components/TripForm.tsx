import { CITY_SUGGESTIONS } from "../lib/cities";
import { FlaskIcon, SwapIcon, TruckIcon } from "./Icons";
import type { Scenario } from "../lib/types";

export interface FormValues {
  origin: string;
  destination: string;
  departure: string;
  loadLb: string;
  intervalMiles: number;
  simulate: string;
}

interface Props {
  values: FormValues;
  onChange: (patch: Partial<FormValues>) => void;
  onSubmit: () => void;
  onSwapEndpoints: () => void;
  loading: boolean;
  fieldErrors: Record<string, string>;
  intervals: number[];
  scenarios: Scenario[];
  maxLoadLb: number;
}

/** Common load weights, chosen to sit either side of the two load-rule limits. */
const LOAD_PRESETS = [
  { label: "Empty", value: 14000, note: "tractor + empty trailer" },
  { label: "30k", value: 30000, note: "at the 45-54 mph limit" },
  { label: "45k", value: 45000, note: "above both load limits" },
  { label: "Max", value: 80000, note: "US interstate gross limit" },
];

export default function TripForm({
  values,
  onChange,
  onSubmit,
  onSwapEndpoints,
  loading,
  fieldErrors,
  intervals,
  scenarios,
  maxLoadLb,
}: Props) {
  return (
    <form
      className="form"
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit();
      }}
    >
      <datalist id="city-suggestions">
        {CITY_SUGGESTIONS.map((city) => (
          <option key={city} value={city} />
        ))}
      </datalist>

      <div className="endpoints">
        <div className="field">
          <label className="field__label" htmlFor="origin">
            Origin
          </label>
          <input
            id="origin"
            className="input"
            list="city-suggestions"
            placeholder="Chicago, IL"
            autoComplete="off"
            value={values.origin}
            aria-invalid={Boolean(fieldErrors.origin)}
            onChange={(event) => onChange({ origin: event.target.value })}
            disabled={loading}
          />
          {fieldErrors.origin && <span className="field__error">{fieldErrors.origin}</span>}
        </div>

        <button
          type="button"
          className="endpoints__swap"
          onClick={onSwapEndpoints}
          disabled={loading}
          title="Swap origin and destination"
          aria-label="Swap origin and destination"
        >
          <SwapIcon />
        </button>

        <div className="field">
          <label className="field__label" htmlFor="destination">
            Destination
          </label>
          <input
            id="destination"
            className="input"
            list="city-suggestions"
            placeholder="Denver, CO"
            autoComplete="off"
            value={values.destination}
            aria-invalid={Boolean(fieldErrors.destination)}
            onChange={(event) => onChange({ destination: event.target.value })}
            disabled={loading}
          />
          {fieldErrors.destination && (
            <span className="field__error">{fieldErrors.destination}</span>
          )}
        </div>
      </div>

      <div className="field">
        <label className="field__label" htmlFor="departure">
          Departure
        </label>
        <input
          id="departure"
          className="input"
          type="datetime-local"
          value={values.departure}
          aria-invalid={Boolean(fieldErrors.departure)}
          onChange={(event) => onChange({ departure: event.target.value })}
          disabled={loading}
        />
        {fieldErrors.departure ? (
          <span className="field__error">{fieldErrors.departure}</span>
        ) : (
          <span className="field__hint">
            Weather is sampled at the truck&rsquo;s arrival time at each checkpoint.
          </span>
        )}
      </div>

      <div className="field">
        <label className="field__label" htmlFor="load">
          Load weight
        </label>
        <input
          id="load"
          className="input"
          type="number"
          inputMode="numeric"
          min={0}
          max={maxLoadLb}
          step={500}
          value={values.loadLb}
          aria-invalid={Boolean(fieldErrors.load_lb)}
          onChange={(event) => onChange({ loadLb: event.target.value })}
          disabled={loading}
        />
        <div className="segmented" role="group" aria-label="Load weight presets">
          {LOAD_PRESETS.map((preset) => (
            <button
              key={preset.value}
              type="button"
              className="segmented__option"
              aria-pressed={Number(values.loadLb) === preset.value}
              onClick={() => onChange({ loadLb: String(preset.value) })}
              disabled={loading}
              title={`${preset.value.toLocaleString()} lb — ${preset.note}`}
            >
              {preset.label}
            </button>
          ))}
        </div>
        {fieldErrors.load_lb ? (
          <span className="field__error">{fieldErrors.load_lb}</span>
        ) : (
          <span className="field__hint">
            Above 30,000 lb a 45&ndash;54 mph wind becomes No Travel; above 40,000 lb a
            35&ndash;44 mph wind becomes Severe.
          </span>
        )}
      </div>

      <div className="field">
        <span className="field__label">Checkpoint spacing</span>
        <div className="segmented" role="group" aria-label="Checkpoint spacing in miles">
          {intervals.map((miles) => (
            <button
              key={miles}
              type="button"
              className="segmented__option"
              aria-pressed={values.intervalMiles === miles}
              onClick={() => onChange({ intervalMiles: miles })}
              disabled={loading}
            >
              {miles} mi
            </button>
          ))}
        </div>
        {fieldErrors.interval_miles && (
          <span className="field__error">{fieldErrors.interval_miles}</span>
        )}
      </div>

      {scenarios.length > 0 && (
        <div className="field">
          <label className="field__label" htmlFor="simulate">
            <span style={{ display: "inline-flex", alignItems: "center", gap: "0.3rem" }}>
              <FlaskIcon size={13} />
              Simulated weather
            </span>
          </label>
          <select
            id="simulate"
            className="select"
            value={values.simulate}
            onChange={(event) => onChange({ simulate: event.target.value })}
            disabled={loading}
          >
            <option value="none">None &mdash; use the real forecast</option>
            {scenarios.map((scenario) => (
              <option key={scenario.key} value={scenario.key}>
                {scenario.label}
              </option>
            ))}
          </select>
          <span className="field__hint">
            {values.simulate === "none"
              ? "Real conditions are usually calm, so every route scores Low. Pick a scenario to see the risk logic work."
              : scenarios.find((s) => s.key === values.simulate)?.description}
          </span>
        </div>
      )}

      <button type="submit" className="btn btn--primary btn--block" disabled={loading}>
        {loading ? (
          <>
            <span className="spinner" />
            Planning&hellip;
          </>
        ) : (
          <>
            <TruckIcon size={16} />
            Plan safest route
          </>
        )}
      </button>
    </form>
  );
}
