// Responsibility: Package 07's viewer measures, loaded by plugins.js: hand the workspace registry to install().
// Boundaries: no logic here; see install.js.

import * as registry from "../registry.js";
import { install } from "./install.js";

install(registry);
