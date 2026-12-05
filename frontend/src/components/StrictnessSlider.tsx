import { useId } from "react";
import type { Profile } from "../types";
import { LEVELS, LEVEL_DESCRIPTION, levelName, toLevel, type Level } from "../levels";

/**
 * Strictness level 0..100 in steps of 20: a native range input (arrow keys, Home/End, Page Up/Down work as usual)
 * with six labelled ticks, the current value and a one-line description of the chosen level.
 */
export default function StrictnessSlider({
  value,
  onChange,
  profiles,
  label = "Strictness",
  describe = true,
  className = "",
}: {
  value: Level;
  onChange: (level: Level) => void;
  profiles?: Record<string, Profile>;
  label?: string;
  describe?: boolean;
  className?: string;
}) {
  const id = useId();
  const info = profiles?.[String(value)];
  const name = info?.name ?? levelName(value);
  const description = info?.description ?? LEVEL_DESCRIPTION[value];
  return (
    <div className={`md-slider-field ${className}`.trim()}>
      <div className="md-slider-head">
        <label htmlFor={`${id}-input`} className="md-slider-label">
          {label}
        </label>
        <output htmlFor={`${id}-input`} className="md-slider-value" aria-live="polite">
          {value} · {name}
        </output>
      </div>
      <input
        id={`${id}-input`}
        className="md-slider"
        type="range"
        min={0}
        max={100}
        step={20}
        value={value}
        list={`${id}-ticks`}
        aria-valuetext={`${value}, ${name}`}
        aria-describedby={describe ? `${id}-desc` : undefined}
        style={{ ["--md-slider-fill" as string]: `${value}%` }}
        onChange={(e) => {
          const level = toLevel(Number(e.target.value));
          if (level !== null) onChange(level);
        }}
      />
      <datalist id={`${id}-ticks`}>
        {LEVELS.map((l) => (
          <option key={l} value={l} label={String(l)} />
        ))}
      </datalist>
      <div className="md-slider-ticks" aria-hidden="true">
        {LEVELS.map((l) => (
          <span key={l} className={l === value ? "on" : l < value ? "passed" : ""} onClick={() => onChange(l)}>
            {l}
          </span>
        ))}
      </div>
      {describe && (
        <p id={`${id}-desc`} className="md-slider-desc small soft">
          {description}
        </p>
      )}
    </div>
  );
}
