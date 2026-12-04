import { ChevronIcon } from "./Icons";
import { formatClock, formatMiles, formatRate, formatWind } from "../lib/format";
import { DRIVER_LABELS, riskStyle } from "../lib/risk";
import type { Route } from "../lib/types";

interface Props {
  route: Route | undefined;
  open: boolean;
  onToggle: () => void;
  activeCheckpoint: number | null;
  onSelectCheckpoint: (index: number) => void;
}

/**
 * Every checkpoint as a table: distance, ETA, risk, the three readings, and
 * the reason the level was assigned.
 *
 * The map answers "where is it bad"; this answers "why, and exactly when".
 * Collapsed by default so it never competes with the map for space.
 */
export default function CheckpointDrawer({
  route,
  open,
  onToggle,
  activeCheckpoint,
  onSelectCheckpoint,
}: Props) {
  if (!route) return null;

  const elevated = route.checkpoints.filter((c) => c.risk_score > 0).length;

  return (
    <div className="drawer" data-open={open}>
      <button type="button" className="drawer__handle" onClick={onToggle} aria-expanded={open}>
        <span className="drawer__title">{route.name} checkpoints</span>
        <span className="drawer__count tnum">
          {route.checkpoints.length} points every {route.effective_interval_miles} mi
          {elevated > 0 && ` · ${elevated} above Low`}
        </span>
        <span className="drawer__spacer" />
        <ChevronIcon
          size={16}
          className=""
          // Rotate to point the way the drawer will move.
        />
        <span className="sr-only">{open ? "Collapse" : "Expand"} checkpoint table</span>
      </button>

      <div className="drawer__scroll">
        <table className="table">
          <thead>
            <tr>
              <th>#</th>
              <th className="num">Mile</th>
              <th>ETA</th>
              <th>Risk</th>
              <th>Cause</th>
              <th className="num">Wind</th>
              <th className="num">Rain</th>
              <th className="num">Snow</th>
              <th className="reason">Why</th>
            </tr>
          </thead>
          <tbody>
            {route.checkpoints.map((checkpoint) => {
              const style = riskStyle(checkpoint.risk_level);
              return (
                <tr
                  key={checkpoint.index}
                  data-active={activeCheckpoint === checkpoint.index}
                  onClick={() => onSelectCheckpoint(checkpoint.index)}
                >
                  <td data-label="#" style={{ color: "var(--text-tertiary)" }}>{checkpoint.index + 1}</td>
                  <td className="num" data-label="Mile">{formatMiles(checkpoint.distance_miles)}</td>
                  <td className="tnum" data-label="ETA">{formatClock(checkpoint.eta)}</td>
                  <td data-label="Risk">
                    <span
                      className="risk-pill"
                      style={{ background: style.soft, color: style.color }}
                    >
                      <span className="dot" style={{ background: style.color }} />
                      {checkpoint.risk_label}
                    </span>
                  </td>
                  <td data-label="Cause" style={{ color: "var(--text-tertiary)", fontSize: "0.75rem" }}>
                    {checkpoint.risk_score > 0
                      ? DRIVER_LABELS[checkpoint.risk_driver] ?? checkpoint.risk_driver
                      : "—"}
                  </td>
                  <td className="num" data-label="Wind">{formatWind(checkpoint.weather.wind_mph)}</td>
                  <td className="num" data-label="Rain">{formatRate(checkpoint.weather.rain_in_per_hr)}</td>
                  <td className="num" data-label="Snow">{formatRate(checkpoint.weather.snow_in_per_hr)}</td>
                  <td className="reason" data-label="Why">{checkpoint.risk_reasons[0]}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
