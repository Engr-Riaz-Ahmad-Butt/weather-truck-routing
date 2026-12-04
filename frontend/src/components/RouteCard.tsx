import RiskBar from "./RiskBar";
import { AlertIcon, CheckIcon } from "./Icons";
import { formatDayClock, formatDuration, formatMiles } from "../lib/format";
import { riskStyle } from "../lib/risk";
import { arrivalIso, routeColor } from "../lib/routes";
import type { Route } from "../lib/types";

interface Props {
  route: Route;
  /** Departure, so the card can show when this route actually gets there. */
  departureIso: string;
  selected: boolean;
  onSelect: () => void;
}

export default function RouteCard({ route, departureIso, selected, onSelect }: Props) {
  const worst = riskStyle(route.risk.worst_level);
  const blocked = !route.risk.is_drivable;

  return (
    <button
      type="button"
      className={`route-card${blocked ? " route-card--blocked" : ""}`}
      style={{ ["--route-color" as string]: routeColor(route.index) }}
      aria-pressed={selected}
      onClick={onSelect}
    >
      <div className="route-card__top">
        <span className="route-card__name">{route.name}</span>
        {route.recommended && (
          <span className="badge badge--recommend">
            <CheckIcon size={11} />
            Recommended
          </span>
        )}
        {blocked && (
          <span className="badge" style={{ background: worst.soft, color: worst.color }}>
            <AlertIcon size={11} />
            Not drivable
          </span>
        )}
        <span className="route-card__tags">
          {route.tags.map((tag) => (
            <span className="badge badge--outline" key={tag}>
              {tag}
            </span>
          ))}
        </span>
      </div>

      <div className="route-card__stats">
        <div>
          <div className="stat__value tnum">{formatMiles(route.distance_miles)}</div>
          <div className="stat__label">Distance</div>
        </div>
        <div>
          <div className="stat__value tnum">{formatDuration(route.duration_seconds)}</div>
          <div className="stat__label">Drive time</div>
        </div>
        <div>
          {/* Drive time answers "how long"; arrival answers "can I make the
              delivery window", which is the question a dispatcher asks. */}
          <div className="stat__value tnum">
            {formatDayClock(arrivalIso(route, departureIso))}
          </div>
          <div className="stat__label">Arrives</div>
        </div>
        <div>
          <div className="stat__value" style={{ color: worst.color }}>
            {worst.label}
          </div>
          <div className="stat__label">Worst point</div>
        </div>
      </div>

      {route.via_roads.length > 0 && (
        <div className="route-card__roads">via {route.via_roads.join(" · ")}</div>
      )}

      <RiskBar risk={route.risk} />
    </button>
  );
}
