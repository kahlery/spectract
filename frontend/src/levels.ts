import { useState } from "react";

/** Strictness levels 0..100 in steps of 20 (the backend's profiles.yaml is the source of truth for the rules). */
export const LEVELS = [0, 20, 40, 60, 80, 100] as const;
export type Level = (typeof LEVELS)[number];
export const DEFAULT_LEVEL: Level = 60;

/** Fallbacks while /api/profiles loads; the server sends the same names and descriptions. */
export const LEVEL_NAME: Record<number, string> = {
  0: "Proven failures only",
  20: "Lean",
  40: "Moderate",
  60: "Balanced",
  80: "Thorough",
  100: "Strict",
};
export const LEVEL_DESCRIPTION: Record<number, string> = {
  0: "Judge only on proven failures such as failing tests or broken earlier requirements; missing evidence is accepted.",
  20: "Fewest false alarms. Trust needs reproducible evidence; only high-severity findings force a review.",
  40: "Between Lean and Balanced. Medium findings of reproducible checks also force a review.",
  60: "Middle ground. Medium and high findings force a review; earlier requirements must be re-verified.",
  80: "Between Balanced and Strict. Low findings of reproducible checks count; the spec needs AI checks.",
  100: "Fewest missed defects. Any finding forces a review, AI checks are required, the spec is always judged.",
};

/** The former profile names, still found in older results and stored reviews. */
const ALIASES: Record<string, Level> = { lean: 20, balanced: 60, strict: 100 };

/** A level from 0..100, "60", or a former profile name; null for anything else (e.g. a baseline method). */
export function toLevel(value: string | number | null | undefined): Level | null {
  if (value === null || value === undefined) return null;
  const v = typeof value === "number" ? value : ALIASES[value.toLowerCase()] ?? (/^\d+$/.test(value) ? Number(value) : NaN);
  return (LEVELS as readonly number[]).includes(v) ? (v as Level) : null;
}

/** Key of a level in API responses (counts, scores, profiles). */
export const levelKey = (level: number) => String(level);

/**
 * The entry for a level in a per-level map from the API (MR counts, /api/profiles, evaluation scores).
 * Falls back to the former profile name (lean 20, balanced 60, strict 100): a server or stored result that
 * predates strictness levels keys these maps by name, and an exact-key lookup would silently find nothing.
 */
export function atLevel<T>(map: Record<string, T> | null | undefined, level: number): T | undefined {
  if (!map) return undefined;
  const exact = map[levelKey(level)];
  if (exact !== undefined) return exact;
  const alias = Object.keys(ALIASES).find((name) => ALIASES[name] === level);
  return alias === undefined ? undefined : map[alias];
}

export const levelName = (level: number) => LEVEL_NAME[level] ?? `Level ${level}`;

/** "Level 60" for a level key, the method name otherwise. */
export function methodLabel(method: string, baselines: Record<string, string> = {}): string {
  const level = toLevel(method);
  return level === null ? baselines[method] ?? method : `Level ${level}`;
}

/** Remembered across pages and visits. */
const STORE = "spectract.level";
export function savedLevel(): Level {
  try {
    return toLevel(localStorage.getItem(STORE)) ?? DEFAULT_LEVEL;
  } catch {
    return DEFAULT_LEVEL;
  }
}
export function saveLevel(level: Level) {
  try {
    localStorage.setItem(STORE, String(level));
  } catch {
    /* private mode */
  }
}

/** The strictness level chosen in the UI, shared by the pages through localStorage. */
export function useLevel(): [Level, (level: Level) => void] {
  const [level, setLevel] = useState<Level>(savedLevel);
  return [
    level,
    (l: Level) => {
      saveLevel(l);
      setLevel(l);
    },
  ];
}
