import { PauseIcon, PlayIcon, TruckIcon } from "./Icons";
import { formatDayClock, formatMiles } from "../lib/format";
import { riskFromScore, riskStyle } from "../lib/risk";
import type { Checkpoint } from "../lib/types";

interface Props {
  hours: string[];
  index: number;
  onIndexChange: (index: number) => void;
  playing: boolean;
  onTogglePlay: () => void;
  /** Worst risk the selected route meets in each hour; -1 when not travelling. */
  riskBand: number[];
  truck: { distanceMiles: number; checkpoint: Checkpoint } | null;
}

/**
 * The 0-48 hour forecast scrubber.
 *
 * Two deliberate choices:
 *
 * 1. The band behind the track is coloured by the risk the *selected route*
 *    meets during each hour. The control therefore shows when the trip is
 *    exposed, so the user knows where to scrub instead of dragging blindly.
 * 2. Playing animates the frame index only. Every frame is already in memory,
 *    so this is a cheap re-render of one map source rather than 48 requests.
 */
export default function TimeSlider({
  hours,
  index,
  onIndexChange,
  playing,
  onTogglePlay,
  riskBand,
  truck,
}: Props) {
  const current = hours[index];
  const tickCount = 5;
  const ticks = Array.from({ length: tickCount }, (_, i) =>
    Math.round((i * (hours.length - 1)) / (tickCount - 1)),
  );

  return (
    <div className="map-panel map-panel--time">
      <div className="time">
        <div className="time__top">
          <button
            type="button"
            className="btn btn--icon"
            onClick={onTogglePlay}
            aria-label={playing ? "Pause the forecast animation" : "Play the forecast animation"}
            title={playing ? "Pause" : "Animate the forecast"}
          >
            {playing ? <PauseIcon size={15} /> : <PlayIcon size={15} />}
          </button>

          <div className="time__readout">
            <span className="time__clock tnum">
              {current ? formatDayClock(current) : "--:--"}
            </span>
            <span className="time__offset tnum">
              {index === 0 ? "Departure" : `Departure +${index}h`}
            </span>
          </div>

          <div className="time__spacer" />

          {truck ? (
            <div className="time__truck">
              <TruckIcon size={15} />
              <span className="tnum">{formatMiles(truck.distanceMiles)} in</span>
              <span
                className="risk-pill"
                style={{
                  background: riskStyle(truck.checkpoint.risk_level).soft,
                  color: riskStyle(truck.checkpoint.risk_level).color,
                }}
              >
                {truck.checkpoint.risk_label}
              </span>
            </div>
          ) : (
            <div className="time__truck" style={{ color: "var(--text-tertiary)" }}>
              <TruckIcon size={15} />
              {index === 0 ? "At origin" : "Trip complete"}
            </div>
          )}
        </div>

        <div className="slider-wrap">
          <div className="slider-band" aria-hidden="true">
            {riskBand.map((score, hourIndex) => (
              <span
                key={hourIndex}
                className="slider-band__cell"
                style={{
                  background:
                    score < 0 ? "transparent" : riskFromScore(score).color,
                  opacity: score < 0 ? 0 : hourIndex === index ? 1 : 0.75,
                }}
              />
            ))}
          </div>
          <input
            type="range"
            min={0}
            max={Math.max(0, hours.length - 1)}
            step={1}
            value={index}
            onChange={(event) => onIndexChange(Number(event.target.value))}
            aria-label="Forecast hour"
            aria-valuetext={current ? formatDayClock(current) : undefined}
          />
          <div className="time__ticks tnum">
            {ticks.map((tick) => (
              <span key={tick}>+{tick}h</span>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
