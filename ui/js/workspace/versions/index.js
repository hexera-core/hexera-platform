// Responsibility: Plug the version screens into the workspace (loaded by ui/js/workspace/plugins.js).
// Boundaries: composition only: the registry and the workspace API in, installVersions does the rest.
import * as registry from "../registry.js";
import * as api from "../../api/workspace.js";
import { installVersions } from "./install.js";

registry.css("/static/css/ws_studies.css");    // the shared card look (waiting line, rows, Proceed)
registry.css("/static/css/ws_versions.css");
export const versions = installVersions(registry, api);
