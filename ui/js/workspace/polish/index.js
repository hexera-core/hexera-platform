// Responsibility: Package 10 (polish and QA): put ws_polish.css on the page after every other package's sheet
//                 (plugins.js loads this package last), so a cross-screen fix written there wins at equal specificity.
// Boundaries: a stylesheet only; registers no window, card, panel or Colour by row, and reads nothing.
import { css } from "../registry.js";

css("ws_polish.css");
