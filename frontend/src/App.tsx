import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import CheckpointDrawer from "./components/CheckpointDrawer";
import Header from "./components/Header";
import LayerToggles, { type LayerState } from "./components/LayerToggles";
import Legend from "./components/Legend";
import MapView from "./components/MapView";
import RecommendationPanel from "./components/RecommendationPanel";
import RouteCard from "./components/RouteCard";
import TimeSlider from "./components/TimeSlider";
import TripForm, { type FormValues } from "./components/TripForm";
import { AlertIcon, FlaskIcon, RouteIcon } from "./components/Icons";
import { ApiError, fetchHealth, fetchScenarios, planTrip } from "./lib/api";
import { fromDateTimeLocalValue, toDateTimeLocalValue } from "./lib/format";
import { riskByHour, truckPositionAt } from "./lib/routes";
import { buildShareUrl, readShareState } from "./lib/share";
import type { Health, Scenario, TripPlan } from "./lib/types";

type ServerState = "checking" | "ready" | "waking" | "unreachable";

/** Milliseconds per animation frame when the forecast is playing. */
const PLAY_INTERVAL_MS = 420;

function defaultDeparture(): string {
  const date = new Date();
  date.setHours(date.getHours() + 3, 0, 0, 0);
  return toDateTimeLocalValue(date);
}

const DEFAULT_FORM: FormValues = {
  origin: "Chicago, IL",
  destination: "Denver, CO",
  departure: defaultDeparture(),
  loadLb: "45000",
  intervalMiles: 25,
  // Defaults to the real forecast. Offering a simulation by default would
  // misrepresent synthetic weather as a genuine one.
  simulate: "none",
};

/**
 * Theme precedence: an explicit ?theme= override, then the user's own earlier
 * choice, then the operating system setting. Defaulting to dark regardless of
 * the OS is the kind of small disregard that makes an app feel imposed on the
 * machine rather than part of it.
 */
function initialTheme(): "dark" | "light" {
  const requested = new URLSearchParams(window.location.search).get("theme");
  if (requested === "light" || requested === "dark") return requested;

  const stored = localStorage.getItem("theme");
  if (stored === "light" || stored === "dark") return stored;

  return window.matchMedia?.("(prefers-color-scheme: light)").matches ? "light" : "dark";
}

/** A shared link's parameters win over the defaults. */
const SHARED = readShareState(window.location.search);
const INITIAL_FORM: FormValues = { ...DEFAULT_FORM, ...SHARED.values };

