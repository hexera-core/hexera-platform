// Responsibility: Plug the study screens into the workspace (loaded by ui/js/workspace/plugins.js).
// Boundaries: composition only: the registry and the workspace API in, installStudies does the rest.
import * as registry from "../registry.js";
import * as api from "../../api/workspace.js";
import { installStudies } from "./install.js";

registry.css("/static/css/ws_studies.css");
export const studies = installStudies(registry, api);
