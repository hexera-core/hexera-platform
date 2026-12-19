import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, it } from "node:test";

import {
  DEFAULT_WINDOW_STATE,
  MIN_WINDOW_HEIGHT,
  MIN_WINDOW_WIDTH,
  loadWindowState,
  sanitizeWindowState,
  saveWindowState,
} from "./window-state.ts";

describe("sanitizeWindowState", () => {
  it("falls back to defaults for invalid input", () => {
    assert.deepEqual(sanitizeWindowState(null), DEFAULT_WINDOW_STATE);
    assert.deepEqual(sanitizeWindowState("bad"), DEFAULT_WINDOW_STATE);
  });

  it("clamps below minimum dimensions and drops partial coordinates", () => {
    assert.deepEqual(sanitizeWindowState({ width: 400, height: 200, x: 50, isMaximized: true }), {
      width: MIN_WINDOW_WIDTH,
      height: MIN_WINDOW_HEIGHT,
      isMaximized: true,
    });
  });

  it("preserves valid coordinates", () => {
    assert.deepEqual(sanitizeWindowState({ width: 1600, height: 1000, x: 100, y: 80 }), {
      width: 1600,
      height: 1000,
      x: 100,
      y: 80,
      isMaximized: false,
    });
  });
});

describe("window state persistence", () => {
  it("round-trips state to disk", () => {
    const dir = mkdtempSync(path.join(os.tmpdir(), "hexera-desktop-test-"));
    try {
      const file = path.join(dir, "window-state.json");
      saveWindowState(file, { width: 1280, height: 800, x: 40, y: 60, isMaximized: false });
      assert.deepEqual(loadWindowState(file), {
        width: 1280,
        height: 800,
        x: 40,
        y: 60,
        isMaximized: false,
      });
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });
});
