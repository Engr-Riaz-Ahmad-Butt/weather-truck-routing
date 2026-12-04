/** Mirrors the backend response contract in `routing/services/planner.py`. */

export type RiskSlug = "low" | "moderate" | "high" | "severe" | "no_travel";

export interface Place {
  query: string;
  name: string;
  longitude: number;
  latitude: number;
}

export interface WeatherReading {
  valid_at: string;
  wind_mph: number;
  gust_mph: number;
  rain_in_per_hr: number;
  snow_in_per_hr: number;
  temperature_f: number;
  weather_code: number;
  /** True when the ETA fell outside the forecast and the nearest hour was used. */
  clamped: boolean;
}

export interface Checkpoint {
  index: number;
  longitude: number;
  latitude: number;
  distance_miles: number;
  /** Miles of road this checkpoint is responsible for. */
  segment_miles: number;
  eta: string;
  elapsed_seconds: number;
  risk_level: RiskSlug;
  risk_label: string;
  risk_score: number;
  risk_driver: "wind" | "rain" | "snow" | "load";
  risk_reasons: string[];
  wind_level: RiskSlug;
  rain_level: RiskSlug;
  snow_level: RiskSlug;
  weather: WeatherReading;
}

export interface RouteRisk {
  total_miles: number;
  average_risk: number;
  worst_level: RiskSlug;
  worst_level_label: string;
  checkpoint_count: number;
  is_drivable: boolean;
  miles_by_level: Record<RiskSlug, number>;
}

export interface Route {
  index: number;
  name: string;
  tags: string[];
  recommended: boolean;
  provider: string;
  synthetic: boolean;
  via_roads: string[];
  distance_miles: number;
  duration_seconds: number;
  effective_interval_miles: number;
  /** [lon, lat] pairs, simplified for display. */
  geometry: [number, number][];
  risk: RouteRisk;
  checkpoints: Checkpoint[];
}

export interface Heatmap {
  points: [number, number][];
  hours: string[];
  /** levels[pointIndex][hourIndex] — risk 0..4, including this truck's load. */
  levels: number[][];
  wind_mph: number[][];
  rain_in_per_hr: number[][];
  snow_in_per_hr: number[][];
}

export interface TripPlan {
  origin: Place;
  destination: Place;
  departure: string;
  load_lb: number;
  requested_interval_miles: number;
  generated_at: string;
  recommended_index: number;
  recommendation: {
    route_index: number;
    headline: string;
    reasons: string[];
  };
  warnings: string[];
  simulation:
    | { active: false }
    | { active: true; key: string; label: string; description: string };
  routes: Route[];
  heatmap: Heatmap | null;
  meta: {
    elapsed_ms: number;
    route_count: number;
    checkpoint_count: number;
    routing_provider: string;
  };
}

export interface Scenario {
  key: string;
  label: string;
  description: string;
}

export interface Health {
  status: string;
  routing_provider: string;
  ors_key_configured: boolean;
  sample_intervals_miles: number[];
  forecast_horizon_hours: number;
  max_load_lb: number;
  max_checkpoints_per_route: number;
}

export interface PlanRequest {
  origin: string;
  destination: string;
  departure: string;
  load_lb: number;
  interval_miles: number;
  simulate?: string | null;
}

/** The backend's single error envelope. */
export interface ApiErrorBody {
  error: {
    code: string;
    message: string;
    detail?: unknown;
  };
}
