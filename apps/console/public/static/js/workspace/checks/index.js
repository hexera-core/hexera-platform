// Responsibility: Package 07's Checks window, loaded by plugins.js: hand the registry and the API to install().
// Boundaries: no logic here; see install.js.

import * as registry from "../registry.js";
import * as api from "../../api/workspace.js";
import { install } from "./install.js";

install(registry, api);
