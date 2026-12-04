import { RISK_ORDER_ASCENDING, riskStyle } from "../lib/risk";
import { formatMiles } from "../lib/format";
import type { RouteRisk } from "../lib/types";

interface Props {
  risk: RouteRisk;
  showLegend?: boolean;
}

/**
 * A stacked proportional bar of how many miles the route spends at each risk
 * level.
 *
 * This is the single most useful comparison between routes -- far more so than
 * an average, which hides a short stretch of Severe inside a long calm trip --
 * so it is the visual anchor of every route card.
 */
export default function RiskBar({ risk, showLegend = true }: Props) {
  const total = risk.total_miles || 1;
  const present = RISK_ORDER_ASCENDING.filter((slug) => (risk.miles_by_level[slug] ?? 0) > 0.05);

  return (
    <div>
      <div
        className="risk-bar"
        role="img"
        aria-label={present
          .map((slug) => `${formatMiles(risk.miles_by_level[slug] ?? 0)} ${riskStyle(slug).label}`)
          .join(", ")}
      >
        {present.map((slug) => {
          const miles = risk.miles_by_level[slug] ?? 0;
          return (
            <div
              key={slug}
              className="risk-bar__segment"
              style={{
                width: `${(miles / total) * 100}%`,
                background: riskStyle(slug).color,
              }}
              title={`${formatMiles(miles)} at ${riskStyle(slug).label} risk`}
            />
          );
        })}
      </div>

      {showLegend && (
        <div className="risk-bar__legend">
          {present.map((slug) => (
            <span className="risk-bar__item" key={slug}>
              <span className="dot" style={{ background: riskStyle(slug).color }} />
              <span className="tnum">{formatMiles(risk.miles_by_level[slug] ?? 0)}</span>
              <span style={{ color: "var(--text-tertiary)" }}>{riskStyle(slug).label}</span>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
