# Weather-Aware Truck Routing

Plan the safest route for a loaded truck. The app generates three route
options, samples the forecast at **the time the truck will actually arrive at
each checkpoint**, scores every checkpoint against the wind / rain / snow
thresholds and the load rules, and recommends a route — explaining what the
recommendation costs and what it avoids.

![Three scored routes with a simulated winter storm](docs/screenshots/01-overview-dark.png)

- **Live app:** _add the deployed URL here_
- **Walkthrough:** _add the Loom link here_
- **Stack:** Django 5 + DRF, React 18 + TypeScript + MapLibre GL, no API keys required

---

## Contents

- [What it does](#what-it-does)
- [Running it locally](#running-it-locally)
- [How the risk rules are implemented](#how-the-risk-rules-are-implemented)
- [How routes are ranked](#how-routes-are-ranked)
- [Architecture](#architecture)
- [API](#api)
- [Tests](#tests)
- [Deployment](#deployment)
- [Decisions and trade-offs](#decisions-and-trade-offs)

---

## What it does

Enter an origin, a destination, a departure time and a load weight. The app:

1. Geocodes both endpoints.
2. Fetches **three meaningfully different** driving routes.
3. Places a checkpoint every 10, 25 or 50 miles along each route, carrying an
   interpolated ETA.
4. Fetches the hourly forecast for every checkpoint on every route **in one
   batched request**, and picks the hour matching each checkpoint's ETA.
5. Classifies each checkpoint, applies the load rules, and aggregates to a
   route-level risk profile.
6. Ranks the routes and explains the winner.

### The checkpoint table

Every checkpoint, with its arrival time, the three readings, and the reason its
level was assigned. The map answers *where* conditions are bad; this answers
*why*, and *exactly when*.

![Checkpoint table showing risk escalating with snowfall rate](docs/screenshots/02-checkpoints.png)

### The heatmap and the time scrubber

The heatmap covers the whole trip **corridor**, not just the route line — a
storm sitting 40 miles north of the highway is what will be on top of the truck
in three hours. All 48 hourly frames are sent with the plan and swapped
client-side, so the slider scrubs at pointer speed and never waits on a
request. Pressing play animates the system moving across the corridor, and a
truck marker shows where the truck would be at that hour.

The coloured band behind the slider is the risk the **selected route** meets in
each hour, so the control shows when the trip is exposed instead of making you
scrub blindly.

### Works on a phone

The layout is not a desktop page that merely survives a narrow viewport. Below
56rem the two-pane layout would starve both panes, so the map takes the whole
screen and the trip panel becomes a slide-over — the map is the reason the app
exists, and squeezing it into half a phone screen to keep a form permanently
visible would be the wrong trade. Choosing a route closes the panel, because
it is covering the thing it just changed.

The checkpoint table cannot fit nine columns in 390px, and dropping columns
would discard the readings a driver is scanning for. Instead each row stops
being a table row and becomes a self-labelled card, so nothing is lost.

![Phone: full-screen map](docs/screenshots/04-phone-map.png) ![Phone: slide-over trip panel](docs/screenshots/05-phone-panel.png)

Verified at 390×844, 834×1112 and 1680×950 by a scripted browser pass that
asserts no horizontal overflow, that controls stay on screen, and that the
panel opens and closes.

### Light and dark

Follows the operating system by default; the toggle overrides it.

![Light theme, high wind scenario](docs/screenshots/03-light-theme.png)

### A note on the palette

The chrome is deliberately near-neutral graphite with a single cyan accent.
Risk colour is the one thing in this app that must never be misread, so
everything that is *not* risk — surfaces, borders, text, controls — stays grey,
leaving the green-to-magenta ramp as the only saturated thing on screen. A
blue-tinted surface, the usual dashboard default, competes with the route lines
and dulls the ramp.

Route lines are constrained from three directions: they must avoid the risk
ramp, or an orange route reads as a High-risk warning; avoid the cyan accent,
or a route looks like a control; and stay legible on both the near-black and
the near-white basemap. Mid-tone blue, purple and teal satisfy all three.

### Simulated weather

Real forecasts are usually calm. On a quiet week every route scores Low, the
recommendation is trivially the fastest route, and most of the risk engine
never runs outside unit tests — so there is nothing to demonstrate and the
integration path is never exercised with interesting data.

The **Simulated weather** selector overlays a moving storm on top of the real
forecast: a centre that travels with time, so different departure times meet it
at different points along the route. Values are combined with `max()`, so a
scenario can raise conditions but never soften genuinely bad real weather.

Simulated plans are flagged prominently in the UI and carry a flag in the API
response. Synthetic conditions must never be mistakable for a real forecast.

| Scenario | What it demonstrates |
|---|---|
| `winter_storm` | Snowfall rate driving High → No Travel, combined with wind |
| `high_wind` | The load rules, which only bite between 35 and 54 mph |
| `heavy_rain` | A narrow band, so routes 100 miles apart score very differently |
| `mixed` | Worst-of-three and load escalation interacting |

### Shareable links

The URL always reproduces what is on screen, so a planned trip can be sent as a
link rather than a screenshot:

```
/?from=Chicago,%20IL&to=Denver,%20CO&at=2026-12-05T09:00:00Z&load=45000&every=25&sim=winter_storm&auto=1
```

---

## Running it locally

Requires Python 3.12+ and Node 20+. **No API keys are needed** — every external
service has a working keyless default.

### Backend

```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate
pip install -r requirements.txt
python manage.py runserver 8000
```

There is no database and no migrations to run — the service is stateless.

### Frontend

```bash
cd frontend
npm install
npm run dev          # http://localhost:5173, proxies /api to port 8000
```

### Single-origin build

```bash
cd frontend && npm run build     # emits frontend/dist
cd ../backend && python manage.py runserver 8000
```

Django then serves the built bundle and the API from one origin at
<http://localhost:8000>, which is exactly how it runs in production.

### Optional configuration

Copy `.env.example` to `.env`. The one setting worth adding is a free
OpenRouteService key:

```ini
ORS_API_KEY=your-free-key   # openrouteservice.org/dev — instant, 2000 req/day
```

With a key, routing switches to ORS's **`driving-hgv`** profile, which routes
for heavy goods vehicles and respects truck weight and height restrictions.
Without one, the app uses the keyless public OSRM server with a car profile.

---

## How the risk rules are implemented

All of this lives in [`backend/routing/services/risk.py`](backend/routing/services/risk.py),
which has no I/O, no Django and no HTTP, so every threshold is directly
unit-testable.

### The thresholds, and the ambiguities in them

| Condition | Low | Moderate | High | Severe | No Travel |
|---|---|---|---|---|---|
| Wind | <25 mph | 25–34 | 35–44 | 45–54 | ≥55 mph |
| Rain | <0.10 in/hr | 0.10–0.25 | 0.25–0.50 | 0.50–1.00 | >1.00 |
| Snow | <0.5 in/hr | 0.5–1.0 | 1.0–2.0 | 2.0–3.0 | >3.0 |

The printed table **overlaps at every boundary** — 0.25 in/hr of rain appears
in both the Moderate and the High column — and it mixes inclusive and exclusive
comparisons at the top end (wind is `≥55`, but rain is `>1.00`). Those are not
hypothetical edge cases; they decide whether a reading is called dangerous.

The resolution, applied consistently and pinned by tests:

- **Lower bound inclusive, upper bound exclusive.** So 0.25 in/hr of rain is
  **High**, and 35 mph of wind is **High**.
- **Except the top cutoffs, which follow the spec's own operators.** Wind of
  exactly 55 mph is No Travel (`≥55`). Rain of exactly 1.00 in/hr is Severe,
  not No Travel (`>1.00`). Snow of exactly 3.0 in/hr is Severe (`>3.0`).

Rather than bury this in nested conditionals, each band carries an explicit
`upper_inclusive` flag, so every ambiguous edge is visible in one table.

### Combining the three conditions

A checkpoint's weather level is the **worst** of wind, rain and snow — not an
average. 50 mph of wind is dangerous whether or not it is also dry.

### Load rules

Applied on top as one-way escalations that can raise a level but never lower
it:

| Rule | Effect |
|---|---|
| Wind ≥ 55 mph | No Travel, for any load |
| Wind 45–54 mph **and** load > 30,000 lb | No Travel |
| Wind 35–44 mph **and** load > 40,000 lb | Severe |

The pound thresholds are strictly greater-than: a load of exactly 30,000 lb in
a 45 mph wind stays Severe, and exactly 40,000 lb in a 35 mph wind stays High.
Both boundaries are tested.

### Why the ETA matters so much

Weather is sampled at the hour the truck **arrives**, which means the ETA at
each checkpoint has to be right. Routing providers report timing per road
segment, and that detail is carried all the way through
[`geometry.py`](backend/routing/services/geometry.py) rather than collapsed
into an average speed.

A trip that crawls 40 miles through a city and then runs 400 at highway speed
cannot be sampled by dividing total time by total distance. A regression test
pins the difference: with two slow segments followed by two fast ones, the
halfway-by-distance checkpoint sits at 86% of elapsed time — a constant-speed
model would place it nearly an hour early and read the wrong hour out of the
forecast.

OSRM reports per-coordinate annotations and OpenRouteService reports per-step
totals, so each provider adapts into one shared `RoutePath` type and everything
downstream is identical.

---

## How routes are ranked

The spec's preference order, implemented in
[`recommendation.py`](backend/routing/services/recommendation.py) as a **strict
lexicographic comparison** rather than a weighted score:

1. Fewest **Severe** miles
2. Fewest **High** miles
3. Lowest **average risk**
4. Shortest **travel time**

The distinction matters. A weighted blend would let a large time saving buy off
some Severe mileage, which is backwards for a safety tool. Criterion 2 is only
consulted when criterion 1 ties.

### Where No Travel sits

The spec's list does not say. **No Travel mileage is placed ahead of Severe**,
and the reasoning is in the code: a route carrying a No Travel segment cannot
lawfully be driven as planned, so comparing its Severe mileage first would be
incoherent. Such routes are still returned and still ranked — the driver should
be able to see them and try a different departure time — but they can never be
recommended over a drivable route.

### Turning point samples into miles

Risk is measured at points, but the ranking is in miles. Each checkpoint owns
the stretch of road from itself to the next one, so three Severe checkpoints at
25-mile spacing is 75 Severe miles. Those spans sum exactly to the route
length — no mile double-counted, none unattributed — which is asserted across
four different spacings.

**Average risk is weighted by distance, not by checkpoint count.** Otherwise
the same storm would score differently at 10-mile and 50-mile spacing, and the
recommendation would depend on a UI setting rather than on the weather.

### Explaining the choice

Every recommendation names the time it costs and the specific mileage of bad
conditions it avoids:

> **Route 3 is recommended: no Severe conditions anywhere along its 1,270 mi.**
> - Costs 5h 46m more than the fastest route (Route 1) but avoids 100 mi of No
>   Travel conditions, 75 mi of Severe conditions and 25 mi of High conditions.
> - Average risk 0.22 of 4.00, worst checkpoint High.

A tool that colours a route green without saying why cannot be trusted, and
cannot be sensibly overridden.

---

## Architecture

```
backend/
  config/settings.py          Stateless config; no DATABASES, no migrations
  routing/
    views.py                  Thin HTTP layer: validate → delegate → serialise
    serializers.py            Request validation, messages written as advice
    exceptions.py             One JSON error envelope with stable codes
    spa.py                    Serves the React shell; 404s missing assets
    services/
      risk.py                 Thresholds and load rules (pure, no I/O)
      geometry.py             Distance, checkpoint sampling, ETA interpolation
      recommendation.py       Aggregation and the lexicographic ranking
      planner.py              Orchestration
      routing_api.py          OSRM / OpenRouteService + detour synthesis
      weather.py              Batched Open-Meteo client
      geocoding.py            Nominatim
      simulation.py           Injectable synthetic storms
      http_client.py          Timeouts, retries, caching, rate limiting
frontend/src/
  lib/                        API client, risk palette, formatting, geometry
  components/                 Form, route cards, map, slider, checkpoint table
```

### Third-party services

| Concern | Service | Key? | Notes |
|---|---|---|---|
| Weather | Open-Meteo | No | Many coordinates per request |
| Routing | OSRM (public) | No | Default |
| Routing | OpenRouteService | Free | Optional; `driving-hgv` truck profile |
| Geocoding | Nominatim | No | Rate limited to 1 req/s, cached 24h |
| Basemap | Esri Canvas | No | Desaturated, so risk colours dominate |

### Three problems worth calling out

**Providers do not reliably return three alternatives.** Asking the public OSRM
server for three Chicago → Denver routes returns two, because there are not
three competitively fast corridors and OSRM declines to offer one it considers
unreasonable. Since the brief requires three, additional candidates are
synthesised by routing through a via-point offset perpendicular to the direct
line — a real, drivable road route that deliberately bows north or south, which
is exactly the option a driver wants when a storm sits on the direct corridor.
Candidates are fingerprinted on a ~1 km grid and rejected when they overlap an
existing route too heavily, because two routes differing only by which side of
an interchange they take are not two options. If strict filtering still leaves
fewer than three, the most distinct rejected candidates fill the remaining
slots under a relaxed threshold.

**A plan could have been 300 sequential forecast requests.** Three routes at
10-mile spacing over 1,000 miles is ~300 checkpoints. Open-Meteo accepts many
coordinates per call, so all three routes' checkpoints *and* the heatmap
corridor are resolved in one batched fetch — measured at ~1.5s for 101
locations. A three-route plan therefore costs roughly the same wall-clock time
as a one-route plan. Points are also deduplicated at ~1 km, far below the
models' ~11 km resolution, which collapses the shared leading miles of
overlapping routes into a single lookup.

**Rain and snow must be read separately.** Open-Meteo's `precipitation` field
includes the liquid-water equivalent of melted snow. Using it would score a
snowstorm against the rain thresholds *and* the snow thresholds, double-
penalising the route. The client requests `rain` and `snowfall` as distinct
fields, in mph and inches, so no unit conversion sits between the provider and
the thresholds.

---

## API

### `POST /api/plan/`

```json
{
  "origin": "Chicago, IL",
  "destination": "Denver, CO",
  "departure": "2026-12-05T09:00:00Z",
  "load_lb": 45000,
  "interval_miles": 25,
  "simulate": "winter_storm",
  "include_heatmap": true
}
```

Returns the origin and destination, the ranked `routes` (each with geometry,
checkpoints, and a risk profile), the `recommendation` with its reasoning, the
48-hour `heatmap` cube, any `warnings`, and a `simulation` flag.

### `GET /api/scenarios/`

The simulated weather scenarios the planner accepts.

### `GET /api/health/`

Liveness plus configuration. The frontend polls this on load to tell a
cold-starting free-tier server apart from a broken app.

### Errors

Every failure uses one envelope with a stable, machine-readable code:

```json
{"error": {"code": "geocoding_failed", "message": "No location found for 'Xyz'.", "detail": {}}}
```

| Code | Status | Meaning |
|---|---|---|
| `invalid_request` | 400 | Validation failed; `detail` is keyed by field |
| `geocoding_failed` | 422 | Location not found — the user can fix this |
| `routing_failed` | 422 | No drivable route exists |
| `forecast_horizon_exceeded` | 422 | Departure beyond the forecast |
| `upstream_unavailable` | 503 | A third-party API timed out or rate-limited — retryable |

The split matters: the client needs to distinguish "fix your input" from "try
again in a moment" without matching on message text.

---

## Tests

```bash
cd backend && python -m pytest        # 188 tests
cd frontend && npm run typecheck      # strict TypeScript, no errors
```

The UI is additionally exercised by a scripted browser pass over the DevTools
Protocol — 29 interaction checks (planning, route selection, the checkpoint
table, scrubbing, playback, layer toggles, theming, error handling, re-planning
and share URLs) and 31 responsive checks across three viewports. It caught
three real bugs that no unit test would have: a MapLibre paint expression that
silently dropped the entire route-line layer, a map-readiness race that left a
correct sidebar beside an empty map, and a CSS cascade ordering mistake that
blanked the layer-toggle labels on mobile.

The suite concentrates on the parts where a silent error would be dangerous
rather than merely annoying:

- **Thresholds** — both sides of all 15 boundaries, the three load rules at
  their exact pound limits, monotonicity across each column, and negative/NaN
  readings from a misbehaving provider.
- **ETA interpolation** — that per-segment timing is honoured, and that
  checkpoint spans sum exactly to the route length.
- **Ranking** — each criterion in isolation, and explicitly that the ordering
  is lexicographic: a route 8 hours faster still loses if it carries Severe
  miles.
- **Provider adaptation** — that a truncated annotation array degrades to a
  documented fallback instead of silently corrupting every ETA.
- **HTTP contract** — status codes, the error envelope, and that a rate limit
  surfaces as retryable while a bad address does not.

Third-party calls are faked at the network boundary (`tests/fakes.py`), so the
real orchestration, risk engine and ranking all execute under test.

---

## Deployment

A multi-stage `Dockerfile` builds the React bundle with Node, then copies only
`dist/` into a slim Python image. WhiteNoise serves it at the site root, so the
SPA and the API share one origin and there is no CORS configuration in
production.

```bash
docker build -t weather-truck-routing .
docker run -p 8000:8000 weather-truck-routing
```

`render.yaml` is a Render blueprint for the same image. The service deploys
green with **no secrets configured**, because every external dependency has a
keyless default.

One worker with several threads, rather than several workers: the in-process
cache for geocoding, routes and forecasts is then shared across all requests
instead of duplicated per worker, which matters on a 512 MB free tier. The work
is entirely I/O bound on third-party APIs, so threads are the right concurrency
model.

**Note on the free tier:** the instance sleeps when idle, so the first request
after a pause takes up to a minute. The UI detects this and says the server is
waking up rather than appearing broken.

---

## Decisions and trade-offs

**No database.** Nothing is persisted, so `DATABASES` is empty and there are no
migrations to run at deploy time. Trip history would be the one change that
needs it.

**Staying inside the weather provider's quota.** Open-Meteo bills by
*locations x variables x days*, not by request count, so every variable asked
for is paid for at every checkpoint of every route. A 1,000-mile trip at
10-mile spacing is ~340 checkpoints plus the corridor grid, which adds up fast
— during development it exhausted the hourly allowance and the API started
answering `429`. Three changes brought a plan's cost down substantially: the
request now asks for exactly the five variables the app uses (`precipitation`
was being fetched and never even parsed), forecast points are snapped to a
~5.5 km grid well inside the models' own ~11 km resolution, and the heatmap
corridor is capped at 160 points because it is smoothed context while every
checkpoint is a scored decision.

A quota breach is also no longer retried. urllib3 honours `Retry-After` by
sleeping *inside* the request, and a free tier answers with minutes — one real
plan blocked for 134 seconds before failing anyway. Rate limits now fail fast
and the message carries the actual retry window, which matters more to a
waiting user than a generic "try again later".

**In-process caching, not Redis.** Caching here is load-bearing rather than an
optimisation — Nominatim permits about one request a second and the public OSRM
server is rate limited. `LocMemCache` is sufficient for a single instance; a
multi-instance deployment would want Redis, and `CACHES` is the only place that
would change.

**Static city suggestions rather than autocomplete.** Nominatim's usage policy
prohibits autocomplete queries, and firing a request per keystroke at a free
community service would be both rude and unreliable. A datalist gives most of
the convenience with no API calls, and the fields still accept free text.

**Checkpoint spacing widens on very long trips.** A 2,000-mile trip at 10-mile
spacing would need 200 forecast points and 200 map markers per route. Rather
than refuse or silently truncate, the spacing widens just enough to fit the
budget and the UI says so explicitly.

**`rollup` is overridden to `@rollup/wasm-node`** in `frontend/package.json`.
Rollup's default distribution loads a native `.node` binary, which Windows
Application Control blocks outright on some machines. The WASM build is
functionally identical and works everywhere; it is simply a little slower. The
override is committed rather than kept as a local workaround so the build is
not broken for anyone on a locked-down machine.

### What I would do next

- **Per-leg departure shifting.** The data already supports answering "leave
  three hours later and the storm has passed" — the heatmap slider shows it —
  but the app does not yet search departure times for you.
- **Road-surface and temperature rules.** Freezing rain at 31°F is far more
  dangerous than the same rate at 40°F, and the forecast already carries
  temperature.
- **Elevation-aware risk.** Mountain passes amplify both wind and snow; the
  routing providers expose elevation profiles.
- **Shared cache.** Redis, to make the rate-limit protection correct across
  more than one instance.
