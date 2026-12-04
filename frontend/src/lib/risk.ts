import type { RiskSlug } from "./types";

/**
 * One risk palette, used by the map, the cards, the table, the heatmap and the
 * legend. Defined once here so a colour can never drift between views -- a
 * checkpoint that is orange on the map must be orange in the table.
 *
 * The ramp follows National Weather Service convention: green through yellow
 * and orange to red, then magenta for the most extreme band. Magenta rather
 * than a darker red because "No Travel" has to be unmistakable at the size of
 * a 5px map circle, and a second red is not.
 */
export interface RiskStyle {
  slug: RiskSlug;
  label: string;
  score: number;
  color: string;
  /** Lower-opacity fill for bars and badges. */
  soft: string;
  /** Readable text colour when `color` is the background. */
  onColor: string;
}

export const RISK_STYLES: Record<RiskSlug, RiskStyle> = {
  low: { slug: "low", label: "Low", score: 0, color: "#16a34a", soft: "rgba(22,163,74,0.16)", onColor: "#f0fdf4" },
  moderate: { slug: "moderate", label: "Moderate", score: 1, color: "#facc15", soft: "rgba(250,204,21,0.18)", onColor: "#1c1917" },
  high: { slug: "high", label: "High", score: 2, color: "#f97316", soft: "rgba(249,115,22,0.18)", onColor: "#1c1917" },
  severe: { slug: "severe", label: "Severe", score: 3, color: "#dc2626", soft: "rgba(220,38,38,0.2)", onColor: "#fef2f2" },
  no_travel: { slug: "no_travel", label: "No Travel", score: 4, color: "#c026d3", soft: "rgba(192,38,211,0.2)", onColor: "#fdf4ff" },
};

/** Worst-first, the order risk is presented in everywhere. */
export const RISK_ORDER: RiskSlug[] = ["no_travel", "severe", "high", "moderate", "low"];

/** Best-first, for stacked bars reading left to right. */
export const RISK_ORDER_ASCENDING: RiskSlug[] = ["low", "moderate", "high", "severe", "no_travel"];

const BY_SCORE: RiskSlug[] = ["low", "moderate", "high", "severe", "no_travel"];

export function riskFromScore(score: number): RiskStyle {
  const clamped = Math.max(0, Math.min(BY_SCORE.length - 1, Math.round(score)));
  return RISK_STYLES[BY_SCORE[clamped] as RiskSlug];
}

export function riskStyle(slug: RiskSlug): RiskStyle {
  return RISK_STYLES[slug] ?? RISK_STYLES.low;
}

/** MapLibre colour ramp keyed on a numeric `risk` property. */
export const MAP_RISK_COLOR_EXPRESSION = [
  "match",
  ["get", "risk"],
  0, RISK_STYLES.low.color,
  1, RISK_STYLES.moderate.color,
  2, RISK_STYLES.high.color,
  3, RISK_STYLES.severe.color,
  4, RISK_STYLES.no_travel.color,
  RISK_STYLES.low.color,
] as const;

/** Describes what drove a checkpoint's risk, for badges. */
export const DRIVER_LABELS: Record<string, string> = {
  wind: "Wind",
  rain: "Rain",
  snow: "Snow",
  load: "Load rule",
};
