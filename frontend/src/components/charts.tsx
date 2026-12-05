/*
 * Small chart kit, consistent with the design rules: no borders, no axis or grid lines, rounded marks,
 * values shown as text next to the mark, a hover tooltip on every mark, and colour never the only carrier
 * of meaning (labels or counts always accompany it).
 */
import { useState, type ReactNode } from "react";
import { ARTIFACT_LABEL } from "./common";

export const C = {
  // every colour is an MD3-derived stylesheet token, so marks follow the light / dark scheme
  series: ["var(--chart-series-1)", "var(--chart-series-2)", "var(--chart-series-3)", "var(--chart-series-4)", "var(--chart-series-5)", "var(--chart-series-6)"],
  judge: "var(--chart-judge)",
  trust: "var(--chart-trust)",
  critical: "var(--chart-critical)",
  warn: "var(--chart-warn)",
  neutral: "var(--chart-neutral)",
  low: "var(--chart-low)",
  track: "var(--chart-track)",
};

// --------------------------------------------------------------------- tooltip
type Tip = { x: number; y: number; content: ReactNode } | null;

export function useTooltip() {
  const [tip, setTip] = useState<Tip>(null);
  const bind = (content: ReactNode) => ({
    onMouseMove: (e: React.MouseEvent) => setTip({ x: e.clientX, y: e.clientY, content }),
    onMouseLeave: () => setTip(null),
  });
  const node = tip ? (
    <div className="tooltip" style={{ position: "fixed", left: tip.x + 14, top: tip.y + 14, zIndex: 50 }}>
      {tip.content}
    </div>
  ) : null;
  return { bind, node };
}

// --------------------------------------------------------------------- legend
export function Legend({ items }: { items: { label: string; color: string }[] }) {
  return (
    <div className="legend">
      {items.map((i) => (
        <span key={i.label}>
          <i style={{ background: i.color }} />
          {i.label}
        </span>
      ))}
    </div>
  );
}

// --------------------------------------------------------------------- verdict strip
const STRIP_ORDER = ["specification", "plan", "tasks", "code", "tests", "test_results", "documentation"];

export function VerdictStrip({ verdicts, size = 14 }: { verdicts?: Record<string, string>; size?: number }) {
  const { bind, node } = useTooltip();
  return (
    <div className="strip" aria-label="Decision per artifact">
      {STRIP_ORDER.map((a) => {
        const d = verdicts?.[a];
        const color = d === "JUDGE" ? C.judge : d === "TRUST" ? "var(--trust-soft)" : C.neutral;
        return (
          <span
            key={a}
            className="strip-cell"
            style={{ width: size, height: size, background: color }}
            {...bind(
              <span>
                {ARTIFACT_LABEL[a]}: <b>{d === "JUDGE" ? "Judge" : d === "TRUST" ? "Trust" : "not analysed"}</b>
              </span>,
            )}
          />
        );
      })}
      {node}
    </div>
  );
}

// --------------------------------------------------------------------- meter with threshold markers
export function Meter({
  label,
  value,
  display,
  thresholds = [],
  color,
  hint,
}: {
  label: string;
  value: number | null; // 0..1
  display?: string;
  thresholds?: { label: string; value: number }[];
  color?: string;
  hint?: string;
}) {
  const { bind, node } = useTooltip();
  const v = value === null ? null : Math.max(0, Math.min(1, value));
  const passed = thresholds.filter((t) => v !== null && v >= t.value).map((t) => t.label);
  const fill = color ?? (v === null ? C.neutral : passed.length === thresholds.length ? C.trust : passed.length ? C.warn : C.judge);
  return (
    <div className="meter">
      <div className="row meter-head">
        <span className="small soft">{label}</span>
        <span className="spacer" />
        <span className="meter-value">{v === null ? "—" : display ?? `${Math.round(v * 100)}%`}</span>
      </div>
      <div className="meter-track" {...bind(hint ?? `${label}: ${v === null ? "not measured" : display ?? `${Math.round(v * 100)}%`}`)}>
        {v !== null && <div className="meter-fill" style={{ width: `${Math.max(v * 100, 2)}%`, background: fill }} />}
      </div>
      {thresholds.length > 0 && (
        <div className="meter-marks">
          {thresholds.map((t) => (
            <span
              key={t.label}
              className={`meter-mark ${v !== null && v >= t.value ? "ok" : ""}`}
              style={{ left: `${t.value * 100}%` }}
              {...bind(`${t.label} needs ${Math.round(t.value * 100)}% · ${v !== null && v >= t.value ? "met" : "not met"}`)}
            >
              <span className="meter-dot" />
              {t.label}
            </span>
          ))}
        </div>
      )}
      {node}
    </div>
  );
}