export default function App() {
  const [theme, setTheme] = useState<"dark" | "light">(initialTheme);
  const [form, setForm] = useState<FormValues>(INITIAL_FORM);
  const [plan, setPlan] = useState<TripPlan | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [health, setHealth] = useState<Health | null>(null);
  const [serverState, setServerState] = useState<ServerState>("checking");

  const [selectedRouteIndex, setSelectedRouteIndex] = useState(0);
  const [hourIndex, setHourIndex] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [activeCheckpoint, setActiveCheckpoint] = useState<number | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [layers, setLayers] = useState<LayerState>({
    routes: true,
    checkpoints: true,
    heatmap: true,
  });

  const [copied, setCopied] = useState(false);
  /** Slide-over trip panel. Styling makes it a no-op above 56rem. */
  const [panelOpen, setPanelOpen] = useState(false);
  const inFlight = useRef<AbortController | null>(null);
  const autoPlanned = useRef(false);

  /* --- Theme ------------------------------------------------------------ */

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("theme", theme);
  }, [theme]);

  /* --- Startup: wake the server and load scenario metadata ------------- */

  useEffect(() => {
    const controller = new AbortController();
    // Free hosting tiers sleep. If health has not answered in 2.5s the server
    // is almost certainly cold-starting, which is worth saying out loud --
    // otherwise a 50-second wait reads as a broken app.
    const slowTimer = window.setTimeout(() => {
      setServerState((current) => (current === "checking" ? "waking" : current));
    }, 2500);

    fetchHealth(controller.signal)
      .then((result) => {
        setHealth(result);
        setServerState("ready");
      })
      .catch(() => setServerState("unreachable"))
      .finally(() => window.clearTimeout(slowTimer));

    fetchScenarios()
      .then((result) => setScenarios(result.scenarios))
      .catch(() => setScenarios([]));

    return () => {
      controller.abort();
      window.clearTimeout(slowTimer);
    };
  }, []);

  /* --- Planning --------------------------------------------------------- */

  const submit = useCallback(
    async (overrides: Partial<FormValues> = {}) => {
      const values = { ...form, ...overrides };
      // Supersede any request still running so a fast second submit cannot be
      // overwritten by the slower first one resolving later.
      inFlight.current?.abort();
      const controller = new AbortController();
      inFlight.current = controller;

      setLoading(true);
      setError(null);
      try {
        const result = await planTrip(
          {
            origin: values.origin,
            destination: values.destination,
            departure: fromDateTimeLocalValue(values.departure),
            load_lb: Number(values.loadLb) || 0,
            interval_miles: values.intervalMiles,
            simulate: values.simulate === "none" ? null : values.simulate,
          },
          controller.signal,
        );
        setPlan(result);
        // Keep the address bar in step with what is on screen, so a copy of
        // the URL always reproduces the plan being looked at.
        window.history.replaceState(null, "", buildShareUrl(values, result.departure));
        setSelectedRouteIndex(result.recommended_index);
        setHourIndex(0);
        setActiveCheckpoint(null);
        setPlaying(false);
        setServerState("ready");
      } catch (caught) {
        if (controller.signal.aborted) return;
        setError(
          caught instanceof ApiError
            ? caught
            : new ApiError("unknown", "Something went wrong while planning the trip.", 0),
        );
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    },
    [form],
  );

  const updateForm = useCallback((patch: Partial<FormValues>) => {
    setForm((current) => ({ ...current, ...patch }));
  }, []);

  const swapEndpoints = useCallback(() => {
    setForm((current) => ({
      ...current,
      origin: current.destination,
      destination: current.origin,
    }));
  }, []);

  const runDemo = useCallback(() => {
    const demo: Partial<FormValues> = { simulate: "winter_storm" };
    setForm((current) => ({ ...current, ...demo }));
    void submit(demo);
  }, [submit]);

  useEffect(() => {
    if (!panelOpen) return;
    const onEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setPanelOpen(false);
    };
    window.addEventListener("keydown", onEscape);
    return () => window.removeEventListener("keydown", onEscape);
  }, [panelOpen]);

  /* Plan immediately when arriving from a shared link. */
  useEffect(() => {
    if (!SHARED.auto || autoPlanned.current) return;
    autoPlanned.current = true;
    void submit();
    // Intentionally runs once: `submit` closes over the initial form, which is
    // exactly the shared state we want to plan.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /* --- Forecast animation ----------------------------------------------- */

  const hourCount = plan?.heatmap?.hours.length ?? 0;

  useEffect(() => {
    if (!playing || hourCount === 0) return;
    const timer = window.setInterval(() => {
      setHourIndex((current) => (current + 1) % hourCount);
    }, PLAY_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [playing, hourCount]);

  /* Keyboard scrubbing: arrow keys nudge the hour, space plays. */
  useEffect(() => {
    if (!plan?.heatmap) return;
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (target && ["INPUT", "SELECT", "TEXTAREA"].includes(target.tagName)) return;
      if (event.key === "ArrowRight") {
        setHourIndex((h) => Math.min(hourCount - 1, h + 1));
      } else if (event.key === "ArrowLeft") {
        setHourIndex((h) => Math.max(0, h - 1));
      } else if (event.code === "Space") {
        event.preventDefault();
        setPlaying((p) => !p);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [plan, hourCount]);

  /* --- Derived ---------------------------------------------------------- */

  const selectedRoute = plan?.routes[selectedRouteIndex];

  const riskBand = useMemo(() => {
    if (!plan?.heatmap || !selectedRoute) return [];
    return riskByHour(selectedRoute, plan.departure, plan.heatmap.hours);
  }, [plan, selectedRoute]);

  const truck = useMemo(() => {
    if (!plan?.heatmap || !selectedRoute) return null;
    const hourIso = plan.heatmap.hours[Math.min(hourIndex, plan.heatmap.hours.length - 1)];
    if (!hourIso) return null;
    const elapsed = (new Date(hourIso).getTime() - new Date(plan.departure).getTime()) / 1000;
    const position = truckPositionAt(selectedRoute, elapsed);
    return position
      ? { distanceMiles: position.distanceMiles, checkpoint: position.checkpoint }
      : null;
  }, [plan, selectedRoute, hourIndex]);

  const simulationActive = plan?.simulation.active === true;

  return (
    <div className="app">
      <Header
        theme={theme}
        onToggleTheme={() => setTheme(theme === "dark" ? "light" : "dark")}
        health={health}
        plan={plan}
        panelOpen={panelOpen}
        onTogglePanel={() => setPanelOpen((open) => !open)}
      />

      <div className="app__body">
        <button
          type="button"
          className="scrim"
          data-visible={panelOpen}
          aria-hidden="true"
          tabIndex={-1}
          onClick={() => setPanelOpen(false)}
        />

        <aside className="sidebar" id="trip-panel" data-open={panelOpen}>
          <div className="sidebar__scroll">
            <section>
              <div className="section__label">Trip</div>
              <TripForm
                values={form}
                onChange={updateForm}
                onSubmit={() => void submit()}
                onSwapEndpoints={swapEndpoints}
                loading={loading}
                fieldErrors={error?.fieldErrors ?? {}}
                intervals={health?.sample_intervals_miles ?? [10, 25, 50]}
                scenarios={scenarios}
                maxLoadLb={health?.max_load_lb ?? 250000}
              />
            </section>

            {loading && (
              <div className="progress">
                <div className="progress__bar" />
              </div>
            )}

            {error && (
              <div className={`banner banner--${error.isRetryable ? "warn" : "danger"}`}>
                <AlertIcon size={16} className="banner__icon" />
                <div className="banner__body">
                  <div className="banner__title">
                    {error.isRetryable ? "Service busy" : "Could not plan this trip"}
                  </div>
                  <p>{error.message}</p>
                  {error.isRetryable && (
                    <button
                      type="button"
                      className="btn btn--ghost"
                      style={{ marginTop: "var(--s2)", paddingLeft: 0 }}
                      onClick={() => void submit()}
                    >
                      Try again
                    </button>
                  )}
                </div>
              </div>
            )}

            {simulationActive && plan.simulation.active && (
              <div className="banner banner--simulate">
                <FlaskIcon size={16} className="banner__icon" />
                <div className="banner__body">
                  <div className="banner__title">Simulated weather: {plan.simulation.label}</div>
                  <p>
                    These conditions are synthetic, overlaid on the real forecast to
                    demonstrate the risk rules. Switch to &ldquo;None&rdquo; for the genuine
                    forecast.
                  </p>
                </div>
              </div>
            )}

            {plan && plan.warnings.filter((w) => !w.startsWith("Simulated")).length > 0 && (
              <div className="banner banner--warn">
                <AlertIcon size={16} className="banner__icon" />
                <div className="banner__body">
                  <div className="banner__title">Worth knowing</div>
                  <ul>
                    {plan.warnings
                      .filter((w) => !w.startsWith("Simulated"))
                      .map((warning) => (
                        <li key={warning}>{warning}</li>
                      ))}
                  </ul>
                </div>
              </div>
            )}

            {plan && <RecommendationPanel plan={plan} />}

            {plan && (
              <button
                type="button"
                className="btn btn--block"
                onClick={async () => {
                  try {
                    await navigator.clipboard.writeText(
                      buildShareUrl(form, plan.departure),
                    );
                    setCopied(true);
                    window.setTimeout(() => setCopied(false), 2000);
                  } catch {
                    // Clipboard access can be denied; the URL bar already holds
                    // the same link, so there is nothing to recover from.
                    setCopied(false);
                  }
                }}
                title="Copy a link that reproduces this exact plan"
              >
                {copied ? "Link copied" : "Copy shareable link"}
              </button>
            )}

            {plan && (
              <section>
                <div className="section__label">
                  <span>Route options</span>
                  <span style={{ textTransform: "none", letterSpacing: 0 }}>
                    {plan.routes.length} found
                  </span>
                </div>
                <div className="routes">
                  {plan.routes.map((route) => (
                    <RouteCard
                      key={route.index}
                      route={route}
                      departureIso={plan.departure}
                      selected={route.index === selectedRouteIndex}
                      onSelect={() => {
                        setSelectedRouteIndex(route.index);
                        setActiveCheckpoint(null);
                        // On a phone the panel covers the map it just
                        // changed, so get out of the way.
                        if (window.matchMedia("(max-width: 56rem)").matches) {
                          setPanelOpen(false);
                        }
                      }}
                    />
                  ))}
                </div>
              </section>
            )}
          </div>
        </aside>

        <main className="app__main">
          <MapView
            plan={plan}
            selectedRouteIndex={selectedRouteIndex}
            hourIndex={hourIndex}
            layers={layers}
            theme={theme}
            activeCheckpoint={activeCheckpoint}
            onSelectRoute={(index) => {
              setSelectedRouteIndex(index);
              setActiveCheckpoint(null);
            }}
            onSelectCheckpoint={setActiveCheckpoint}
          />

          {plan && <Legend />}
          {plan && (
            <LayerToggles
              layers={layers}
              onChange={(patch) => setLayers((current) => ({ ...current, ...patch }))}
              heatmapAvailable={Boolean(plan.heatmap)}
            />
          )}

          {plan?.heatmap && (
            <TimeSlider
              hours={plan.heatmap.hours}
              index={hourIndex}
              onIndexChange={(index) => {
                setHourIndex(index);
                setPlaying(false);
              }}
              playing={playing}
              onTogglePlay={() => setPlaying((p) => !p)}
              riskBand={riskBand}
              truck={truck}
            />
          )}

          {plan && (
            <CheckpointDrawer
              route={selectedRoute}
              open={drawerOpen}
              onToggle={() => setDrawerOpen((open) => !open)}
              activeCheckpoint={activeCheckpoint}
              onSelectCheckpoint={setActiveCheckpoint}
            />
          )}

          {!plan && !loading && (
            <div className="placeholder">
              <div className="placeholder__card">
                <RouteIcon size={30} className="placeholder__icon" />
                <h2 className="placeholder__title">
                  {serverState === "waking"
                    ? "Waking up the server…"
                    : serverState === "unreachable"
                      ? "Cannot reach the server"
                      : "Plan a trip to begin"}
                </h2>
                <p className="placeholder__text">
                  {serverState === "waking" ? (
                    <>
                      This demo runs on a free hosting tier that sleeps when idle. The first
                      request takes up to a minute while it starts; after that it is fast.
                    </>
                  ) : serverState === "unreachable" ? (
                    <>
                      The API did not respond. If you are running this locally, start the
                      Django server on port 8000.
                    </>
                  ) : (
                    <>
                      Enter an origin, a destination and your load weight. Three route options
                      are scored against the forecast at the time the truck actually reaches
                      each checkpoint.
                    </>
                  )}
                </p>
                {serverState !== "unreachable" && (
                  <div
                    style={{
                      display: "flex",
                      gap: "var(--s2)",
                      justifyContent: "center",
                      marginTop: "var(--s4)",
                      flexWrap: "wrap",
                    }}
                  >
                    <button type="button" className="btn btn--primary" onClick={runDemo}>
                      <FlaskIcon size={15} />
                      Run the winter-storm demo
                    </button>
                  </div>
                )}
                {serverState === "waking" && (
                  <div style={{ display: "grid", placeItems: "center", marginTop: "var(--s4)" }}>
                    <span className="spinner spinner--lg" />
                  </div>
                )}
              </div>
            </div>
          )}

          {loading && !plan && (
            <div className="placeholder">
              <div className="placeholder__card">
                <div style={{ display: "grid", placeItems: "center", gap: "var(--s3)" }}>
                  <span className="spinner spinner--lg" />
                  <h2 className="placeholder__title" style={{ margin: 0 }}>
                    Building your routes
                  </h2>
                  <p className="placeholder__text">
                    Geocoding, fetching three route options, then sampling the forecast at
                    every checkpoint&rsquo;s arrival time.
                  </p>
                </div>
              </div>
            </div>
          )}
        </main>
      </div>
    </div>
  );
}
