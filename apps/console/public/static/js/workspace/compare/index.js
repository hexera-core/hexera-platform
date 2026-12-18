// Responsibility: Package 07's Compare window and comparison card, loaded by plugins.js.
// Boundaries: no logic here; see install.js.

import * as registry from "../registry.js";
import * as api from "../../api/workspace.js";
import { loadVtk } from "../../viewer/scene/vtk_load.js";
import { install } from "./install.js";

install(registry, api, { loadVtk });