// --------------------------------------------------------------------- stacked bar (one row)
export function StackedBar({
  segments,
  height = 14,
  showLegend = true,
  format = (v: number) => String(v),
}: {
  segments: { label: string; value: number; color: string }[];
  height?: number;
  showLegend?: boolean;
  format?: (v: number) => string;
}) {
  const { bind, node } = useTooltip();
  const total = segments.reduce((a, s) => a + s.value, 0);
  return (
    <div className="stack-sm">
      <div className="stacked" style={{ height }}>
        {total === 0 && <span className="stacked-seg" style={{ flex: 1, background: C.track }} />}
        {segments
          .filter((s) => s.value > 0)
          .map((s) => (
            <span
              key={s.label}
              className="stacked-seg"
              style={{ flex: s.value, background: s.color }}
              {...bind(
                <span>
                  {s.label}: <b>{format(s.value)}</b> ({Math.round((s.value / total) * 100)}%)
                </span>,
              )}
            />
          ))}
      </div>
      {showLegend && (
        <div className="legend">
          {segments.map((s) => (
            <span key={s.label}>
              <i style={{ background: s.color }} />
              {s.label} <b className="ink">{format(s.value)}</b>
            </span>
          ))}
        </div>
      )}
      {node}
    </div>
  );
}

// --------------------------------------------------------------------- horizontal bar list
export function BarList({
  items,
  max,
  format = (v: number) => String(v),
}: {
  items: { label: string; value: number; color?: string; sub?: string }[];
  max?: number;
  format?: (v: number) => string;
}) {
  const { bind, node } = useTooltip();
  const m = max ?? Math.max(1, ...items.map((i) => i.value));
  return (
    <div className="barlist">
      {items.map((i) => (
        <div key={i.label} className="barlist-row" {...bind(`${i.label}: ${format(i.value)}${i.sub ? ` · ${i.sub}` : ""}`)}>
          <span className="barlist-label small">{i.label}</span>
          <span className="barlist-track">
            <span className="barlist-fill" style={{ width: `${(i.value / m) * 100}%`, background: i.color ?? C.series[0] }} />
          </span>
          <span className="barlist-value small">{format(i.value)}</span>
        </div>
      ))}
      {node}
    </div>
  );
}

// --------------------------------------------------------------------- column chart
/** Compact vertical columns: value on top, short label below. Fixed height, so it lines up with a short card. */
export function ColumnChart({
  items,
  max,
  height = 72,
}: {
  items: { label: string; short?: string; value: number; color?: string; sub?: string }[];
  max?: number;
  height?: number;
}) {
  const { bind, node } = useTooltip();
  const m = max ?? Math.max(1, ...items.map((i) => i.value));
  return (
    <div className="colchart" style={{ gridTemplateColumns: `repeat(${items.length}, minmax(0, 1fr))` }}>
      {items.map((i) => (
        <div key={i.label} className="colchart-col" {...bind(`${i.label}: ${i.value}${i.sub ? ` · ${i.sub}` : ""}`)}>
          <span className="colchart-value">{i.value}</span>
          <span className="colchart-track" style={{ height }}>
            <span className="colchart-fill" style={{ height: `${(i.value / m) * 100}%`, background: i.color ?? C.series[0] }} />
          </span>
          <span className="colchart-label" title={i.label}>{i.short ?? i.label}</span>
        </div>
      ))}
      {node}
    </div>
  );
}

// --------------------------------------------------------------------- heatmap
export function Heatmap({
  rows,
  cols,
  cell,
  rowLabel = (r: string) => r,
  colLabel = (c: string) => c,
  onRowClick,
}: {
  rows: string[];
  cols: string[];
  cell: (row: string, col: string) => { color: string; text?: string; tip: ReactNode; ink?: string };
  rowLabel?: (r: string) => ReactNode;
  colLabel?: (c: string) => ReactNode;
  onRowClick?: (r: string) => void;
}) {
  const { bind, node } = useTooltip();
  return (
    <div className="table-wrap">
      <div className="heatmap" style={{ gridTemplateColumns: `minmax(140px, max-content) repeat(${cols.length}, minmax(56px, 1fr))` }}>
        <span />
        {cols.map((c) => (
          <span key={c} className="heat-col small muted">
            {colLabel(c)}
          </span>
        ))}
        {rows.map((r) => (
          <div key={r} className="heat-row" style={{ display: "contents" }}>
            <span className={`heat-rowlabel small ${onRowClick ? "click" : ""}`} onClick={onRowClick ? () => onRowClick(r) : undefined}>
              {rowLabel(r)}
            </span>
            {cols.map((c) => {
              const x = cell(r, c);
              return (
                <span key={c} className="heat-cell" style={{ background: x.color, color: x.ink ?? "var(--heat-ink)" }} {...bind(x.tip)}>
                  {x.text}
                </span>
              );
            })}
          </div>
        ))}
      </div>
      {node}
    </div>
  );
}

