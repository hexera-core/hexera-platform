# Responsibility: The mesh engineer - one AI that owns a meshing job from the user's first words to delivery, with LOOK and ACT tools, and a separate checker.
# Boundaries: route-agnostic. Code measures, carries out the mesher's own controls and checks units; the model decides
#             what is asked and how to do it. No form, no keyword lists, no closed set of "kinds of request".
# Collaborates with: contracts/model_inference.py (the model calls), engines/* (the meshers it drives).
"""THE MESH ENGINEER.

Two AIs instead of five:

* the ENGINEER (session.py) holds one continuous conversation for the whole job. It LOOKs (tools.py: pictures with
  numbered labels, the part list, faces and edges, measured element sizes, the plan, earlier turns), says what it
  will do in one short message (the echo), sets the mesher's own controls directly (ACT tools: a size anywhere, a
  graded size, automatic refinement on or off, layers, element type and order, a count target, the engine), builds,
  measures its own work and decides to rebuild or deliver;
* the CHECKER (checker.py) is a different model call that judges each line of the acceptance list the engineer
  locked before the build: "is this what they asked for?" and "is the mesh good?", each with a measured number.

Code never decides WHAT may be asked. It measures (scene.py, measure.py), checks that every number has a source and
sane units (controls.py), carries each command out (routes/*), keeps the best mesh so far and holds the safety caps
(session.py). Every word the user reads is the model's; code only writes a plain fallback when the model is
unreachable.
"""
