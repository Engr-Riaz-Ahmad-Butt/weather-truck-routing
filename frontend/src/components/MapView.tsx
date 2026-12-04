import { useEffect, useMemo, useRef, useState } from "react";
import maplibregl, { type LngLatBoundsLike, type Map as MapLibreMap } from "maplibre-gl";

import { MAP_RISK_COLOR_EXPRESSION, riskStyle } from "../lib/risk";
import { arrivalIso, routeColor, truckPositionAt } from "../lib/routes";
import {
  formatClock,
  formatDayClock,
  formatDuration,
  formatMiles,
  formatRate,
  formatWind,
} from "../lib/format";
import type { LayerState } from "./LayerToggles";
import { RISK_ORDER_ASCENDING, riskStyle as riskStyleFor } from "../lib/risk";
import type { Checkpoint, Route, TripPlan } from "../lib/types";

interface Props {
  plan: TripPlan | null;
  selectedRouteIndex: number;
  hourIndex: number;
  layers: LayerState;
  theme: "dark" | "light";
  activeCheckpoint: number | null;
  onSelectRoute: (index: number) => void;
  onSelectCheckpoint: (index: number | null) => void;
}

/**
 * Basemap tiles.
 *
 * Esri's Canvas tiles are served without an API key and are deliberately
 * low-contrast and desaturated -- which is what a data map needs, since the
 * risk colours have to be the brightest thing on screen. (CARTO's equivalent
 * basemaps now stamp "API KEY REQUIRED" across every tile for unauthenticated
 * use, so they are not an option.)
 *
 * Base and labels are separate layers so place names can be drawn *under* the
 * routes and checkpoints: a city label must never sit on top of a Severe
 * checkpoint and hide it.
 */
const ESRI = "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas";

const BASEMAP: Record<"dark" | "light", { base: string[]; labels: string[] }> = {
  dark: {
    base: [`${ESRI}/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}`],
    labels: [`${ESRI}/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}`],
  },
  light: {
    base: [`${ESRI}/World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}`],
    labels: [`${ESRI}/World_Light_Gray_Reference/MapServer/tile/{z}/{y}/{x}`],
  },
};

const BASEMAP_ATTRIBUTION =
  'Tiles &copy; <a href="https://www.esri.com/">Esri</a> &mdash; Esri, HERE, Garmin, &copy; ' +
  '<a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';

const EMPTY = { type: "FeatureCollection" as const, features: [] };

const SOURCES = {
  heat: "heat-src",
  routes: "routes-src",
  checkpoints: "checkpoints-src",
} as const;

