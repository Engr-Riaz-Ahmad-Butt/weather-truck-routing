import { CloseIcon, MenuIcon, MoonIcon, SunIcon, TruckIcon } from "./Icons";
import { timeZoneLabel } from "../lib/format";
import type { Health, TripPlan } from "../lib/types";

interface Props {
  theme: "dark" | "light";
  onToggleTheme: () => void;
  health: Health | null;
  plan: TripPlan | null;
  /** Slide-over state. Only reachable below the layout breakpoint. */
  panelOpen: boolean;
  onTogglePanel: () => void;
}

export default function Header({
  theme,
  onToggleTheme,
  health,
  plan,
  panelOpen,
  onTogglePanel,
}: Props) {
  return (
    <header className="header">
      <button
        type="button"
        className="header__menu"
        onClick={onTogglePanel}
        aria-expanded={panelOpen}
        aria-controls="trip-panel"
        aria-label={panelOpen ? "Close trip panel" : "Open trip panel"}
      >
        {panelOpen ? <CloseIcon size={18} /> : <MenuIcon size={18} />}
      </button>

      <div className="header__brand">
        <span className="header__mark">
          <TruckIcon size={17} />
        </span>
        <div>
          <div className="header__title">Weather-Aware Truck Routing</div>
          <div className="header__subtitle">
            Route risk from wind, rain and snow at each checkpoint&rsquo;s arrival time
          </div>
        </div>
      </div>

      <div className="header__spacer" />

      <div className="header__meta">
        <span>
          Times in <strong style={{ color: "var(--text-secondary)" }}>{timeZoneLabel()}</strong>
        </span>
        {plan && (
          <span className="tnum">
            Planned in {(plan.meta.elapsed_ms / 1000).toFixed(1)}s ·{" "}
            {plan.meta.checkpoint_count} checkpoints
          </span>
        )}
        {health && (
          <span title={`Routing provider: ${health.routing_provider}`}>
            {health.routing_provider === "ors" ? "ORS (truck profile)" : "OSRM"}
          </span>
        )}
      </div>

      <button
        type="button"
        className="btn btn--icon"
        onClick={onToggleTheme}
        aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} theme`}
        title={`Switch to ${theme === "dark" ? "light" : "dark"} theme`}
      >
        {theme === "dark" ? <SunIcon size={16} /> : <MoonIcon size={16} />}
      </button>
    </header>
  );
}
