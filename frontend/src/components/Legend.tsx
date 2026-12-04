import { RISK_ORDER, riskStyle } from "../lib/risk";

/**
 * The risk key, including the actual thresholds.
 *
 * Showing the numbers matters: a driver needs to know that "High" means
 * 35-44 mph wind, not just that it is worse than Moderate. Without them the
 * colours are an opaque judgement rather than a reading.
 */
export default function Legend() {
  return (
    <div className="map-panel map-panel--legend">
      <div className="section__label" style={{ marginBottom: "var(--s2)" }}>
        Risk level
      </div>
      <div className="legend__items">
        {RISK_ORDER.map((slug) => (
          <div className="legend__item" key={slug}>
            <span className="legend__swatch" style={{ background: riskStyle(slug).color }} />
            {riskStyle(slug).label}
          </div>
        ))}
      </div>
      <div className="legend__thresholds">
        <strong style={{ color: "var(--text-secondary)" }}>Wind</strong> 25 / 35 / 45 / 55 mph
        <br />
        <strong style={{ color: "var(--text-secondary)" }}>Rain</strong> 0.10 / 0.25 / 0.50 / 1.00 in&middot;hr
        <br />
        <strong style={{ color: "var(--text-secondary)" }}>Snow</strong> 0.5 / 1.0 / 2.0 / 3.0 in&middot;hr
      </div>
    </div>
  );
}
