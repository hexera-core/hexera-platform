# The AI mesh engineer: 36 requests, today and after

Branch `feat/ai-mesh-engineer`. Code in `src/meshpipeline/engineer/`. Tests in `tests/unit/engineer/`.

**State of this work: written and tested offline. It has not run on dev.** The engineer and the checker run as a
library session (`engineer/session.py`). The tests drive them with recorded model replies on small synthetic
parts and real gmsh builds. The session is **not wired into the live job flow yet**: the intake chat, the
LangGraph job and the mesh executor still run the old five-step pipeline. Wiring it in is the next step.

How to read the table:

- **Today** is the old pipeline: intake chat, then the closed form (`engines/mesh_requirements.py`), then the
  planner (`engines/fea_ai.py`, refine/standard/coarser per zone), then the reviewer (quality only).
- **After** is what the engineer does: which LOOK and ACT tools it uses and where its numbers come from.
- **Proof** names the test that runs it end to end. "Recorded test" means recorded model replies with real
  gmsh builds. "Not tested" means the tools exist but no test drives that exact request yet.

## FEA solid (gmsh)

| # | Request | Today | After | Proof |
|---|---|---|---|---|
| 1 | "make the whole mesh coarser, nominal 2 mm, no specific refinement" | 2 mm is read. "No refinement" has no field, so every hole and fillet is still refined. | `set_size all` from the user's number, `set_automatic_refinement off`. The bar has a line for "no refinement on the holes" (hole size ÷ overall size). | Recorded test `test_coarser_nominal_size_with_no_specific_refinement...` (4 mm on a bracket): hole ratio 0.44 before, 0.68 after. |
| 2 | "make the boxes on top of the plate coarser, same size as the plate below" | "Boxes on top" is not resolved to parts. "Same size as" has no number, so it is dropped. | `look_parts` finds the boxes. `look_mesh_sizes` measures the plate on the delivered mesh. `set_size` on the boxes uses that number, with the look id as its source. | Recorded test `test_first_mesh_then_boxes_same_size_as_the_plate`: box/plate ratio under 0.6 before, 0.7 to 1.3 after. Plate held within 15%. |
| 3 | "make the top corner edge of the block on the left a little finer" (camera sent) | "Left" and "top" can't be resolved without a click. | `look_parts` with the user's camera gives screen x/y for each part. `look_faces_edges` lists that block's edges on screen. Size = 0.6 × the measured size there. | Recorded test `test_the_top_corner_edge_of_the_block_on_the_left...`: the edge found is on the left block, at its top. It is finer after than before. |
| 4 | "on this wing, finer from the middle to the edges, and the trailing edge pretty fine" | No way to ask for a graded size. | `set_expression_size` (2 mm at mid-span, 8 mm at the tips). The trailing edge face and edges get its measured thickness (0.6 mm). | Recorded test `test_wing_finer_from_the_middle_out...`: tip/middle size ratio ≥ 1.4, trailing edge ≤ 0.8 mm. |
| 5 | "3 mm on this face" (pick) | Works through the send-back mark path. | The pick is turned into the nearest face (geometry, not words). `set_size` on it. The bar checks the face and that the rest held. | Recorded test `test_three_mm_on_the_picked_face_only`. |
| 6 | "plate 3 mm, boxes 1 mm" | Works when the parts can be named. | `look_parts`, two `set_size` commands with the user's quotes as sources. | Recorded test (first turn of row 2). |
| 7 | "half the size of the base" | No number in the quote, so it is dropped. | Measured or commanded base size × 0.5, written out as the source. | Recorded test `test_a_fea_part_named_by_description_and_relative_size` (the plate half the boxes' 4 mm). |
| 8 | "same as part 3" | Dropped (no number). | `look_mesh_sizes` on P3, then `set_size` with that look as its source. | Same mechanism as row 2. Not tested on its own. |
| 9 | "this is way too fine, chill. 2x coarser than now" | Becomes "coarser" on every zone. The factor is lost. | Measures the delivered size, sets 2× it. The bar: 2× the measured size ±25%, and at most a third of the elements. | Recorded test `test_way_too_fine_chill...`: measured size went up 1.6 to 2.5×. |
| 10 | "forget the finer boxes, I don't need them" | Not possible: there is no "remove" in the form. | `remove_commands` with the ids of the box sizes. Rebuild. | Recorded test `test_a_removal_takes_the_command_away...`. |
| 11 | "no refinement on the holes" | No field. | `set_automatic_refinement off` on the hole faces only (found by kind = cylinder). | Same tool as row 1. Not tested on hole faces alone. |
| 12 | "the biggest part 5 mm" | Not resolved. | `look_parts` gives each part's volume and size. | Same mechanism as row 7. Not tested on its own. |
| 13 | "the tall boxes 2 mm" | Not resolved. | `look_parts` gives each part's height. | Not tested. |
| 14 | "the connector on the left" (camera) | Not resolved without a click. | Screen x from the user's camera, as in row 3. | Same mechanism as row 3. |
| 15 | "something decent, nothing crazy" | Default sizes. | A size derived from the part (written out), and a "looks decent and even" line that the checker judges from pictures. | Recorded test `test_loose_talk_is_judged_by_eye...`: the checker gets the pictures and the user's exact words. |
| 16 | "make it look cleaner" | Nothing to act on. | A by-eye line. The checker looks at pictures. The engineer changes growth or sizes and shows before and after. | By-eye path tested in row 15. Not tested with this wording. |
| 17 | "quadratic tets please" | Works (element kind in the form). | `set_elements tetrahedra, order 2`. | Smoke run: 59k quadratic tets in 8 s. Not in a test. |
| 18 | "hexahedra on the blocks" | Limited. | `set_elements hexahedra`: structured hexahedra where the part is block-shaped, tets elsewhere, and it says so. | Not tested. |
| 19 | "about 200k elements" | Works (count in the form). | `set_count_target`: every size scaled together, up to 3 tries, closest kept. Said to be approximate. | Not tested. |
| 20 | "4 mm please" with no source given by the model | n/a | A number with no source is refused. A quote must be in the user's words. | Recorded test `test_a_number_without_a_source_is_refused...`. |
| 21 | "1 mm within 5 mm of the holes" | A local size, no grading. | `set_graded_size` from the hole faces: 1 mm near, growing over 5 mm. | Not tested. |
| 22 | "make the tip a bit coarser" (send-back) | A send-back works with a mark; plain words partly. | Same engineer, same steps: measure now, change only that place, report before → after. | Same mechanism as rows 2 and 3. Not tested with this wording. |
| 23 | "mesh it as a shell" | The shell route. | The words go to the existing shell route unchanged. Nothing else is done to them. | Written. Not tested. |

## CFD (hex core default, gmsh only, others)

| # | Request | Today | After | Proof |
|---|---|---|---|---|
| 24 | "7 layers on the wall of this wing" | Works on hex core. | `set_layers all` with the count quoted. First layer and growth come from a written-out derivation. | Recorded test `test_seven_layers_on_the_whole_wing_wall...` (gmsh only: 7 layers, 100% of the wall). Hex core run for the engineer in WSL: 7 layers, 97.7% coverage, checkMesh "Mesh OK". |
| 25 | "tets and prisms only, it goes into a tet solver" (no engine name) | The engine is not switched (no name typed). | `set_engine gmsh_cfd` by meaning. Plan line "Engine: gmsh only, as you asked". | Recorded test (row 24). |
| 26 | "I want mostly hexahedra in the air" (no engine name) | Stays on the default. | Hex core by meaning (it is also the default). | Catalog test. Not a session test. |
| 27 | "switch to gmsh only" | Works only with the literal name. | `set_engine gmsh_cfd, as_asked`. | Catalog test for the plan line. |
| 28 | "use snappy" | Works (literal name). | The engineer reads it. snappy is **not connected to the engineer yet**, so it says so and uses the closest connected engine. | Catalog test `check_choice`: "not connected". |
| 29 | "yes" after "I'd use gmsh only here. OK?" | Works. | A plain yes binds to the engine that was proposed. Another engine is refused. | Recorded test `test_a_plain_yes_binds...` (runs where the platform's yes reader is installed). |
| 30 | "refine the wake behind the wing, 8 mm cells" | Hex core wake size works when worded with "wake". | A size on a box behind the body. gmsh only: a Box field in the air. Hex core: its own wake box. | Recorded test `test_finer_cells_in_the_wake...`: 10.8 mm in the wake vs 22 mm beside it. Hex core mapping tested in `test_the_hex_core_takes...`. |
| 31 | "the flow comes along the chord" | The far field is laid along the body's longest side unless declared. | `set_flow +x`. Both CFD routes lay the box along it. | Recorded test (row 30) and the hex core mapping test. |
| 32 | "drop the extra layers" | Not possible in the form. | `set_layers count 0`. Rebuild. | Recorded test `test_drop_the_extra_layers`: prisms over 10% before, 0 after. |
| 33 | "first layer 0.01 mm, total 2 mm" | Works on the layer fields. | `set_layers` with first and total. The hex core gets the first height worked out from the total. | Hex core mapping test (total → first). |
| 34 | "50 million cells" | Asked against the cell ceiling. | Over 20 M needs the user's own number. Otherwise the engineer must ask. | Rules test. |
| 35 | "7 layers, but not on the trailing edge" | No. | Not possible yet: both CFD routes put layers on the whole wall. The engineer is told "not done" and tells the user. | Out of reach (see below). |
| 36 | A checker that never agrees | n/a | It ends within the caps (4 rebuilds, 2 send-backs). The best mesh seen is delivered. Each decision's reasons are recorded. | Recorded test `test_a_checker_that_always_complains...`. |

## Out of reach today, and why

- **Wired into the live job for FEA solids: the engineer is the only FEA solid mesher.** No switch and no old
  pipeline behind it. Every 3D FEA solid job on gmsh goes to the engineer (engines/fea_engineer.py):
  - The run's notes become its turn: the words, picked faces and marks.
  - Its plan line goes to the live chat before the build, and its report after.
  - The best mesh is written as the gmsh route's own files in metres. gmsh's finalize step and all gmsh gates
    accept them (test_engineer_live).
  - A change job carries the engineer's thread on from the job it was asked on. The thread lives in the attempt
    workspace, so the review seed carries it to another worker.
  - When nothing can be made (the part cannot be read, or gmsh cannot mesh it even at one plain size), the run
    ends with the reason in plain words and what would fix it.
  - Only a shell read in the user's words goes on, to the shell route, words unchanged.

  Not wired yet:
  - CFD (hex core, gmsh only).
  - The camera view: the console does not send one.
  - The old reviewer still runs after the engineer's checker.
  - The engineer's builds run on the worker, not on the mesh machines. That is fine for small and mid-size parts.
    Large parts need its builds sent to the mesh executor first.
- **Only three engines are connected to the engineer:** gmsh (FEA), hex core, and gmsh only (CFD). snappy,
  cfMesh and snapgrid are described to the model but not connected. Asked for one, the engineer says so.
- **Hex core cubes in WSL.** The hex core ran end to end for the engineer here (wall, 7 layers, checkMesh OK).
  But this box has OpenFOAM 11, and the dev mesher has v2412. The cube step failed here ("the cubes could not be
  read"), so the hex core used its own fallback: all tetrahedra in the air. On the dev mesher it should build
  the cubes. Not checked.
- **Hex core takes one wall size.** A size on one face or edge is "not done" there. The engineer is told
  this and can switch to gmsh only, which takes local sizes.
- **Layers on part of a wall** are not possible on either CFD route yet.
- **Live model replies.** Every test uses recorded replies. How well gpt-5.6-terra picks the tools and
  writes the derivations has not been measured.
