/* Responsibility: On a run that earned no result surface, hand the customer every deliverable the
   record says was produced for them - the CAD repair, and a mesh that was built and stored but
   never passed a gate. */
/* Boundaries: it renders what the API already delivered (a Download click fetches a fresh link
   through render/download.js). It decides no status and it proves no gate: naming a file here is
   not calling it good, and the outcome message above is still the account of what happened. */

import { esc, fmtBytes } from "../core/format.js";
import { bindFreshDownloads, downloadAttrs } from "./download.js";

/* WHY THIS IS NOT PART OF THE VIEWER. The viewer is the mesh's surface, and it only opens on
   proof that a mesh passed a gate (core/events.js resultSurface). This panel opens when nothing
   was proved, so it draws no surface and no 3D view - it only hands files over.

   WHAT MAY BE HANDED OVER IS NOT WHAT MAY BE CLAIMED, and fusing the two shipped a lie to a
   customer. Job 79e1a3e4 meshed 279.3M cells in 2 h 2 m, was refused by the `patch_contract`
   gate over a patch name of OUR making, and was then re-delivered from its own workspace: the
   record came back with three customer-visible deliverables and a signed link for each, and the
   server's own closing message said so - "the deliverables on this result are ready to
   download". This panel handed over ONE of them, the 4.0 MB CAD inspection report, because it
   filtered the record down to the repair pair. The page asserted a delivery it would not make.
   Measured in the browser gate against the live job.

   The cure is NOT to promote the run to a surface it did not earn: `patch_contract` really did
   fail, so "a mesh that cleared every executor validity gate" would be a second false claim in
   place of the first. The cure is that the panel hands over what the record delivered, and says
   in plain words that nothing has judged it. */

/* The repair's own deliverables, in the order a customer uses them: the fixed geometry first,
   the explanation of what changed second. */
const _REPAIR_ORDER = ["repaired_cad", "repair_report"];
/* A mesh that was built and stored, in the order the viewer hands the same files over: the
   solver case first - it is the deliverable - and the surface preview after it. */
const _MESH_ORDER = ["mesh_bundle", "mesh"];

function _pick(files, order) {
  const have = (files || []).filter((f) => f && order.includes(f.type));
  return order.flatMap((type) => have.filter((f) => f.type === type));
}

export function repairDeliverables(files) {
  return _pick(files, _REPAIR_ORDER);
}

/** The mesh files this run delivered, if it delivered any. These are rows the API returned with
 *  their own signed links - the server's own commitment that the file exists and is the
 *  customer's - not a guess from `meshAvailable`, which says only that something can be drawn. */
export function storedMeshDeliverables(files) {
  return _pick(files, _MESH_ORDER);
}

/** What a run that earned no result surface still hands over, grouped with the claim each group
 *  is allowed to make about itself. Pure, so the browser gate can read the words and the files
 *  as one thing. */
export function handoverGroups(data) {
  const files = (data || {}).files;
  const mesh = storedMeshDeliverables(files);
  const repair = repairDeliverables(files);
  const groups = [];
  // THE MESH LEADS when there is one: it is what the customer came for, and it is the file whose
  // absence from this panel was the defect.
  if (mesh.length) {
    // WHY THE REVIEW IS READ HERE AND NOT ASSUMED. This panel opens whenever no result surface
    // was earned, and "no surface" does NOT mean "no review": `mesh_available` is read from the
    // viewer payload, and api/v1/simulation.py degrades it to false when that payload is absent
    // or the object store is briefly unreachable (`_viewer_data_or_empty`). In that window a run
    // the reviewer DID judge lands here with its verdict sitting in the same record - and a
    // sentence saying no review was reached would be refuted by the payload it was rendered
    // from. A page that asserts a history its own record contradicts is the defect this panel
    // was rewritten to stop making.
    const judged = !!(data || {}).verdict;
    groups.push({
      kind: "mesh",
      title: "A mesh was built, and this run did not pass",
      line: "It was built and stored before the run stopped, and it is yours to download as it "
        + "is. Nothing here says it is good: "
        + (judged
          ? "a review looked at this mesh and the run still did not pass, so it is not shown "
            + "as a result. The message above says what happened."
          : "no review was reached, so it has no verdict, and that is why it is not shown as a "
            + "result. The message above says what failed."),
      files: mesh,
    });
  }
  if (repair.length) {
    const repaired = repair.some((f) => f.type === "repaired_cad");
    groups.push({
      kind: "repair",
      // WHAT THIS HEADLINE MAY CLAIM. Only that the geometry was repaired, which is what the
      // presence of a `repaired_cad` row proves. It says nothing about the mesh.
      title: repaired ? "Your CAD was repaired" : "What the inspection found in your CAD",
      line: repaired
        ? "We fixed the geometry in your upload and this is the result. Your original file is "
          + "unchanged - the repair is a new file, and the report says what was done to it."
        : "The inspection could not repair this automatically. The report says what it found.",
      files: repair,
    });
  }
  return groups;
}

/** Draw the handover panel at `anchorEl`, or draw nothing and return null if the run delivered
 *  nothing at all.
 *
 *  Returns the element so a caller can scroll to it. Idempotent in the job id: a re-render or a
 *  reconnect must not stack two panels on one run.
 */
export function openRepairPanel(job, anchorEl, data) {
  const groups = handoverGroups(data);
  if (!groups.length || !anchorEl) return null;
  const existing = document.getElementById("repair-" + job);
  if (existing) return existing;

  const box = document.createElement("div");
  box.className = "viewer";
  box.id = "repair-" + job;
  // The panel borrows the result panel's own sections rather than inventing a look: a head with
  // the title, the explanation in the `v-why` band that wraps, and the downloads as a `v-dl`
  // column. `v-status` is deliberately NOT used for the prose - it is a single ellipsised line.
  box.innerHTML = groups.map((g) => {
    const downloads = g.files.map((f, i) => {
      // The file the customer came for leads in the accent, the way the mesh case does in the
      // viewer: the solver case in the mesh group, the repaired geometry in the repair group.
      const primary = i === 0 ? " primary" : "";
      return `<a class="v-dlbtn${primary}" href="${esc(f.url || "#")}"${downloadAttrs(job, f)} download
                 target="_blank" rel="noopener"><b>${esc(f.label || f.type)}</b
                 ><span>${fmtBytes(f.size)}</span></a>`;
    }).join("");
    return `<div class="v-bar">
      <div class="v-sec v-head">
        <div class="v-row v-titlerow"><b class="v-title">${esc(g.title)}</b></div>
      </div></div>
    <div class="v-why">${esc(g.line)}</div>
    <div class="v-sec"><div class="v-dl">${downloads}</div></div>`;
  }).join("");
  bindFreshDownloads(box);
  anchorEl.appendChild(box);
  return box;
}
