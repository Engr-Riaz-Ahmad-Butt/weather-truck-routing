export interface LayerState {
  routes: boolean;
  checkpoints: boolean;
  heatmap: boolean;
}

interface Props {
  layers: LayerState;
  onChange: (patch: Partial<LayerState>) => void;
  heatmapAvailable: boolean;
}

const ROWS: { key: keyof LayerState; label: string; short: string; hint: string }[] = [
  { key: "routes", label: "Routes", short: "Routes", hint: "All candidate route lines" },
  { key: "checkpoints", label: "Checkpoints", short: "Points", hint: "Risk at each sampled point" },
  {
    key: "heatmap",
    label: "Weather heatmap",
    short: "Heatmap",
    hint: "Corridor risk at the selected hour",
  },
];

export default function LayerToggles({ layers, onChange, heatmapAvailable }: Props) {
  return (
    <div className="map-panel map-panel--layers">
      <div className="section__label" style={{ marginBottom: "var(--s1)" }}>
        Layers
      </div>
      {ROWS.map((row) => {
        const disabled = row.key === "heatmap" && !heatmapAvailable;
        return (
          <label
            className="toggle-row"
            key={row.key}
            title={disabled ? "No heatmap data in this plan" : row.hint}
            style={disabled ? { opacity: 0.45, cursor: "not-allowed" } : undefined}
          >
            <span>
              <span className="toggle-row__full">{row.label}</span>
              <span className="toggle-row__short">{row.short}</span>
            </span>
            <input
              type="checkbox"
              className="sr-only"
              checked={layers[row.key]}
              disabled={disabled}
              onChange={(event) => onChange({ [row.key]: event.target.checked })}
            />
            <span className="switch" data-on={layers[row.key]} aria-hidden="true" />
          </label>
        );
      })}
    </div>
  );
}