// --------------------------------------------------------------------- scatter (no axis lines; ticks as labels)
export function Scatter({
  points,
  xLabel,
  yLabel,
  max = 1,
}: {
  points: { label: string; x: number; y: number; color: string }[];
  xLabel: string;
  yLabel: string;
  max?: number;
}) {
  const { bind, node } = useTooltip();
  const W = 560;
  const H = 320;
  const pad = { l: 76, r: 120, t: 30, b: 48 };
  const sx = (v: number) => pad.l + (v / max) * (W - pad.l - pad.r);
  const sy = (v: number) => H - pad.b - (v / max) * (H - pad.t - pad.b);
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((t) => t * max);
  return (
    <div className="chart">
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" style={{ maxWidth: W, height: "auto", display: "block" }} role="img" aria-label={`${yLabel} against ${xLabel}`}>
        {/* the ideal corner: few misses and few false alarms */}
        <rect x={sx(0)} y={sy(max * 0.25)} width={sx(max * 0.25) - sx(0)} height={sy(0) - sy(max * 0.25)} rx={14} style={{ fill: "var(--rate-1)" }} />
        <text x={sx(0) + 8} y={sy(max * 0.25) + 16} style={{ fontSize: 11, fill: "var(--ix-success)" }}>
          better
        </text>
        {ticks.map((t) => (
          <g key={t}>
            <text x={sx(t)} y={H - pad.b + 18} textAnchor="middle">
              {Math.round(t * 100)}%
            </text>
            <text x={pad.l - 10} y={sy(t) + 4} textAnchor="end">
              {Math.round(t * 100)}%
            </text>
          </g>
        ))}
        <text x={(sx(0) + sx(max)) / 2} y={H - 6} textAnchor="middle" style={{ fill: "var(--ink-2)" }}>
          {xLabel}
        </text>
        <text x={16} y={(sy(0) + sy(max)) / 2} textAnchor="middle" transform={`rotate(-90 16 ${(sy(0) + sy(max)) / 2})`} style={{ fill: "var(--ink-2)" }}>
          {yLabel}
        </text>
        {placeLabels(points.map((p) => ({ ...p, px: sx(p.x), py: sy(p.y) }))).map((p) => (
          <g key={p.label} {...bind(<span>{p.label}: {yLabel.toLowerCase()} <b>{Math.round(p.y * 100)}%</b>, {xLabel.toLowerCase()} <b>{Math.round(p.x * 100)}%</b></span>)}>
            <circle cx={p.px} cy={p.py} r={14} fill="transparent" />
            <circle cx={p.px} cy={p.py} r={7} fill={p.color} strokeWidth={2} style={{ stroke: "var(--surface)" }} />
            <text x={p.px + 13} y={p.ly + 4} style={{ fill: "var(--ink)", fontWeight: 500 }}>
              {p.label}
            </text>
          </g>
        ))}
      </svg>
      {node}
    </div>
  );
}

/** Put each point's label to its right and push labels apart vertically so none overlap. */
function placeLabels<T extends { px: number; py: number }>(pts: T[]): (T & { ly: number })[] {
  const sorted = [...pts].sort((a, b) => a.py - b.py).map((p) => ({ ...p, ly: p.py }));
  for (let i = 1; i < sorted.length; i++) {
    const prev = sorted[i - 1];
    const cur = sorted[i];
    if (Math.abs(cur.px - prev.px) < 110 && cur.ly - prev.ly < 16) cur.ly = prev.ly + 16;
  }
  return sorted;
}

// --------------------------------------------------------------------- loading skeleton
export function Skeleton({ lines = 3, height = 18 }: { lines?: number; height?: number }) {
  return (
    <div className="stack-sm">
      {Array.from({ length: lines }).map((_, i) => (
        <div key={i} className="skeleton" style={{ height, width: `${90 - i * 12}%` }} />
      ))}
    </div>
  );
}

export function StatTile({ label, value, sub, children }: { label: string; value: ReactNode; sub?: ReactNode; children?: ReactNode }) {
  return (
    <div className="card kpi">
      <div className="label">{label}</div>
      <div className="value">{value}</div>
      {sub && <div className="small muted">{sub}</div>}
      {children}
    </div>
  );
}
