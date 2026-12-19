import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";

export type WindowState = {
  width: number;
  height: number;
  x?: number;
  y?: number;
  isMaximized: boolean;
};

export const DEFAULT_WINDOW_STATE: WindowState = {
  width: 1440,
  height: 900,
  isMaximized: false,
};

export const MIN_WINDOW_WIDTH = 1024;
export const MIN_WINDOW_HEIGHT = 680;

function finiteInt(value: unknown): number | undefined {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return undefined;
  }
  return Math.round(value);
}

export function sanitizeWindowState(raw: unknown): WindowState {
  if (!raw || typeof raw !== "object") {
    return { ...DEFAULT_WINDOW_STATE };
  }
  const obj = raw as Record<string, unknown>;
  const width = Math.max(MIN_WINDOW_WIDTH, finiteInt(obj.width) ?? DEFAULT_WINDOW_STATE.width);
  const height = Math.max(MIN_WINDOW_HEIGHT, finiteInt(obj.height) ?? DEFAULT_WINDOW_STATE.height);
  const x = finiteInt(obj.x);
  const y = finiteInt(obj.y);
  const state: WindowState = {
    width,
    height,
    isMaximized: obj.isMaximized === true,
  };
  if (x !== undefined && y !== undefined) {
    state.x = x;
    state.y = y;
  }
  return state;
}

export function loadWindowState(filePath: string): WindowState {
  try {
    const text = readFileSync(filePath, "utf8");
    return sanitizeWindowState(JSON.parse(text));
  } catch {
    return { ...DEFAULT_WINDOW_STATE };
  }
}

export function saveWindowState(filePath: string, state: WindowState): void {
  try {
    mkdirSync(path.dirname(filePath), { recursive: true });
    writeFileSync(filePath, JSON.stringify(sanitizeWindowState(state), null, 2), "utf8");
  } catch {
    // Non-fatal: failing to persist window bounds should never block shutdown.
  }
}