export default function MapView({
  plan,
  selectedRouteIndex,
  hourIndex,
  layers,
  theme,
  activeCheckpoint,
  onSelectRoute,
  onSelectCheckpoint,
}: Props) {
  const container = useRef<HTMLDivElement>(null);
  const map = useRef<MapLibreMap | null>(null);
  /**
   * Map readiness is state, not a ref, and that is load-bearing.
   *
   * A cached plan can resolve in well under a second -- faster than MapLibre
   * fires its `load` event. With a ref, every data effect would run once,
   * find the map not ready, return, and never run again, because a ref
   * mutation does not re-render. The result is a correct plan in the sidebar
   * and a completely empty map. Keeping it in state re-runs the effects the
   * moment the map is usable.
   */
  const [mapReady, setMapReady] = useState(false);
  const popup = useRef<maplibregl.Popup | null>(null);
  const markers = useRef<maplibregl.Marker[]>([]);
  const truckMarker = useRef<maplibregl.Marker | null>(null);
  /** Guards fitBounds so it runs once per plan, not on every re-render. */
  const fittedFor = useRef<string | null>(null);

  const selectedRoute = plan?.routes[selectedRouteIndex];

  /* --- Map creation ----------------------------------------------------- */

  useEffect(() => {
    if (!container.current || map.current) return;

    const instance = new maplibregl.Map({
      container: container.current,
      // A minimal hand-written raster style: no API key, no glyph endpoint, and
      // one source to swap when the theme changes.
      style: {
        version: 8,
        sources: {
          basemap: {
            type: "raster",
            tiles: BASEMAP[theme].base,
            tileSize: 256,
            maxzoom: 16,
            attribution: BASEMAP_ATTRIBUTION,
          },
          "basemap-labels": {
            type: "raster",
            tiles: BASEMAP[theme].labels,
            tileSize: 256,
            maxzoom: 16,
          },
        },
        layers: [
          { id: "basemap", type: "raster", source: "basemap" },
          {
            id: "basemap-labels",
            type: "raster",
            source: "basemap-labels",
            paint: { "raster-opacity": 0.85 },
          },
        ],
      },
      center: [-98.5, 39.5],
      zoom: 3.4,
      attributionControl: { compact: true },
      // Pitch and rotation add nothing to reading a risk map and make the
      // corridor harder to compare, so they stay off.
      pitchWithRotate: false,
      dragRotate: false,
      touchZoomRotate: true,
    });

    instance.addControl(new maplibregl.NavigationControl({ showCompass: false }), "bottom-right");
    instance.addControl(new maplibregl.ScaleControl({ unit: "imperial" }), "bottom-right");

    instance.on("load", () => {
      addLayers(instance);
      setMapReady(true);
    });

    map.current = instance;

    return () => {
      popup.current?.remove();
      markers.current.forEach((m) => m.remove());
      truckMarker.current?.remove();
      instance.remove();
      map.current = null;
      setMapReady(false);
    };
    // Theme is read once at creation; later changes are handled below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /* --- Theme swap ------------------------------------------------------- */

  useEffect(() => {
    const instance = map.current;
    if (!instance || !mapReady) return;
    (instance.getSource("basemap") as maplibregl.RasterTileSource | undefined)?.setTiles(
      BASEMAP[theme].base,
    );
    (instance.getSource("basemap-labels") as maplibregl.RasterTileSource | undefined)?.setTiles(
      BASEMAP[theme].labels,
    );
  }, [theme, mapReady]);

  /* --- Route and checkpoint geometry ----------------------------------- */

  const routeFeatures = useMemo(() => {
    if (!plan) return EMPTY;
    return {
      type: "FeatureCollection" as const,
      features: plan.routes.map((route) => ({
        type: "Feature" as const,
        id: route.index,
        properties: {
          index: route.index,
          color: routeColor(route.index),
          selected: route.index === selectedRouteIndex,
          recommended: route.recommended,
        },
        geometry: { type: "LineString" as const, coordinates: route.geometry },
      })),
    };
  }, [plan, selectedRouteIndex]);

  const checkpointFeatures = useMemo(() => {
    if (!plan) return EMPTY;
    return {
      type: "FeatureCollection" as const,
      features: plan.routes.flatMap((route) =>
        route.checkpoints.map((checkpoint) => ({
          type: "Feature" as const,
          properties: {
            routeIndex: route.index,
            index: checkpoint.index,
            risk: checkpoint.risk_score,
            selected: route.index === selectedRouteIndex,
            active: route.index === selectedRouteIndex && checkpoint.index === activeCheckpoint,
          },
          geometry: {
            type: "Point" as const,
            coordinates: [checkpoint.longitude, checkpoint.latitude],
          },
        })),
      ),
    };
  }, [plan, selectedRouteIndex, activeCheckpoint]);

  useEffect(() => {
    const instance = map.current;
    if (!instance || !mapReady) return;
    (instance.getSource(SOURCES.routes) as maplibregl.GeoJSONSource | undefined)?.setData(
      routeFeatures,
    );
    (instance.getSource(SOURCES.checkpoints) as maplibregl.GeoJSONSource | undefined)?.setData(
      checkpointFeatures,
    );
  }, [routeFeatures, checkpointFeatures, mapReady]);

  /* --- Heatmap frame ---------------------------------------------------- */

  useEffect(() => {
    const instance = map.current;
    if (!instance || !mapReady) return;
    const source = instance.getSource(SOURCES.heat) as maplibregl.GeoJSONSource | undefined;
    if (!source) return;

    const heatmap = plan?.heatmap;
    if (!heatmap) {
      source.setData(EMPTY);
      return;
    }

    const hour = Math.max(0, Math.min(heatmap.hours.length - 1, hourIndex));
    // Only the one hour's slice is turned into features. Every frame is already
    // in memory, so switching frames is a cheap array walk rather than a fetch
    // -- which is what lets the slider scrub at pointer speed.
    source.setData({
      type: "FeatureCollection",
      features: heatmap.points.map((point, pointIndex) => ({
        type: "Feature" as const,
        properties: {
          risk: heatmap.levels[pointIndex]?.[hour] ?? 0,
          wind: heatmap.wind_mph[pointIndex]?.[hour] ?? 0,
          rain: heatmap.rain_in_per_hr[pointIndex]?.[hour] ?? 0,
          snow: heatmap.snow_in_per_hr[pointIndex]?.[hour] ?? 0,
        },
        geometry: { type: "Point" as const, coordinates: point },
      })),
    });
  }, [plan, hourIndex, mapReady]);

  /* --- Layer visibility ------------------------------------------------- */

  useEffect(() => {
    const instance = map.current;
    if (!instance || !mapReady) return;
    const set = (id: string, visible: boolean) => {
      if (instance.getLayer(id)) {
        instance.setLayoutProperty(id, "visibility", visible ? "visible" : "none");
      }
    };
    set("heat", layers.heatmap);
    set("route-casing", layers.routes);
    set("route-line", layers.routes);
    set("checkpoint-dot", layers.checkpoints);
    set("checkpoint-active", layers.checkpoints);
  }, [layers, mapReady]);

  /* --- Endpoint markers and framing ------------------------------------ */

  useEffect(() => {
    const instance = map.current;
    if (!instance || !mapReady) return;

    markers.current.forEach((marker) => marker.remove());
    markers.current = [];
    if (!plan) return;

    const makeMarker = (
      kind: "origin" | "destination",
      letter: string,
      name: string,
      coord: [number, number],
    ) => {
      const element = document.createElement("div");
      element.className = `marker marker--${kind}`;
      element.innerHTML =
        `<span class="marker__badge">${letter}</span>` +
        `<span class="marker__name"></span>`;
      // textContent, never innerHTML, for the geocoded place name: it is
      // third-party data and must not be able to inject markup.
      element.querySelector(".marker__name")!.textContent = name;
      return new maplibregl.Marker({ element, anchor: "left", offset: [8, 0] })
        .setLngLat(coord)
        .addTo(instance);
    };

    markers.current.push(
      makeMarker("origin", "A", plan.origin.name.split(",")[0] ?? plan.origin.query, [
        plan.origin.longitude,
        plan.origin.latitude,
      ]),
      makeMarker(
        "destination",
        "B",
        plan.destination.name.split(",")[0] ?? plan.destination.query,
        [plan.destination.longitude, plan.destination.latitude],
      ),
    );

    // Frame the whole option set once per plan.
    if (fittedFor.current !== plan.generated_at) {
      const coords = plan.routes.flatMap((route) => route.geometry);
      if (coords.length > 1) {
        const lons = coords.map((c) => c[0]);
        const lats = coords.map((c) => c[1]);
        const bounds: LngLatBoundsLike = [
          [Math.min(...lons), Math.min(...lats)],
          [Math.max(...lons), Math.max(...lats)],
        ];
        // Leave room for the floating panels rather than hiding the route
        // beneath them -- but scale the inset to the viewport, because on a
        // phone a 240px right padding is most of the canvas and MapLibre
        // would have nothing left to fit the route into.
        const narrow = instance.getContainer().clientWidth < 900;
        instance.fitBounds(bounds, {
          padding: narrow
            ? { top: 70, right: 30, bottom: 120, left: 30 }
            : { top: 90, right: 240, bottom: 150, left: 190 },
          duration: 900,
        });
      }
      fittedFor.current = plan.generated_at;
    }
  }, [plan, mapReady]);

  /* --- Truck position at the selected hour ----------------------------- */

  useEffect(() => {
    const instance = map.current;
    if (!instance || !mapReady) return;

    const heatmap = plan?.heatmap;
    if (!plan || !selectedRoute || !heatmap) {
      truckMarker.current?.remove();
      truckMarker.current = null;
      return;
    }

    const hourIso = heatmap.hours[Math.min(hourIndex, heatmap.hours.length - 1)];
    if (!hourIso) return;
    const elapsed = (new Date(hourIso).getTime() - new Date(plan.departure).getTime()) / 1000;
    const position = truckPositionAt(selectedRoute, elapsed);

    if (!position) {
      truckMarker.current?.remove();
      truckMarker.current = null;
      return;
    }

    if (!truckMarker.current) {
      const element = document.createElement("div");
      element.className = "marker-truck";
      element.innerHTML =
        '<span class="marker-truck__ring"></span>' +
        '<span class="marker-truck__body">' +
        '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
        'stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">' +
        '<path d="M2 17V7a1 1 0 0 1 1-1h10v11"/><path d="M13 9h4.3a1 1 0 0 1 .8.4L21 13v4h-2"/>' +
        '<circle cx="7" cy="17.5" r="1.9"/><circle cx="16.5" cy="17.5" r="1.9"/></svg>' +
        "</span>";
      truckMarker.current = new maplibregl.Marker({ element }).setLngLat(position.coord).addTo(instance);
    } else {
      truckMarker.current.setLngLat(position.coord);
    }

    const element = truckMarker.current.getElement();
    element.style.setProperty("--truck-color", riskStyle(position.checkpoint.risk_level).color);
    element.title =
      `${formatMiles(position.distanceMiles)} in · ${position.checkpoint.risk_label}`;
  }, [plan, selectedRoute, hourIndex, mapReady]);

  /* --- Interaction ------------------------------------------------------ */

  useEffect(() => {
    const instance = map.current;
    if (!instance) return;

    const showCheckpointPopup = (checkpoint: Checkpoint) => {
      popup.current?.remove();
      const style = riskStyle(checkpoint.risk_level);
      const node = document.createElement("div");
      node.className = "popup";
      node.innerHTML = `
        <div class="popup__head" style="border-left:3px solid ${style.color}">
          <div class="popup__title">Mile ${Math.round(checkpoint.distance_miles)} · ${style.label}</div>
          <div class="popup__sub">Arrives ${formatClock(checkpoint.eta)}</div>
        </div>
        <div class="popup__body">
          <div class="popup__grid">
            <div class="popup__metric">
              <span class="popup__metric-value">${formatWind(checkpoint.weather.wind_mph)}</span>
              <span class="popup__metric-label">Wind</span>
            </div>
            <div class="popup__metric">
              <span class="popup__metric-value">${formatWind(checkpoint.weather.gust_mph)}</span>
              <span class="popup__metric-label">Gusts</span>
            </div>
            <div class="popup__metric">
              <span class="popup__metric-value">${Math.round(checkpoint.weather.temperature_f)}&deg;F</span>
              <span class="popup__metric-label">Temp</span>
            </div>
            <div class="popup__metric">
              <span class="popup__metric-value">${formatRate(checkpoint.weather.rain_in_per_hr)}</span>
              <span class="popup__metric-label">Rain in/hr</span>
            </div>
            <div class="popup__metric">
              <span class="popup__metric-value">${formatRate(checkpoint.weather.snow_in_per_hr)}</span>
              <span class="popup__metric-label">Snow in/hr</span>
            </div>
          </div>
          <div class="popup__reason"></div>
        </div>`;
      // Reason text comes from the API; set it as text so it cannot inject markup.
      node.querySelector(".popup__reason")!.textContent = checkpoint.risk_reasons.join(" ");

      popup.current = new maplibregl.Popup({
        closeButton: true,
        closeOnClick: true,
        maxWidth: "none",
        offset: 12,
      })
        .setLngLat([checkpoint.longitude, checkpoint.latitude])
        .setDOMContent(node)
        .addTo(instance);

      popup.current.on("close", () => onSelectCheckpoint(null));
    };

    const onCheckpointClick = (event: maplibregl.MapLayerMouseEvent) => {
      const feature = event.features?.[0];
      if (!feature || !plan) return;
      const routeIndex = Number(feature.properties?.routeIndex);
      const index = Number(feature.properties?.index);
      if (routeIndex !== selectedRouteIndex) onSelectRoute(routeIndex);
      const checkpoint = plan.routes[routeIndex]?.checkpoints[index];
      if (checkpoint) {
        onSelectCheckpoint(index);
        showCheckpointPopup(checkpoint);
      }
    };

    /**
     * Clicking a route line selects it and summarises it in place.
     *
     * The route cards carry the same numbers, but on a map the question is
     * "what is this line I am looking at?" -- and on a phone the cards are
     * behind a slide-over, so the map has to be able to answer for itself.
     */
    const showRoutePopup = (route: Route, at: maplibregl.LngLat) => {
      if (!plan) return;
      popup.current?.remove();
      const colour = routeColor(route.index);
      const worst = riskStyleFor(route.risk.worst_level);
      const node = document.createElement("div");
      node.className = "popup";

      const bands = RISK_ORDER_ASCENDING.filter(
        (slug) => (route.risk.miles_by_level[slug] ?? 0) > 0.05,
      );

      node.innerHTML = `
        <div class="popup__head" style="border-left:3px solid ${colour}">
          <div class="popup__title"></div>
          <div class="popup__sub"></div>
        </div>
        <div class="popup__body">
          <div class="popup__grid">
            <div class="popup__metric">
              <span class="popup__metric-value">${formatMiles(route.distance_miles)}</span>
              <span class="popup__metric-label">Distance</span>
            </div>
            <div class="popup__metric">
              <span class="popup__metric-value">${formatDuration(route.duration_seconds)}</span>
              <span class="popup__metric-label">Drive time</span>
            </div>
            <div class="popup__metric">
              <span class="popup__metric-value">${formatDayClock(arrivalIso(route, plan.departure))}</span>
              <span class="popup__metric-label">Arrives</span>
            </div>
          </div>
          <div class="risk-bar">
            ${bands
              .map(
                (slug) =>
                  `<div class="risk-bar__segment" style="width:${
                    ((route.risk.miles_by_level[slug] ?? 0) / (route.risk.total_miles || 1)) * 100
                  }%;background:${riskStyleFor(slug).color}"></div>`,
              )
              .join("")}
          </div>
          <div class="risk-bar__legend">
            ${bands
              .map(
                (slug) =>
                  `<span class="risk-bar__item"><span class="dot" style="background:${
                    riskStyleFor(slug).color
                  }"></span>${formatMiles(route.risk.miles_by_level[slug] ?? 0)}</span>`,
              )
              .join("")}
          </div>
          <div class="popup__reason"></div>
        </div>`;

      // Provider-supplied road names are set as text, never as markup.
      node.querySelector(".popup__title")!.textContent =
        `${route.name}${route.recommended ? " · Recommended" : ""}`;
      node.querySelector(".popup__sub")!.textContent =
        route.via_roads.length > 0 ? `via ${route.via_roads.join(" · ")}` : "Alternate corridor";
      node.querySelector(".popup__reason")!.textContent = route.risk.is_drivable
        ? `Worst checkpoint ${worst.label}. Average risk ${route.risk.average_risk.toFixed(2)} of 4.00.`
        : `Not drivable at this departure time: ${formatMiles(
            route.risk.miles_by_level.no_travel ?? 0,
          )} of No Travel conditions.`;

      popup.current = new maplibregl.Popup({
        closeButton: true,
        closeOnClick: true,
        maxWidth: "none",
        offset: 10,
      })
        .setLngLat(at)
        .setDOMContent(node)
        .addTo(instance);
    };

    const onRouteClick = (event: maplibregl.MapLayerMouseEvent) => {
      const feature = event.features?.[0];
      if (!feature || !plan) return;
      const index = Number(feature.properties?.index);
      onSelectRoute(index);
      const route = plan.routes[index];
      if (route) showRoutePopup(route, event.lngLat);
    };

    const enter = () => void (instance.getCanvas().style.cursor = "pointer");
    const leave = () => void (instance.getCanvas().style.cursor = "");

    instance.on("click", "checkpoint-dot", onCheckpointClick);
    instance.on("click", "route-line", onRouteClick);
    instance.on("mouseenter", "checkpoint-dot", enter);
    instance.on("mouseleave", "checkpoint-dot", leave);
    instance.on("mouseenter", "route-line", enter);
    instance.on("mouseleave", "route-line", leave);

    return () => {
      instance.off("click", "checkpoint-dot", onCheckpointClick);
      instance.off("click", "route-line", onRouteClick);
      instance.off("mouseenter", "checkpoint-dot", enter);
      instance.off("mouseleave", "checkpoint-dot", leave);
      instance.off("mouseenter", "route-line", enter);
      instance.off("mouseleave", "route-line", leave);
    };
  }, [plan, selectedRouteIndex, onSelectRoute, onSelectCheckpoint]);

  /* Pan to a checkpoint chosen from the table. */
  useEffect(() => {
    const instance = map.current;
    if (!instance || !mapReady || activeCheckpoint === null || !selectedRoute) return;
    const checkpoint = selectedRoute.checkpoints[activeCheckpoint];
    if (!checkpoint) return;
    instance.easeTo({
      center: [checkpoint.longitude, checkpoint.latitude],
      zoom: Math.max(instance.getZoom(), 6),
      duration: 650,
    });
  }, [activeCheckpoint, selectedRoute, mapReady]);

  return <div className="map" ref={container} />;
}

/** Adds every source and layer, bottom to top. */
function addLayers(instance: MapLibreMap) {
  instance.addSource(SOURCES.heat, { type: "geojson", data: EMPTY });
  instance.addSource(SOURCES.routes, { type: "geojson", data: EMPTY });
  instance.addSource(SOURCES.checkpoints, { type: "geojson", data: EMPTY });

  // Heatmap sits under everything: it is context, not the subject.
  instance.addLayer({
    id: "heat",
    type: "heatmap",
    source: SOURCES.heat,
    paint: {
      // Low risk contributes no weight at all, so calm air stays transparent
      // and the layer only ever draws attention to real exposure.
      // Low risk carries no weight, so calm air stays fully transparent and the
      // layer only ever draws attention to real exposure.
      "heatmap-weight": ["interpolate", ["linear"], ["get", "risk"], 0, 0, 1, 0.25, 2, 0.5, 3, 0.75, 4, 1],
      // Intensity and radius are kept modest on purpose. Turned up, the
      // corridor grid saturates into one flat magenta slab that reads as
      // "everywhere is No Travel" -- which overstates the forecast and hides
      // the basemap the driver needs for context.
      "heatmap-intensity": ["interpolate", ["linear"], ["zoom"], 3, 0.8, 6, 1.1, 10, 1.6],
      "heatmap-radius": ["interpolate", ["linear"], ["zoom"], 3, 26, 5, 42, 7, 64, 10, 110],
      "heatmap-opacity": ["interpolate", ["linear"], ["zoom"], 3, 0.6, 9, 0.45],
      "heatmap-color": [
        "interpolate",
        ["linear"],
        ["heatmap-density"],
        0, "rgba(0,0,0,0)",
        0.12, "rgba(22,163,74,0.28)",
        0.32, "rgba(250,204,21,0.48)",
        0.52, "rgba(249,115,22,0.6)",
        0.74, "rgba(220,38,38,0.72)",
        0.93, "rgba(192,38,211,0.85)",
      ],
    },
  });

  // A dark casing under the selected route gives it separation from the
  // basemap without needing a second hue.
  instance.addLayer({
    id: "route-casing",
    type: "line",
    source: SOURCES.routes,
    filter: ["==", ["get", "selected"], true],
    layout: { "line-cap": "round", "line-join": "round" },
    paint: {
      "line-color": "rgba(2,6,14,0.75)",
      "line-width": ["interpolate", ["linear"], ["zoom"], 3, 7, 10, 13],
    },
  });

  instance.addLayer({
    id: "route-line",
    type: "line",
    source: SOURCES.routes,
    layout: { "line-cap": "round", "line-join": "round" },
    paint: {
      "line-color": ["get", "color"],
      // The zoom interpolation has to be the OUTERMOST expression: MapLibre
      // rejects a ["zoom"] expression nested inside ["case"], and an invalid
      // paint property makes addLayer throw, so the whole line layer silently
      // never gets added and only the casing draws. The data-driven choice
      // therefore lives inside each zoom stop instead.
      "line-width": [
        "interpolate",
        ["linear"],
        ["zoom"],
        3, ["case", ["==", ["get", "selected"], true], 3.6, 1.8],
        10, ["case", ["==", ["get", "selected"], true], 7, 3.4],
      ],
      "line-opacity": ["case", ["==", ["get", "selected"], true], 1, 0.55],
    },
  });

  instance.addLayer({
    id: "checkpoint-dot",
    type: "circle",
    source: SOURCES.checkpoints,
    paint: {
      "circle-color": MAP_RISK_COLOR_EXPRESSION as never,
      // Zoom interpolation outermost (see the note on line-width), with the
      // data-driven sizing inside each stop. Fixed radii made the checkpoints
      // merge into one thick chain when a 1,000-mile trip is framed on a
      // phone; scaling them with zoom keeps the route readable at every scale.
      // Severe and No Travel points stay proportionally larger throughout,
      // because the few dangerous checkpoints must be findable at a glance.
      "circle-radius": [
        "interpolate",
        ["linear"],
        ["zoom"],
        3, [
          "case", ["==", ["get", "selected"], true],
          ["case", [">=", ["get", "risk"], 3], 4.5, [">=", ["get", "risk"], 1], 3.6, 2.6],
          1.6,
        ],
        6, [
          "case", ["==", ["get", "selected"], true],
          ["case", [">=", ["get", "risk"], 3], 7, [">=", ["get", "risk"], 1], 5.5, 4],
          2.6,
        ],
        11, [
          "case", ["==", ["get", "selected"], true],
          ["case", [">=", ["get", "risk"], 3], 9.5, [">=", ["get", "risk"], 1], 7.5, 5.5],
          3.4,
        ],
      ],
      "circle-opacity": ["case", ["==", ["get", "selected"], true], 1, 0.4],
      "circle-stroke-width": ["case", ["==", ["get", "selected"], true], 1.6, 0],
      "circle-stroke-color": "rgba(6,10,18,0.85)",
    },
  });

  // A ring marking the checkpoint selected in the table.
  instance.addLayer({
    id: "checkpoint-active",
    type: "circle",
    source: SOURCES.checkpoints,
    filter: ["==", ["get", "active"], true],
    paint: {
      "circle-radius": 13,
      "circle-color": "rgba(0,0,0,0)",
      "circle-stroke-width": 2.5,
      "circle-stroke-color": "#eef3fb",
    },
  });
}
